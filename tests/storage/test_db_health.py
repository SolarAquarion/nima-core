"""Tests for nima_core.storage.db_health."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest

from nima_core.storage.db_health import (
    apply_safety_pragmas,
    SAFETY_PRAGMAS,
    DBHealthStatus,
    get_db_health,
    set_db_health,
    mark_db_corrupt,
    run_integrity_check,
    reset_health_for_tests,
    guard_db_errors,
)


def test_apply_safety_pragmas_sets_every_pragma():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "t.db"
        conn = sqlite3.connect(str(path))
        apply_safety_pragmas(conn)

        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2  # MEMORY
        assert conn.execute("PRAGMA mmap_size").fetchone()[0] > 0
        assert conn.execute("PRAGMA cache_size").fetchone()[0] != 0
        assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000
        conn.close()


def test_apply_safety_pragmas_is_idempotent():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "t.db"
        conn = sqlite3.connect(str(path))
        apply_safety_pragmas(conn)
        apply_safety_pragmas(conn)  # second call must not raise
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        conn.close()


def test_safety_pragmas_include_journal_mode():
    """journal_mode must come first so later PRAGMAs see the right journal."""
    assert SAFETY_PRAGMAS[0] == ("journal_mode", "WAL")


# ---------------------------------------------------------------------------
# A2: health state + integrity check
# ---------------------------------------------------------------------------


def test_health_unknown_by_default():
    reset_health_for_tests()
    assert get_db_health("/some/path/never/seen") is DBHealthStatus.UNKNOWN


def test_set_and_get_health():
    reset_health_for_tests()
    set_db_health("/p", DBHealthStatus.OK)
    assert get_db_health("/p") is DBHealthStatus.OK


def test_mark_corrupt_is_sticky_until_reset():
    reset_health_for_tests()
    set_db_health("/p", DBHealthStatus.OK)
    mark_db_corrupt("/p", reason="test")
    assert get_db_health("/p") is DBHealthStatus.CORRUPT
    # set_db_health must not overwrite CORRUPT
    set_db_health("/p", DBHealthStatus.OK)
    assert get_db_health("/p") is DBHealthStatus.CORRUPT
    # reset_health_for_tests clears it
    reset_health_for_tests()
    assert get_db_health("/p") is DBHealthStatus.UNKNOWN


def test_run_integrity_check_ok(tmp_path):
    path = tmp_path / "good.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    try:
        ok, details = run_integrity_check(conn)
        assert ok is True
        assert details == "ok"
    finally:
        conn.close()


def test_run_integrity_check_detects_bad_file(tmp_path):
    path = tmp_path / "bad.db"
    # Make a file that looks sqlite-ish but has garbage in page 2
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE memory_nodes(id INTEGER PRIMARY KEY, text TEXT)")
    c.execute("INSERT INTO memory_nodes(id, text) VALUES (1, 'x')")
    c.commit()
    c.close()

    data = bytearray(path.read_bytes())
    for i in range(4096, min(8192, len(data))):
        data[i] = 0xFF
    path.write_bytes(bytes(data))

    conn = sqlite3.connect(str(path))
    try:
        ok, details = run_integrity_check(conn)
        assert ok is False
        assert details != "ok"
    finally:
        conn.close()


def test_integrity_gate_flips_health_on_open(tmp_path, monkeypatch):
    """get_unified_conn should populate the health flag on first open."""
    reset_health_for_tests()
    db = tmp_path / "gate.db"

    # Force unified_db to use this path
    import nima_core.storage.unified_db as udb
    udb.reset_schema_init_cache()

    conn = udb.get_unified_conn(db)
    try:
        assert get_db_health(str(db)) is DBHealthStatus.OK
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# A3: guard_db_errors
# ---------------------------------------------------------------------------


def test_guard_catches_malformed(tmp_path):
    reset_health_for_tests()
    path = tmp_path / "mal.db"
    # Write a file that has a valid SQLite header but garbage after
    path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4080)
    conn = sqlite3.connect(str(path))

    @guard_db_errors(path=str(path), default=[])
    def query():
        return conn.execute("SELECT * FROM sqlite_master").fetchall()

    result = query()
    assert result == []
    assert get_db_health(str(path)) is DBHealthStatus.CORRUPT
    conn.close()


def test_guard_re_raises_non_corruption_value_error():
    reset_health_for_tests()

    @guard_db_errors(path="/p", default=None)
    def raiser():
        raise ValueError("not a db error")

    with pytest.raises(ValueError):
        raiser()


def test_guard_re_raises_operational_error_that_is_not_corruption():
    """OperationalError for 'no such table' must NOT flip health to CORRUPT."""
    reset_health_for_tests()

    @guard_db_errors(path="/p", default=[])
    def missing_table():
        raise sqlite3.OperationalError("no such table: nonexistent")

    # Non-DatabaseError operational errors pass through; even if we caught
    # them, the message does not match corruption patterns.
    with pytest.raises(sqlite3.OperationalError):
        missing_table()
    assert get_db_health("/p") is DBHealthStatus.UNKNOWN


def test_guard_preserves_function_name():
    @guard_db_errors(path="/p", default=None)
    def named_function():
        return 42

    assert named_function.__name__ == "named_function"
    assert named_function() == 42
