"""CLI behavior: exit codes, --strict, --list, unknown check names."""
from __future__ import annotations

import json
from io import StringIO
from contextlib import redirect_stdout, redirect_stderr

import pytest

from nima_core import diagnostics
from nima_core.diagnostics.__main__ import main as cli_main
from nima_core.diagnostics.types import CheckResult, Status


@pytest.fixture
def fake_registry(monkeypatch):
    saved = dict(diagnostics._REGISTRY)
    diagnostics._REGISTRY.clear()

    def ok():
        return CheckResult(name="test.ok", category="test", status=Status.OK, summary="ok")

    def warn():
        return CheckResult(name="test.warn", category="test", status=Status.WARN, summary="warn")

    def err():
        return CheckResult(name="test.err", category="test", status=Status.ERROR, summary="bad")

    diagnostics.register("test.ok", ok)
    diagnostics.register("test.warn", warn)
    diagnostics.register("test.err", err)
    yield
    diagnostics._REGISTRY.clear()
    diagnostics._REGISTRY.update(saved)


def test_default_run_returns_zero_even_with_errors(fake_registry):
    rc = cli_main(["--no-color"])
    # Default (non-strict) returns 0 — humans see the report and decide.
    assert rc == 0


def test_strict_run_returns_one_on_error(fake_registry):
    rc = cli_main(["--strict", "--no-color"])
    assert rc == 1


def test_strict_run_returns_zero_when_clean(fake_registry):
    rc = cli_main(["--strict", "--no-color", "test.ok"])
    assert rc == 0


def test_strict_treats_warn_as_error_when_flagged(fake_registry):
    rc = cli_main(["--strict", "--treat-warn-as-error", "--no-color", "test.warn"])
    assert rc == 1


def test_unknown_check_returns_two(fake_registry):
    rc = cli_main(["--no-color", "bogus.check"])
    assert rc == 2


def test_list_prints_registered_names(fake_registry, capsys):
    rc = cli_main(["--list"])
    assert rc == 0
    captured = capsys.readouterr().out
    assert "test.ok" in captured
    assert "test.warn" in captured
    assert "test.err" in captured


def test_json_output_is_valid(fake_registry, capsys):
    rc = cli_main(["--json"])
    captured = capsys.readouterr().out
    payload = json.loads(captured)
    assert payload["version"] == 1
    assert payload["ok"] == 1
    assert payload["warn"] == 1
    assert payload["error"] == 1
    assert {c["name"] for c in payload["checks"]} == {"test.ok", "test.warn", "test.err"}
