"""Crash-recovery integration test — SIGKILL mid-write must recover.

Proves the full hardening stack:

  1. Spawn a subprocess that opens nima.db via open_nima_db() and
     writes rows in a tight commit loop.
  2. SIGKILL the subprocess mid-flight — no cleanup, no SIGTERM
     handler, no WAL checkpoint on exit.
  3. Reopen the DB via open_nima_db() from the test process.
  4. Assert PRAGMA quick_check = "ok" and the row count is
     monotone (some committed rows survived, the database is
     openable, no partial row shows up).

This is the single highest-value confidence test: without it, we
only know the pragmas are applied; with it, we know they actually
keep the DB intact under the exact failure mode operators fear.

POSIX only (SIGKILL / fork semantics).
"""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_schema(db_path: Path) -> None:
    """Bootstrap the DB via the hardened entry point.

    open_nima_db() runs the full unified_db schema on first touch, so
    the writer subprocess and parent reader see the same column set
    (including `who`, `namespace`, federation/SOMNI extensions, etc.).
    Using the real schema surfaces any column-ordering/migration
    surprises the minimal synthetic one would mask.
    """
    from nima_core.storage import open_nima_db
    conn = open_nima_db(db_path)
    try:
        conn.commit()
    finally:
        conn.close()


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL is POSIX-only")
def test_kill_9_mid_write_recovers_cleanly(tmp_path: Path) -> None:
    db = tmp_path / "nima.db"
    _make_schema(db)

    # Sentinel file the writer touches after its first batch commit.
    # Syncing on this instead of a fixed sleep makes the test robust
    # against slow CI runners where schema init alone can consume a
    # full second.
    ready_sentinel = tmp_path / "writer_ready"

    writer_script = tmp_path / "writer.py"
    writer_script.write_text(textwrap.dedent(f"""
        import sys, time
        from pathlib import Path
        sys.path.insert(0, {str(REPO_ROOT)!r})

        from nima_core.storage import open_nima_db

        sentinel = Path({str(ready_sentinel)!r})
        conn = open_nima_db({str(db)!r})
        try:
            for i in range(100_000):
                conn.execute(
                    "INSERT INTO memory_nodes (layer, text, timestamp, summary) "
                    "VALUES ('ep', ?, ?, ?)",
                    (f"row-{{i}}", i, f"s-{{i}}"),
                )
                if i % 50 == 0:
                    conn.commit()
                    # Emit the sentinel AFTER the first commit so the
                    # parent test knows at least one batch is durable
                    # before it sends SIGKILL.
                    if not sentinel.exists():
                        sentinel.touch()
                    time.sleep(0.001)
        finally:
            try:
                conn.commit()
                conn.close()
            except Exception:
                pass
    """).lstrip())

    proc = subprocess.Popen(
        [sys.executable, str(writer_script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Wait for the writer to confirm at least one committed batch.
        # 30s ceiling is generous — schema init + first commit should
        # clear in <3s on anything reasonable; the ceiling just keeps
        # a wedged test from hanging the whole suite.
        deadline = time.monotonic() + 30.0
        while not ready_sentinel.exists():
            if time.monotonic() >= deadline:
                # Dump writer stderr to help diagnose CI hangs.
                proc.send_signal(signal.SIGKILL)
                proc.wait(timeout=5.0)
                _, err = proc.communicate()
                raise AssertionError(
                    f"writer never reached first commit within 30s. "
                    f"stderr={err.decode(errors='replace')[:500]!r}"
                )
            if proc.poll() is not None:
                _, err = proc.communicate()
                raise AssertionError(
                    f"writer exited before committing. "
                    f"stderr={err.decode(errors='replace')[:500]!r}"
                )
            time.sleep(0.05)

        # First batch is durable — pull the plug.
        proc.send_signal(signal.SIGKILL)
    finally:
        proc.wait(timeout=5.0)

    # Reopen via the hardened entry point. If the crash left the DB in
    # an inconsistent state, this either raises or quick_check returns
    # anything other than "ok".
    from nima_core.storage import open_nima_db
    conn = open_nima_db(db)
    try:
        quick_check = conn.execute("PRAGMA quick_check").fetchone()[0]
        assert quick_check == "ok", (
            f"quick_check failed after SIGKILL: {quick_check!r}"
        )

        count = conn.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
        assert count > 0, (
            "expected at least one committed row to survive the crash"
        )

        # Spot-check: if a row exists at all, its columns should be
        # well-formed (no partial row shenanigans).
        row = conn.execute(
            "SELECT id, layer, text, timestamp, summary "
            "FROM memory_nodes ORDER BY id LIMIT 1"
        ).fetchone()
        assert row is not None
        _id, layer, text, timestamp, summary = row
        assert layer == "ep"
        assert text.startswith("row-")
        assert isinstance(timestamp, int)
        assert summary.startswith("s-")
    finally:
        conn.close()


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL is POSIX-only")
def test_sigkill_leaves_writer_lock_reclaimable(tmp_path: Path) -> None:
    """If the writer held the cross-process writer_lock when SIGKILL
    hit, the kernel releases the fcntl lock on process death. A fresh
    acquire from the parent must succeed promptly — otherwise a single
    crashed backfill would wedge every subsequent writer."""
    lock_file = tmp_path / "writer.lock"

    writer_script = tmp_path / "holder.py"
    writer_script.write_text(textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(REPO_ROOT)!r})

        from nima_core.storage import writer_lock
        with writer_lock(lock_path={str(lock_file)!r}, timeout=5.0):
            # Hold forever until killed.
            while True:
                time.sleep(0.1)
    """).lstrip())

    proc = subprocess.Popen(
        [sys.executable, str(writer_script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Give the child time to acquire the lock.
        time.sleep(0.5)
        proc.send_signal(signal.SIGKILL)
    finally:
        proc.wait(timeout=5.0)

    # Kernel should have released the fcntl lock. A fresh acquire is
    # either instant or fails TimeoutError — not a hang.
    from nima_core.storage import writer_lock
    t0 = time.monotonic()
    with writer_lock(lock_path=lock_file, timeout=2.0):
        pass
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0, (
        f"writer_lock did not reclaim after SIGKILL (waited {elapsed:.2f}s)"
    )
