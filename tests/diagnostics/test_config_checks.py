"""Coverage for config_checks.config.agent_hooks.

The other config.* checks (openclaw_json, plugin_installed, plugin_slot,
cron_jobs, cron_template_present) are exercised end-to-end by the live
sweep. agent_hooks has enough conditional branches that unit coverage is
worth the test weight.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from nima_core.diagnostics.types import Status


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    """Redirect HOME so agent CLI config probes don't see the real ~/.claude / ~/.codex."""
    monkeypatch.setenv("HOME", str(tmp_path))
    # Pathlib uses os.path.expanduser → reads $HOME on POSIX, so a setenv is
    # enough. On Windows the equivalent is USERPROFILE; tests pin POSIX.
    from nima_core.diagnostics import config_checks
    importlib.reload(config_checks)
    return tmp_path


def _claude_settings(home: Path, hook_command: str = "") -> None:
    cfg_dir = home / ".claude"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "settings.json").write_text(
        json.dumps({"hooks": [{"command": hook_command}]} if hook_command else {})
    )


def _codex_hooks(home: Path, hook_command: str = "") -> None:
    cfg_dir = home / ".codex"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    body = (
        {"hooks": {"SessionStart": [{"command": hook_command}]}}
        if hook_command
        else {"hooks": {}}
    )
    (cfg_dir / "hooks.json").write_text(json.dumps(body))


def test_agent_hooks_skip_when_no_cli_installed(isolated_home):
    from nima_core.diagnostics.config_checks import _agent_hooks
    result = _agent_hooks()
    assert result.status is Status.SKIP
    assert "not present" in result.summary or "not installed" in result.summary


def test_agent_hooks_ok_when_both_wired(isolated_home, monkeypatch):
    """Both CLIs installed AND configs reference the workspace hook dirs."""
    _claude_settings(
        isolated_home,
        hook_command="python /repo/nima-claude-code-hooks/nima_session.py",
    )
    _codex_hooks(
        isolated_home,
        hook_command="python /repo/nima-codex-hooks/nima_session.py",
    )

    # Stub the repo-root resolver to a path that has the expected hook scripts.
    from nima_core.diagnostics import config_checks
    fake_repo = isolated_home / "fake-repo"
    for hooks_dir in ("nima-claude-code-hooks", "nima-codex-hooks"):
        d = fake_repo / hooks_dir
        d.mkdir(parents=True)
        for script in ("nima_session.py", "nima_prefetch.py", "nima_memorize.py"):
            (d / script).write_text("# noop\n")
    monkeypatch.setattr(config_checks, "_repo_root", lambda: fake_repo)

    result = config_checks._agent_hooks()
    assert result.status is Status.OK
    assert "2/2" in result.summary or "wired" in result.summary


def test_agent_hooks_error_when_config_missing(isolated_home):
    """Claude config dir exists but settings.json is missing."""
    (isolated_home / ".claude").mkdir()  # CLI "installed" — dir present
    # No settings.json.
    from nima_core.diagnostics.config_checks import _agent_hooks
    result = _agent_hooks()
    assert result.status is Status.ERROR
    assert "missing" in result.detail.lower()


def test_agent_hooks_error_when_config_does_not_reference_hooks(
    isolated_home, monkeypatch
):
    """Codex config exists but doesn't mention nima-codex-hooks/."""
    cfg = isolated_home / ".codex" / "hooks.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"hooks": {"SessionStart": [{"command": "node /omx/foo.js"}]}}))

    from nima_core.diagnostics import config_checks
    fake_repo = isolated_home / "fake-repo"
    (fake_repo / "nima-codex-hooks").mkdir(parents=True)
    monkeypatch.setattr(config_checks, "_repo_root", lambda: fake_repo)

    result = config_checks._agent_hooks()
    assert result.status is Status.ERROR
    assert "does not reference" in result.detail


def test_agent_hooks_error_when_hook_scripts_missing(isolated_home, monkeypatch):
    """Config references hooks dir, but the dir lacks the expected scripts."""
    _codex_hooks(
        isolated_home,
        hook_command="python /repo/nima-codex-hooks/nima_session.py",
    )

    from nima_core.diagnostics import config_checks
    fake_repo = isolated_home / "fake-repo"
    (fake_repo / "nima-codex-hooks").mkdir(parents=True)
    # Don't create the .py scripts.
    monkeypatch.setattr(config_checks, "_repo_root", lambda: fake_repo)

    result = config_checks._agent_hooks()
    assert result.status is Status.ERROR
    assert "missing" in result.detail.lower()


def test_agent_hooks_partial_install_reports_skip_for_missing_cli(
    isolated_home, monkeypatch
):
    """Operator uses Claude Code only; Codex never installed → reported but not failed.

    Asserts on per-agent metadata (not just the summary string) so a
    regression in the bookkeeping is caught even if the summary still
    happens to look reasonable.
    """
    _claude_settings(
        isolated_home,
        hook_command="python /repo/nima-claude-code-hooks/nima_session.py",
    )

    from nima_core.diagnostics import config_checks
    fake_repo = isolated_home / "fake-repo"
    d = fake_repo / "nima-claude-code-hooks"
    d.mkdir(parents=True)
    for script in ("nima_session.py", "nima_prefetch.py", "nima_memorize.py"):
        (d / script).write_text("# noop\n")
    monkeypatch.setattr(config_checks, "_repo_root", lambda: fake_repo)

    result = config_checks._agent_hooks()
    assert result.status is Status.OK
    # Per-agent metadata is the load-bearing assertion — downstream
    # tooling reads result.metadata[<agent>]["status"], not the prose summary.
    assert result.metadata["claude_code"]["status"] == "ok"
    assert result.metadata["codex"]["status"] == "cli_not_installed"
    # Summary still mentions codex's absence, but as a secondary signal.
    assert "codex" in result.summary.lower()


def test_agent_hooks_surfaces_read_error_distinct_from_no_reference(
    isolated_home, monkeypatch
):
    """An unreadable config should report status='config_read_failed',
    not the misleading 'does not reference hooks'."""
    cfg_dir = isolated_home / ".codex"
    cfg_dir.mkdir(parents=True)
    cfg = cfg_dir / "hooks.json"
    cfg.write_text('{"hooks": {}}')
    # Strip read perms — open() will OSError. Wrapped in try/finally so
    # pytest's tmp_path cleanup can still remove the file.
    cfg.chmod(0o000)
    try:
        from nima_core.diagnostics import config_checks
        fake_repo = isolated_home / "fake-repo"
        (fake_repo / "nima-codex-hooks").mkdir(parents=True)
        monkeypatch.setattr(config_checks, "_repo_root", lambda: fake_repo)

        result = config_checks._agent_hooks()
        assert result.status is Status.ERROR
        assert result.metadata["codex"]["status"] == "config_read_failed"
        # Detail surfaces the read error, NOT a misleading "no reference" message.
        assert "read failed" in (result.detail or "").lower()
        assert "does not reference" not in (result.detail or "")
    finally:
        cfg.chmod(0o600)
