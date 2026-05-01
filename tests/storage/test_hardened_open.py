"""Tests for nima_core.storage.open — hardened DB connection entry point.

Locks two guarantees:

  1. Every write path in the codebase that routes through
     ``open_nima_db()`` inherits ``SAFETY_PRAGMAS`` — readers can
     see the pragmas actually in effect on the returned connection.
  2. ``writer_lock()`` is a cross-process fcntl lock. A second
     acquire attempt from another process while the first holds the
     lock either waits for release or times out cleanly — never
     silently both-succeeds.

Distinct from ``tests/storage/test_writer_lock.py`` which exercises
``db_health.with_writer_lock`` (the in-process thread mutex).
"""

from __future__ import annotations

import multiprocessing
import os
import sqlite3
import time
from pathlib import Path

import pytest

# Per-module fork context. Using get_context("fork") scopes the start
# method to this file instead of mutating the process-wide default via
# set_start_method, which would perturb any other test that expects
# the default "spawn"/"forkserver" behavior.
_MP_CTX = multiprocessing.get_context("fork")


# ── open_nima_db ────────────────────────────────────────────────────────────


def test_open_nima_db_applies_safety_pragmas(tmp_path: Path, monkeypatch) -> None:
    """Every writer must see the centrally defined SAFETY_PRAGMAS."""
    db = tmp_path / "nima.db"
    monkeypatch.setenv("NIMA_DB_PATH", str(db))
    import nima_core.config as cfg
    monkeypatch.setattr(cfg, "NIMA_DB_PATH", db)

    from nima_core.storage import open_nima_db
    conn = open_nima_db(db)
    try:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        sync = conn.execute("PRAGMA synchronous").fetchone()[0]

        assert str(journal).lower() == "wal"
        assert int(busy) >= 5000
        assert int(fk) == 1
        # synchronous=NORMAL is integer value 1
        assert int(sync) == 1
    finally:
        conn.close()


def test_open_nima_db_readonly_refuses_writes(tmp_path: Path, monkeypatch) -> None:
    """readonly=True must reject INSERTs — guards against accidental writes
    via a path that was supposed to be a read."""
    db = tmp_path / "nima.db"
    monkeypatch.setenv("NIMA_DB_PATH", str(db))
    import nima_core.config as cfg
    monkeypatch.setattr(cfg, "NIMA_DB_PATH", db)

    from nima_core.storage import open_nima_db
    # Create the DB first via a writer so the readonly open has a file.
    writer = open_nima_db(db)
    writer.execute("CREATE TABLE IF NOT EXISTS sentinel (id INTEGER)")
    writer.commit()
    writer.close()

    ro = open_nima_db(db, readonly=True)
    try:
        # Read still works
        ro.execute("SELECT count(*) FROM sentinel").fetchone()
        # Write must fail. SQLite reports readonly-DB writes as
        # OperationalError — anything else is an unrelated regression
        # and should surface as a test failure, not a silent pass.
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO sentinel VALUES (1)")
    finally:
        ro.close()


# ── writer_lock (cross-process) ──────────────────────────────────────────────


def test_writer_lock_serializes_within_process(tmp_path: Path) -> None:
    """Two sequential acquires in the same process both succeed."""
    lock_path = tmp_path / "writer.lock"
    from nima_core.storage import writer_lock

    with writer_lock(lock_path=lock_path, timeout=1.0):
        pass
    # Second acquire, after release, must still succeed promptly
    with writer_lock(lock_path=lock_path, timeout=1.0):
        pass


def test_writer_lock_records_pid(tmp_path: Path) -> None:
    """Lock file now stores a JSON identity blob (pid, start_time, host,
    acquired_at) so contenders can run PID-reuse detection. The PID is
    still front-and-center for doctor / observability."""
    import json as _json
    lock_path = tmp_path / "writer.lock"
    from nima_core.storage import writer_lock

    with writer_lock(lock_path=lock_path, timeout=1.0):
        ident = _json.loads(lock_path.read_text())
        assert ident["pid"] == os.getpid()
        assert ident["host"]  # whatever socket.gethostname() returns
        assert ident["version"] == 1


def _holder_child(lock_path: str, ready_fd: int, hold_seconds: float) -> None:
    """Child process: acquire the lock, signal parent, hold for N seconds."""
    from nima_core.storage import writer_lock
    with writer_lock(lock_path=Path(lock_path), timeout=1.0):
        # Signal parent we have the lock
        os.write(ready_fd, b"1")
        os.close(ready_fd)
        time.sleep(hold_seconds)


def test_writer_lock_blocks_across_processes(tmp_path: Path) -> None:
    """Core guarantee: a second process cannot hold the lock while the
    first does. Parent times out with a clear TimeoutError."""
    lock_path = tmp_path / "writer.lock"
    from nima_core.storage import writer_lock

    read_fd, write_fd = os.pipe()

    proc = _MP_CTX.Process(
        target=_holder_child, args=(str(lock_path), write_fd, 2.0)
    )
    proc.start()
    # Close parent's write end so we can detect EOF if child crashes
    os.close(write_fd)

    try:
        # Wait until child holds the lock (it writes "1" to the pipe)
        assert os.read(read_fd, 1) == b"1", "child failed to acquire lock"

        # Now the child holds the lock. A short-timeout acquire in
        # the parent must raise TimeoutError rather than block forever
        # or silently double-acquire.
        t0 = time.monotonic()
        with pytest.raises(TimeoutError) as excinfo:
            with writer_lock(lock_path=lock_path, timeout=0.5):
                pass
        elapsed = time.monotonic() - t0

        # The timeout should fire close to the requested 0.5s (with
        # generous slack for CI jitter), and the error message should
        # name the holder's PID so operators can act on it.
        assert 0.4 <= elapsed <= 3.0, f"unexpected timeout elapsed {elapsed:.2f}s"
        assert str(proc.pid) in str(excinfo.value), (
            "TimeoutError must identify the PID holding the lock"
        )
    finally:
        os.close(read_fd)
        proc.join(timeout=5.0)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=1.0)


def test_writer_lock_releases_on_exception(tmp_path: Path) -> None:
    lock_path = tmp_path / "writer.lock"
    from nima_core.storage import writer_lock

    class _Boom(RuntimeError):
        pass

    with pytest.raises(_Boom):
        with writer_lock(lock_path=lock_path, timeout=1.0):
            raise _Boom()

    # Lock must be released after the exception — next acquire is instant
    t0 = time.monotonic()
    with writer_lock(lock_path=lock_path, timeout=0.5):
        pass
    assert time.monotonic() - t0 < 0.5, "lock was not released on exception"


def test_writer_lock_timeout_zero_fails_fast(tmp_path: Path) -> None:
    """timeout=0 with an already-held lock must raise immediately,
    not hang."""
    lock_path = tmp_path / "writer.lock"
    from nima_core.storage import writer_lock

    read_fd, write_fd = os.pipe()
    proc = _MP_CTX.Process(
        target=_holder_child, args=(str(lock_path), write_fd, 1.5)
    )
    proc.start()
    os.close(write_fd)

    try:
        assert os.read(read_fd, 1) == b"1"
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            with writer_lock(lock_path=lock_path, timeout=0.0):
                pass
        assert time.monotonic() - t0 < 0.5, "timeout=0 should be near-instant"
    finally:
        os.close(read_fd)
        proc.join(timeout=3.0)
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=1.0)
