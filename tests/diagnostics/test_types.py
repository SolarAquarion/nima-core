"""Invariants for CheckResult and DiagnosticsReport."""
from __future__ import annotations

import json

from nima_core.diagnostics.types import CheckResult, DiagnosticsReport, Status


def _result(name: str, status: Status, **kwargs) -> CheckResult:
    return CheckResult(
        name=name,
        category=kwargs.pop("category", "test"),
        status=status,
        summary=kwargs.pop("summary", "ok"),
        **kwargs,
    )


def test_status_is_failure_only_for_error():
    assert Status.ERROR.is_failure()
    assert not Status.OK.is_failure()
    assert not Status.WARN.is_failure()
    assert not Status.SKIP.is_failure()


def test_check_result_to_dict_serializes_status_as_string():
    r = _result("a.b", Status.ERROR, summary="boom", detail="more", fix_hint="run x")
    d = r.to_dict()
    assert d["status"] == "error"
    assert d["name"] == "a.b"
    assert d["detail"] == "more"
    assert d["fix_hint"] == "run x"
    # Result must be JSON-serializable.
    json.dumps(d)


def test_check_result_is_immutable():
    r = _result("a.b", Status.OK)
    try:
        r.status = Status.ERROR  # type: ignore[misc]
    except Exception:
        return
    raise AssertionError("CheckResult must be frozen")


def test_diagnostics_report_aggregates_counts():
    results = [
        _result("a.ok1", Status.OK),
        _result("a.ok2", Status.OK),
        _result("a.warn", Status.WARN),
        _result("a.err", Status.ERROR),
        _result("a.skip", Status.SKIP),
    ]
    rep = DiagnosticsReport.from_results(results, duration_ms=42)
    assert rep.ok_count == 2
    assert rep.warn_count == 1
    assert rep.error_count == 1
    assert rep.skip_count == 1
    assert rep.duration_ms == 42
    assert rep.has_errors is True


def test_diagnostics_report_has_errors_false_when_clean():
    results = [_result("ok", Status.OK), _result("warn", Status.WARN)]
    rep = DiagnosticsReport.from_results(results, duration_ms=1)
    assert rep.has_errors is False


def test_diagnostics_report_to_dict_schema_v1():
    results = [_result("ok", Status.OK)]
    rep = DiagnosticsReport.from_results(results, duration_ms=10)
    payload = rep.to_dict()
    assert payload["version"] == 1
    assert payload["ok"] == 1
    assert payload["warn"] == 0
    assert payload["error"] == 0
    assert payload["skip"] == 0
    assert payload["duration_ms"] == 10
    assert isinstance(payload["checks"], list)
    # Stable JSON shape.
    json.dumps(payload)
