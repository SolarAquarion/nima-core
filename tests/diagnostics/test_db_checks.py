"""Coverage for the db.* checks against a real (temp) nima.db.

Each test points NIMA_DB_PATH at a fresh tmp DB so the checks exercise the
canonical open_nima_db path (which applies safety pragmas) and we can verify
both ok and failure modes without touching the operator's live DB.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from nima_core.diagnostics.types import Status


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    """Bootstrap an empty nima.db with base schema; redirect every entry point.

    Three things must agree on the same path:
      * ``db_checks._db_path()`` (what the checks query)
      * ``open_nima_db()`` (what physically creates and opens the file)
      * ``nima_runner.DEFAULT_DB_PATH`` (what the schema-version check inspects)

    All three trace back to ``nima_core.config.NIMA_DB_PATH``, which is
    captured into module namespaces at import time. Reloading the chain is
    fragile because ``open_nima_db`` reads ``unified_db.get_unified_conn``
    which reads its own captured config. Cleanest is to patch the resolved
    value at every consumer site — that keeps the test independent of the
    config module's internal caching.
    """
    db_dir = tmp_path / "memory"
    locks_dir = tmp_path / "locks"
    db_dir.mkdir(parents=True, exist_ok=True)
    locks_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "nima.db"

    monkeypatch.setenv("NIMA_HOME", str(tmp_path))
    monkeypatch.setattr(
        "nima_core.config.NIMA_HOME", tmp_path, raising=False
    )
    monkeypatch.setattr(
        "nima_core.config.NIMA_DB_PATH", db_path, raising=False
    )
    # db_checks captures NIMA_DB_PATH from nima_core.config at import time.
    from nima_core.diagnostics import db_checks
    monkeypatch.setattr(db_checks, "NIMA_DB_PATH", db_path, raising=False)

    # Bootstrap base schema by opening once with an explicit path. We use
    # the canonical entry point (open_nima_db) so the file we create has
    # the same pragmas the checks expect to see.
    from nima_core.storage.open import open_nima_db
    with open_nima_db(db_path) as conn:
        conn.execute("SELECT 1").fetchone()
    yield db_path


def test_db_exists_ok(fresh_db):
    from nima_core.diagnostics import db_checks
    result = db_checks._db_exists()
    assert result.status is Status.OK
    assert result.metadata["size_bytes"] > 0


def test_db_exists_error_when_missing(fresh_db, monkeypatch):
    fresh_db.unlink()
    from nima_core.diagnostics import db_checks
    result = db_checks._db_exists()
    assert result.status is Status.ERROR
    assert "not found" in result.summary


def test_db_integrity_ok(fresh_db):
    from nima_core.diagnostics import db_checks
    result = db_checks._db_integrity()
    assert result.status is Status.OK
    assert "ok" in result.summary


def test_db_pragmas_canonical_values(fresh_db):
    from nima_core.diagnostics import db_checks
    result = db_checks._db_pragmas()
    assert result.status is Status.OK, result.detail
    md = result.metadata
    assert str(md["journal_mode"]).lower() == "wal"
    assert str(md["foreign_keys"]) == "1"
    # busy_timeout is set in milliseconds; open_nima_db default is 5000.
    assert int(md["busy_timeout"]) >= 1000


def test_db_schema_version_reports_pending(fresh_db):
    """Fresh DB has no migration audit rows yet → all migrations pending."""
    from nima_core.diagnostics import db_checks
    result = db_checks._db_schema_version()
    assert result.status is Status.ERROR
    assert result.metadata["pending"], "expected at least one pending migration"
    assert "pending" in result.summary.lower()


def test_db_lock_state_no_lock(fresh_db):
    from nima_core.diagnostics import db_checks
    result = db_checks._db_lock_state()
    # Fresh tmp dir has no writer.lock file.
    assert result.status is Status.OK


def test_db_lock_state_dead_pid_warn(fresh_db, tmp_path):
    """A writer.lock pinning a dead PID should warn, not error."""
    lock = tmp_path / "locks" / "writer.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    # PID 0 / huge number = "definitely not running"
    lock.write_text("99999999")
    from nima_core.diagnostics import db_checks
    result = db_checks._db_lock_state()
    assert result.status is Status.WARN
    assert "dead PID" in result.summary


def test_db_lock_state_rejects_forged_invalid_pids(fresh_db, tmp_path):
    """Forged lock files (negative / zero / non-int PIDs) must NOT
    reach os.kill — on POSIX, os.kill with a non-positive arg has
    process-group semantics, undefined for a liveness probe.
    Regression for PR #367 third-pass review."""
    import json as _json
    lock = tmp_path / "locks" / "writer.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    from nima_core.diagnostics import db_checks

    # Include True/False — `bool` is an `int` subclass in Python and would
    # slip past a naive `isinstance(pid, int)` check; the canonical
    # contract rejects them explicitly.
    for forged_pid in (-1, 0, -99999, 1.5, "not-an-int", True, False):
        lock.write_text(_json.dumps({"pid": forged_pid, "host": "forge"}))
        result = db_checks._db_lock_state()
        # Should treat as "no PID" rather than calling os.kill on garbage
        assert result.status is Status.OK, (
            f"forged pid={forged_pid!r} produced status={result.status}"
        )
        assert "no PID" in result.summary, (
            f"forged pid={forged_pid!r} summary={result.summary!r}"
        )


def test_db_lock_state_reads_json_format(fresh_db, tmp_path):
    """Regression for PR #367 review feedback: writer_lock now writes a
    JSON identity blob, not a bare-int PID. Doctor's parser must read
    JSON form correctly — earlier tokenize-by-whitespace + int(tok)
    silently regressed to "no PID" for every JSON lock file."""
    import json as _json
    lock = tmp_path / "locks" / "writer.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(_json.dumps({
        "pid": 99999999,
        "host": "test",
        "acquired_at": 1234567890.0,
    }))
    from nima_core.diagnostics import db_checks
    result = db_checks._db_lock_state()
    # Must extract the dead PID from the JSON, not silently fall through
    # to "no PID" — the failure mode before the fix.
    assert result.status is Status.WARN
    assert "dead PID 99999999" in result.summary


def test_db_enrichment_coverage_empty_db(fresh_db):
    from nima_core.diagnostics import db_checks
    result = db_checks._db_enrichment_coverage()
    assert result.status is Status.OK
    assert result.metadata["total"] == 0
