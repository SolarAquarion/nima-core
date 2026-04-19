"""Regression tests for the universal writer-lock discipline.

The primitive (``with_writer_lock``) was already solid — the gap was
coverage. These tests lock in that:

  1. The RLock migration lets helpers + caller both hold the lock
     without deadlocking.
  2. ``unified_db`` write helpers and ``GraphRepository`` methods take
     the lock automatically via their ``@_writer`` / ``@_locked_write``
     decorators.
  3. Two threads writing concurrently through helpers serialize cleanly
     (no SQLITE_BUSY, no races).
  4. The drift detector fires when a raw write bypasses the lock.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time

import pytest


@pytest.fixture
def tmp_db(tmp_path):
    from nima_core.storage.unified_db import (
        get_unified_conn,
        reset_schema_init_cache,
    )

    path = str(tmp_path / "wlock.db")
    # Create + close so schema exists.
    c = get_unified_conn(path)
    c.close()
    reset_schema_init_cache()
    yield path


def test_rlock_reentrancy_no_deadlock(tmp_db):
    """Nested ``with_writer_lock`` on the same thread must not deadlock."""
    from nima_core.storage.db_health import with_writer_lock, writer_lock_held_count

    with with_writer_lock(db_path=tmp_db):
        assert writer_lock_held_count() == 1
        with with_writer_lock(db_path=tmp_db):
            assert writer_lock_held_count() == 2
            with with_writer_lock(db_path=tmp_db):
                assert writer_lock_held_count() == 3
        assert writer_lock_held_count() == 1
    assert writer_lock_held_count() == 0


def test_helpers_reenter_caller_lock(tmp_db):
    """A caller that already holds the lock can still call a decorated helper."""
    from nima_core.storage.db_health import with_writer_lock, writer_lock_held_count
    from nima_core.storage.unified_db import get_unified_conn, upsert_entity

    conn = get_unified_conn(tmp_db)
    try:
        with with_writer_lock(db_path=tmp_db):
            outer_count = writer_lock_held_count()
            assert outer_count == 1

            eid, created = upsert_entity(conn, "alice", "Person")
            assert created is True
            assert eid > 0

            # Hold count dropped back to the outer count after the helper
            # released its re-entry. If upsert_entity had bypassed the
            # RLock decorator, the count would never have gone higher.
            assert writer_lock_held_count() == outer_count
    finally:
        conn.close()


def test_concurrent_writers_serialize(tmp_db):
    """Two threads hammering upsert_entity must not race or raise BUSY."""
    from nima_core.storage.unified_db import get_unified_conn, upsert_entity

    N = 20
    errors: list[BaseException] = []

    def worker(prefix: str) -> None:
        try:
            c = get_unified_conn(tmp_db)
            try:
                for i in range(N):
                    upsert_entity(c, f"{prefix}_{i}", "Person")
                c.commit()  # upsert_entity doesn't commit; caller's responsibility
            finally:
                c.close()
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("t1",))
    t2 = threading.Thread(target=worker, args=("t2",))
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    assert not t1.is_alive() and not t2.is_alive(), "threads hung — lock deadlock?"
    assert errors == [], f"concurrent writes raised: {errors}"

    # All 2*N entities present; no losses.
    c = get_unified_conn(tmp_db)
    try:
        count = c.execute(
            "SELECT COUNT(*) FROM entities WHERE type='Person'"
        ).fetchone()[0]
    finally:
        c.close()
    assert count == 2 * N, f"expected {2*N} entities, got {count}"


def test_graph_repository_writes_under_lock(tmp_db):
    """GraphRepository instance methods take the lock via @_locked_write."""
    from nima_core.storage.db_health import (
        with_writer_lock,
        writer_lock_held_count,
    )
    from nima_core.storage.graph_repository import GraphRepository

    repo = GraphRepository(db_path=tmp_db)

    # From a caller already inside the lock — helper re-enters, doesn't deadlock.
    with with_writer_lock(db_path=tmp_db):
        depth_before = writer_lock_held_count()
        eid, _ = repo.upsert_entity(name="bob", entity_type="Person")
        assert eid > 0
        assert writer_lock_held_count() == depth_before

    # From outside — helper takes the lock itself.
    eid2, _ = repo.upsert_entity(name="carol", entity_type="Person")
    assert eid2 > 0
    assert writer_lock_held_count() == 0


def test_drift_detector_flags_bypass(tmp_db, caplog):
    """With NIMA_WRITE_LOCK_STRICT=1, a write that bypasses with_writer_lock
    logs a WARNING on the first statement."""
    from nima_core.storage.db_health import writer_lock_held_count
    from nima_core.storage.unified_db import (
        get_unified_conn,
        reset_schema_init_cache,
    )

    os.environ["NIMA_WRITE_LOCK_STRICT"] = "1"
    try:
        reset_schema_init_cache()  # force re-init so tracer installs
        conn = get_unified_conn(tmp_db)
        try:
            caplog.set_level(logging.WARNING)
            # Bypass the decorated helper — raw INSERT with no lock.
            assert writer_lock_held_count() == 0
            conn.execute(
                "INSERT INTO entities (name, type, first_seen, last_seen, occurrence_count) "
                "VALUES ('bypass', 'Person', 0, 0, 1)"
            )
            conn.commit()
        finally:
            conn.close()
    finally:
        os.environ.pop("NIMA_WRITE_LOCK_STRICT", None)
        reset_schema_init_cache()

    drift_records = [
        r for r in caplog.records
        if "writer_lock_drift" in r.getMessage()
    ]
    assert drift_records, (
        "drift detector should have logged a WARNING for the unguarded INSERT"
    )


def test_db_path_of_accepts_str_and_path(tmp_db):
    """db_path_of takes a path directly (not just a conn) so decorators on
    functions that receive a path argument still engage the cross-process lock."""
    from pathlib import Path as _Path
    from nima_core.storage.db_health import db_path_of

    assert db_path_of(tmp_db) == tmp_db, "str path should round-trip"
    assert db_path_of(_Path(tmp_db)) == tmp_db, "Path object should round-trip"


def test_stdlib_connection_wrapper_carries_db_path():
    """Stdlib sqlite3.Connection rejects both attribute assignment AND
    weak references (both fail in Python 3.14). The `_StdlibConnWrapper`
    route in get_unified_conn is the only reliable way to stamp
    ``_nima_db_path`` on the stdlib-fallback path; db_path_of must
    retrieve it through the wrapper."""
    import sqlite3
    from nima_core.storage.db_health import db_path_of
    from nima_core.storage.unified_db import _StdlibConnWrapper

    # Confirm the prerequisites the wrapper exists to work around.
    raw = sqlite3.connect(":memory:")
    setattr_failed = False
    try:
        raw._nima_db_path = "/x"
    except AttributeError:
        setattr_failed = True
    weakref_failed = False
    try:
        import weakref
        weakref.ref(raw)
    except TypeError:
        weakref_failed = True
    raw.close()
    assert setattr_failed and weakref_failed, (
        "stdlib Connection behavior changed — revisit the wrapper rationale"
    )

    # The wrapper takes attribute assignment and db_path_of finds it.
    wrapped = _StdlibConnWrapper(sqlite3.connect(":memory:"))
    try:
        wrapped._nima_db_path = "/tmp/example.db"
        assert db_path_of(wrapped) == "/tmp/example.db"
        # SQL passthrough still works.
        wrapped.execute("CREATE TABLE t (id INTEGER)")
        wrapped.execute("INSERT INTO t VALUES (1)")
        wrapped.commit()
        row = wrapped.execute("SELECT COUNT(*) FROM t").fetchone()
        assert row[0] == 1
    finally:
        wrapped.close()


def test_drift_detector_does_not_log_raw_sql(tmp_db, caplog):
    """The drift warning must redact the statement body — memory text can
    contain user-sensitive content and should never land in logs."""
    from nima_core.storage.unified_db import (
        get_unified_conn,
        reset_schema_init_cache,
    )

    os.environ["NIMA_WRITE_LOCK_STRICT"] = "1"
    try:
        reset_schema_init_cache()
        conn = get_unified_conn(tmp_db)
        try:
            caplog.set_level(logging.WARNING)
            secret = "sensitive_user_text_abc123"
            conn.execute(
                "INSERT INTO entities (name, type, first_seen, last_seen, occurrence_count) "
                f"VALUES ('{secret}', 'Person', 0, 0, 1)"
            )
            conn.commit()
        finally:
            conn.close()
    finally:
        os.environ.pop("NIMA_WRITE_LOCK_STRICT", None)
        reset_schema_init_cache()

    drift_msgs = [
        r.getMessage() for r in caplog.records
        if "writer_lock_drift" in r.getMessage()
    ]
    assert drift_msgs, "drift detector should have fired"
    combined = " | ".join(drift_msgs)
    assert secret not in combined, (
        f"drift log leaked user content: {combined!r} contains {secret!r}"
    )


def test_drift_detector_silent_when_disabled(tmp_db, caplog):
    """With the env var unset, even unguarded writes produce no drift log."""
    from nima_core.storage.unified_db import (
        get_unified_conn,
        reset_schema_init_cache,
    )

    # Ensure not set.
    os.environ.pop("NIMA_WRITE_LOCK_STRICT", None)
    reset_schema_init_cache()
    conn = get_unified_conn(tmp_db)
    try:
        caplog.set_level(logging.WARNING)
        conn.execute(
            "INSERT INTO entities (name, type, first_seen, last_seen, occurrence_count) "
            "VALUES ('nobody', 'Person', 0, 0, 1)"
        )
        conn.commit()
    finally:
        conn.close()
        reset_schema_init_cache()

    drift_records = [
        r for r in caplog.records
        if "writer_lock_drift" in r.getMessage()
    ]
    assert not drift_records, "drift detector must be silent when env var unset"
