"""Coverage for env_checks: required-env registry, conditional applies(), patterns."""
from __future__ import annotations

import importlib

import pytest

from nima_core.diagnostics.types import Status


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Point NIMA_HOME at tmp, clear NIMA_* env, reload env_checks.

    env_checks computes _ENV_FILE at module import time, so we have to
    reload the module after monkeypatching NIMA_HOME.
    """
    monkeypatch.setenv("NIMA_HOME", str(tmp_path))
    for key in list(__import__("os").environ.keys()):
        if key.startswith("NIMA_") or key in {"TELEGRAM_CHAT_ID", "OPENCLAW_SESSION_KEY"}:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NIMA_HOME", str(tmp_path))

    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    return tmp_path


def _write_env(home, lines):
    (home / ".env").write_text("\n".join(lines))


def test_env_file_exists_ok(isolated_env):
    _write_env(isolated_env, ["NIMA_BOT_NAME=test"])
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_file_exists()
    assert result.status is Status.OK


def test_env_file_exists_error_when_missing(isolated_env):
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_file_exists()
    assert result.status is Status.ERROR


def test_env_required_critical_missing_errors(isolated_env):
    _write_env(isolated_env, [])  # empty file
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_required()
    assert result.status is Status.ERROR
    # NIMA_BOT_NAME, NIMA_API_URL, NIMA_CORE_PATH, NIMA_LLM_BASE_URL,
    # NIMA_LLM_MODEL, NIMA_LLM_API_KEY (default provider != ollama)
    assert "missing_critical" in result.metadata
    assert "NIMA_BOT_NAME" in result.metadata["missing_critical"]
    assert "NIMA_API_URL" in result.metadata["missing_critical"]


def test_env_required_pattern_validation(isolated_env):
    _write_env(
        isolated_env,
        [
            "NIMA_BOT_NAME=lilu",
            "NIMA_API_URL=not-a-url",  # fails pattern ^https?://
            "NIMA_CORE_PATH=/tmp/x",
            "NIMA_LLM_PROVIDER=ollama",
            "NIMA_LLM_BASE_URL=http://localhost:11434",
            "NIMA_LLM_MODEL=test",
        ],
    )
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_required()
    assert result.status is Status.ERROR
    assert "NIMA_API_URL" in result.metadata["invalid_values"]


def test_env_required_telegram_chat_id_must_be_numeric(isolated_env):
    _write_env(
        isolated_env,
        [
            "NIMA_BOT_NAME=lilu",
            "NIMA_API_URL=http://127.0.0.1:8766",
            "NIMA_CORE_PATH=/tmp/x",
            "NIMA_LLM_PROVIDER=ollama",
            "NIMA_LLM_BASE_URL=http://localhost:11434",
            "NIMA_LLM_MODEL=test",
            "TELEGRAM_CHAT_ID=not_a_number",  # fails ^-?\d+$
        ],
    )
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_required()
    assert result.status is Status.ERROR
    assert "TELEGRAM_CHAT_ID" in result.metadata["invalid_values"]


def test_env_required_federation_leaf_demands_hub_url(isolated_env):
    """Conditional applies(): NIMA_FEDERATION_HUB_URL is required iff role=leaf."""
    base = [
        "NIMA_BOT_NAME=lilu",
        "NIMA_API_URL=http://127.0.0.1:8766",
        "NIMA_CORE_PATH=/tmp/x",
        "NIMA_LLM_PROVIDER=ollama",
        "NIMA_LLM_BASE_URL=http://localhost:11434",
        "NIMA_LLM_MODEL=test",
    ]

    # role=disabled: hub URL not required.
    _write_env(isolated_env, base + ["NIMA_FEDERATION_ROLE=disabled"])
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_required()
    assert "NIMA_FEDERATION_HUB_URL" not in result.metadata.get("missing_critical", [])

    # role=leaf: hub URL is now critical.
    _write_env(isolated_env, base + ["NIMA_FEDERATION_ROLE=leaf"])
    importlib.reload(env_checks)
    result = env_checks._env_required()
    assert result.status is Status.ERROR
    assert "NIMA_FEDERATION_HUB_URL" in result.metadata["missing_critical"]


def test_env_required_ollama_skips_api_key(isolated_env):
    """LLM provider=ollama doesn't require NIMA_LLM_API_KEY."""
    _write_env(
        isolated_env,
        [
            "NIMA_BOT_NAME=lilu",
            "NIMA_API_URL=http://127.0.0.1:8766",
            "NIMA_CORE_PATH=/tmp/x",
            "NIMA_LLM_PROVIDER=ollama",
            "NIMA_LLM_BASE_URL=http://localhost:11434",
            "NIMA_LLM_MODEL=test",
        ],
    )
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_required()
    # NIMA_LLM_API_KEY should not be flagged as missing critical.
    assert "NIMA_LLM_API_KEY" not in result.metadata.get("missing_critical", [])


def test_env_required_openai_demands_api_key(isolated_env):
    """LLM provider=openai (default) DOES require NIMA_LLM_API_KEY."""
    _write_env(
        isolated_env,
        [
            "NIMA_BOT_NAME=lilu",
            "NIMA_API_URL=http://127.0.0.1:8766",
            "NIMA_CORE_PATH=/tmp/x",
            # NIMA_LLM_PROVIDER unset → defaults to openai per registry
            "NIMA_LLM_BASE_URL=https://api.openai.com/v1",
            "NIMA_LLM_MODEL=gpt-4o-mini",
        ],
    )
    from nima_core.diagnostics import env_checks
    importlib.reload(env_checks)
    result = env_checks._env_required()
    assert result.status is Status.ERROR
    assert "NIMA_LLM_API_KEY" in result.metadata["missing_critical"]
