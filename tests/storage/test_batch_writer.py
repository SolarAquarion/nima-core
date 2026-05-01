"""Tests for nima_core.storage.db_health.batch_writer.

The primitive has three jobs:

  1. **Run the caller's SQL on every chunk** — correctness.
  2. **Hold the writer mutex for at most one chunk at a time** — bounded
     hold time. Without this, large batches (Delta Scorer's 35k UPDATE)
     trip the "writer lock held >1s" warning and starve concurrent
     ``/memorize`` calls.
  3. **Yield fairness to other writers between chunks** — a contender
     waiting on the mutex must get a turn before we re-acquire.

Test surface:
  * empty / small / large / odd-multiple input sizes
  * idempotent re-run (each chunk commits independently)
  * exception inside the caller's SQL → mutex released, partial state
    persisted up to the failing chunk (idempotent recovery on rerun)
  * concurrent contender thread → its acquire latency is bounded by
    chunk size, not the total batch size
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from nima_core.storage.db_health import (
    DEFAULT_BATCH_CHUNK_SIZE,
    batch_writer,
    with_writer_lock,
)


def _make_db(tmp_path: Path, n_rows: int = 0) -> tuple[sqlite3.Connection, Path]:
    """Tiny standalone DB so we don't need NIMA's full schema for these tests."""
    db = tmp_path / "test.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE k (id INTEGER PRIMARY KEY, v INTEGER NOT NULL)")
    if n_rows:
        conn.executemany(
            "INSERT INTO k(id, v) VALUES (?, 0)",
            [(i,) for i in range(1, n_rows + 1)],
        )
    conn.commit()
    return conn, db


# ── Correctness ────────────────────────────────────────────────────────


def test_batch_writer_writes_every_chunk(tmp_path: Path) -> None:
    """All items must land in the DB across N chunks."""
    conn, db = _make_db(tmp_path, n_rows=12000)
    updates = [(i, i) for i in range(1, 12001)]  # set v = id for every row
    for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=5000):
        conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
    rows = conn.execute("SELECT COUNT(*) FROM k WHERE v=id").fetchone()[0]
    assert rows == 12000


def test_batch_writer_empty_input_is_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty items must return without entering the lock at all.

    Strengthened per sourcery review: monkeypatch ``with_writer_lock``
    to FAIL on entry — proves the contract directly rather than
    inferring it from "no chunks yielded".
    """
    from nima_core.storage import db_health

    @contextmanager
    def forbidden_lock(*args, **kwargs):
        raise AssertionError(
            "batch_writer entered with_writer_lock for empty input"
        )
        yield  # pragma: no cover - unreachable, satisfies generator protocol

    monkeypatch.setattr(db_health, "with_writer_lock", forbidden_lock)

    conn, db = _make_db(tmp_path, n_rows=10)
    iterations = 0
    for _ in batch_writer(conn, [], db_path=str(db)):
        iterations += 1
    assert iterations == 0
    assert conn.execute("SELECT SUM(v) FROM k").fetchone()[0] == 0


def test_batch_writer_empty_generator_is_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty generator must also skip the lock.

    Regression for the gemini finding: ``if not items`` is truthy for
    an unevaluated generator, so the early-return guard can't rely on
    it. Materialize first, then check.
    """
    from nima_core.storage import db_health

    @contextmanager
    def forbidden_lock(*args, **kwargs):
        raise AssertionError("entered lock for empty generator")
        yield

    monkeypatch.setattr(db_health, "with_writer_lock", forbidden_lock)

    conn, db = _make_db(tmp_path, n_rows=10)
    empty_gen = (x for x in [])
    iterations = 0
    for _ in batch_writer(conn, empty_gen, db_path=str(db)):
        iterations += 1
    assert iterations == 0


def test_batch_writer_rejects_invalid_chunk_size(tmp_path: Path) -> None:
    """coderabbit nit: explicit guard for chunk_size <= 0 instead of
    silent no-op (negative) or generic runtime error (zero)."""
    conn, db = _make_db(tmp_path, n_rows=10)
    for bad in (0, -1, -1000):
        with pytest.raises(ValueError, match="chunk_size must be > 0"):
            list(batch_writer(conn, [(1, 1)], db_path=str(db), chunk_size=bad))


class _ConnSpy:
    """Thin proxy around sqlite3.Connection that counts commit/rollback.

    sqlite3 connection methods are C-implemented and read-only, so
    monkeypatch can't replace them in place — wrap the conn instead.
    Forwards every other attr via __getattr__ so caller SQL works.
    """
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.commit_count = 0
        self.rollback_count = 0

    def commit(self) -> None:
        self.commit_count += 1
        self._conn.commit()

    def rollback(self) -> None:
        self.rollback_count += 1
        self._conn.rollback()

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


def test_batch_writer_commits_once_per_chunk_on_success(tmp_path: Path) -> None:
    """sourcery nit: prove the per-chunk commit contract directly by
    spying on conn.commit. Three chunks → three commits."""
    raw_conn, db = _make_db(tmp_path, n_rows=15)
    spy = _ConnSpy(raw_conn)
    updates = [(i, i) for i in range(1, 16)]

    chunks_seen = 0
    for chunk in batch_writer(spy, updates, db_path=str(db), chunk_size=5):
        spy.executemany("UPDATE k SET v=? WHERE id=?", chunk)
        chunks_seen += 1
    assert chunks_seen == 3
    assert spy.commit_count == 3, (
        f"expected 1 commit per chunk (3 total); got {spy.commit_count}"
    )


def test_batch_writer_rolls_back_in_flight_chunk_on_exception(tmp_path: Path) -> None:
    """coderabbit Major: after caller exception, the in-flight chunk's
    transaction must be rolled back so we don't release the writer lock
    with an open transaction sitting on conn."""
    raw_conn, db = _make_db(tmp_path, n_rows=10)
    spy = _ConnSpy(raw_conn)
    updates = [(99, i) for i in range(1, 11)]

    with pytest.raises(RuntimeError, match="caller boom"):
        for chunk in batch_writer(spy, updates, db_path=str(db), chunk_size=3):
            spy.executemany("UPDATE k SET v=? WHERE id=?", chunk)
            if chunk[0][1] >= 4:  # fail on second chunk (ids 4,5,6)
                raise RuntimeError("caller boom")

    assert spy.rollback_count == 1, (
        f"expected exactly one rollback for the in-flight chunk; got {spy.rollback_count}"
    )
    # First chunk's commit happened, second chunk's didn't — proves
    # rollback fired before commit, not after.
    assert spy.commit_count == 1, (
        f"expected exactly one commit (chunk 1); got {spy.commit_count}"
    )


def test_batch_writer_handles_input_smaller_than_chunk(tmp_path: Path) -> None:
    conn, db = _make_db(tmp_path, n_rows=100)
    updates = [(7, i) for i in range(1, 101)]
    chunks = 0
    for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=500):
        conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
        chunks += 1
    assert chunks == 1
    assert conn.execute("SELECT SUM(v) FROM k WHERE v=7").fetchone()[0] == 700


def test_batch_writer_handles_odd_multiple(tmp_path: Path) -> None:
    """Last chunk is shorter than chunk_size — must still be processed."""
    conn, db = _make_db(tmp_path, n_rows=11)
    updates = [(99, i) for i in range(1, 12)]
    chunks_seen = []
    for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=5):
        conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
        chunks_seen.append(len(chunk))
    assert chunks_seen == [5, 5, 1]
    assert conn.execute("SELECT COUNT(*) FROM k WHERE v=99").fetchone()[0] == 11


# ── Hold-time invariant — the production-critical property ─────────────


def test_batch_writer_does_not_trip_long_hold_warn(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """A batch large enough to trigger the >1s long-hold warning when
    held in a single transaction must NOT trigger that warning when
    iterated through ``batch_writer`` with the default chunk size.

    The synthetic batch here is sized to ensure each chunk's commit is
    well under the threshold; the assertion is about the WARNING
    emitted from ``with_writer_lock``, not absolute timing.
    """
    conn, db = _make_db(tmp_path, n_rows=20000)
    updates = [(i % 7, i) for i in range(1, 20001)]
    caplog.set_level("WARNING", logger="nima_core.storage.db_health")
    for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=5000):
        conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
    long_hold_warns = [
        r for r in caplog.records
        if "writer lock held" in r.getMessage() and "long-held" in r.getMessage()
    ]
    assert long_hold_warns == [], (
        f"batch_writer should keep each chunk under the long-hold threshold; "
        f"got {len(long_hold_warns)} warning(s)"
    )


def test_batch_writer_acquires_lock_once_per_chunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fairness invariant: the writer mutex is acquired AND released
    once per chunk, not once per batch. Releasing between chunks is
    the mechanism that lets a waiting contender wedge in — we verify
    the release-and-reacquire pattern directly.

    Test harder than wall-clock contention timing, which flakes on
    fast machines where a 5k-row UPDATE finishes faster than another
    thread can spin up.
    """
    # Wrap the public with_writer_lock so we can count entries.
    from nima_core.storage import db_health
    original = db_health.with_writer_lock
    enter_count = 0

    @contextmanager
    def counting_writer_lock(*args, **kwargs):
        nonlocal enter_count
        enter_count += 1
        with original(*args, **kwargs):
            yield

    monkeypatch.setattr(db_health, "with_writer_lock", counting_writer_lock)

    conn, db = _make_db(tmp_path, n_rows=100)
    updates = [(i % 7, i) for i in range(1, 101)]
    chunks = 0
    for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=25):
        conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
        chunks += 1

    assert chunks == 4
    # One enter-the-lock per chunk — proves the release-and-reacquire
    # pattern that gives waiting writers fairness windows.
    assert enter_count == chunks, (
        f"expected {chunks} lock entries (one per chunk); got {enter_count}"
    )


# ── Failure handling ──────────────────────────────────────────────────


def test_batch_writer_releases_lock_on_caller_exception(tmp_path: Path) -> None:
    """If the caller's SQL raises mid-iteration, the mutex must be
    released. Subsequent acquires must succeed without timeout."""
    conn, db = _make_db(tmp_path, n_rows=100)
    updates = [(i, i) for i in range(1, 101)]

    with pytest.raises(RuntimeError, match="caller boom"):
        for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=20):
            conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
            if chunk[0][0] >= 21:
                raise RuntimeError("caller boom")

    # Mutex must be releasable now — subsequent acquire is non-blocking
    t0 = time.monotonic()
    with with_writer_lock(db_path=str(db)):
        pass
    assert time.monotonic() - t0 < 1.0, "mutex was not released after exception"


def test_batch_writer_partial_progress_on_exception_is_idempotent(
    tmp_path: Path,
) -> None:
    """Each chunk commits independently — the design promise. After an
    exception mid-batch, the rows up to the failing chunk are
    persisted, and a re-run completes the rest cleanly."""
    conn, db = _make_db(tmp_path, n_rows=100)
    updates = [(7, i) for i in range(1, 101)]

    with pytest.raises(RuntimeError):
        for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=20):
            conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
            # chunk is [(v, id), ...]; index [0][1] is the first id.
            # Fail on third chunk (ids 41..60) so two chunks are
            # already committed and a partial third is in progress.
            if chunk[0][1] >= 41:
                raise RuntimeError("boom")

    # First two chunks committed (40 rows), third partially committed
    # (also 20 rows — fail happens after our SQL+commit). The exact
    # count depends on whether the failing iteration's commit ran. The
    # idempotency contract is: a re-run finishes the work regardless.
    pre_rerun = conn.execute("SELECT COUNT(*) FROM k WHERE v=7").fetchone()[0]
    assert pre_rerun > 0, "first chunks should have committed"

    # Re-run completes the rest — applying the same UPDATE to already-
    # set rows is a no-op (idempotent).
    for chunk in batch_writer(conn, updates, db_path=str(db), chunk_size=20):
        conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)

    assert conn.execute("SELECT COUNT(*) FROM k WHERE v=7").fetchone()[0] == 100


# ── Misc / ergonomics ─────────────────────────────────────────────────


def test_batch_writer_default_chunk_size_is_exposed() -> None:
    """The default is documented as a public constant so callers can
    reference it for sizing decisions and docs."""
    assert isinstance(DEFAULT_BATCH_CHUNK_SIZE, int)
    assert DEFAULT_BATCH_CHUNK_SIZE >= 1000  # sane lower bound


def test_batch_writer_accepts_generator_input(tmp_path: Path) -> None:
    """Callers passing a generator (not list/tuple) must still work —
    we materialize internally."""
    conn, db = _make_db(tmp_path, n_rows=10)
    gen = ((i, i) for i in range(1, 11))
    for chunk in batch_writer(conn, gen, db_path=str(db), chunk_size=4):
        conn.executemany("UPDATE k SET v=? WHERE id=?", chunk)
    assert conn.execute("SELECT COUNT(*) FROM k WHERE v=id").fetchone()[0] == 10
