"""Runner mechanics: register, run_check, run_all, safe_check."""
from __future__ import annotations

import pytest

from nima_core import diagnostics
from nima_core.diagnostics.types import CheckResult, Status


@pytest.fixture
def isolated_registry(monkeypatch):
    """Replace the package registry with a clean one for the duration of a test.

    The package auto-registers checks at import time. Tests that mutate the
    registry would leak across test boundaries without this fixture.
    """
    saved = dict(diagnostics._REGISTRY)
    diagnostics._REGISTRY.clear()
    yield diagnostics._REGISTRY
    diagnostics._REGISTRY.clear()
    diagnostics._REGISTRY.update(saved)


def _ok(name: str = "test.ok") -> CheckResult:
    return CheckResult(
        name=name, category="test", status=Status.OK, summary="ok"
    )


def test_register_requires_dotted_name(isolated_registry):
    with pytest.raises(ValueError):
        diagnostics.register("nodot", lambda: _ok())


def test_register_replaces_existing(isolated_registry):
    diagnostics.register("test.x", lambda: _ok("test.x"))
    diagnostics.register("test.x", lambda: CheckResult(
        name="test.x", category="test", status=Status.WARN, summary="replaced"
    ))
    result = diagnostics.run_check("test.x")
    assert result.status is Status.WARN


def test_run_check_unknown_returns_error_not_raise(isolated_registry):
    result = diagnostics.run_check("nope.notthere")
    assert result.status is Status.ERROR
    assert "unknown check" in result.summary


def test_safe_check_converts_exception_to_error_result(isolated_registry):
    def boom() -> CheckResult:
        raise RuntimeError("kaboom")

    diagnostics.register("test.boom", boom)
    result = diagnostics.run_check("test.boom")
    assert result.status is Status.ERROR
    assert "RuntimeError" in result.summary
    assert "kaboom" in result.summary
    assert result.detail and "kaboom" in result.detail


def test_safe_check_preserves_returned_duration(isolated_registry):
    def slow() -> CheckResult:
        return CheckResult(
            name="test.slow",
            category="test",
            status=Status.OK,
            summary="ok",
            duration_ms=999,
        )

    diagnostics.register("test.slow", slow)
    result = diagnostics.run_check("test.slow")
    assert result.duration_ms == 999


def test_run_all_aggregates(isolated_registry):
    diagnostics.register("a.ok", lambda: _ok("a.ok"))
    diagnostics.register("b.warn", lambda: CheckResult(
        name="b.warn", category="test", status=Status.WARN, summary="warn"
    ))
    diagnostics.register("c.err", lambda: CheckResult(
        name="c.err", category="test", status=Status.ERROR, summary="bad"
    ))

    report = diagnostics.run_all()
    assert report.ok_count == 1
    assert report.warn_count == 1
    assert report.error_count == 1
    assert report.has_errors is True


def test_run_all_filter_only(isolated_registry):
    diagnostics.register("a.x", lambda: _ok("a.x"))
    diagnostics.register("a.y", lambda: _ok("a.y"))
    diagnostics.register("b.z", lambda: _ok("b.z"))
    report = diagnostics.run_all(only=["a.x", "b.z"])
    assert {c.name for c in report.checks} == {"a.x", "b.z"}


def test_registered_checks_lists_in_insertion_order(isolated_registry):
    diagnostics.register("zzz.late", lambda: _ok("zzz.late"))
    diagnostics.register("aaa.early", lambda: _ok("aaa.early"))
    assert diagnostics.registered_checks() == ["zzz.late", "aaa.early"]
