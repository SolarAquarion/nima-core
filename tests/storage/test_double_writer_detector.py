"""Tests for nima_core.storage.db_health.detect_concurrent_writers."""

from __future__ import annotations

import sqlite3
import threading

from nima_core.storage.db_health import detect_concurrent_writers


def test_no_concurrent_writer(tmp_path):
    path = tmp_path / "x.db"
    sqlite3.connect(str(path)).close()
    assert detect_concurrent_writers(path) is False


def test_detects_writer_holding_immediate(tmp_path):
    path = tmp_path / "x.db"
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE t(id INTEGER)")
    c.commit()

    holder_started = threading.Event()
    holder_release = threading.Event()

    def hold():
        c2 = sqlite3.connect(str(path), timeout=10)
        try:
            c2.execute("BEGIN IMMEDIATE")
            holder_started.set()
            holder_release.wait()
            c2.execute("COMMIT")
        finally:
            c2.close()

    t = threading.Thread(target=hold)
    t.start()
    holder_started.wait()
    try:
        assert detect_concurrent_writers(path) is True
    finally:
        holder_release.set()
        t.join()
    c.close()


def test_missing_path_returns_false(tmp_path):
    """A path that doesn't exist yet — sqlite3.connect will create it
    and the detector will see no concurrent writer. Safe default."""
    path = tmp_path / "nope.db"
    assert detect_concurrent_writers(path) is False
