"""Tests for nima_core.storage.db_health.with_writer_lock."""

from __future__ import annotations

import threading
import time

from nima_core.storage.db_health import with_writer_lock, writer_lock_held_count


def test_lock_serializes_writers():
    counters = {"inside": 0, "max_concurrent": 0}
    guard = threading.Lock()

    def worker():
        with with_writer_lock():
            with guard:
                counters["inside"] += 1
                counters["max_concurrent"] = max(
                    counters["max_concurrent"], counters["inside"]
                )
            time.sleep(0.01)
            with guard:
                counters["inside"] -= 1

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert counters["max_concurrent"] == 1


def test_writer_lock_held_count_observable():
    assert writer_lock_held_count() == 0
    with with_writer_lock():
        assert writer_lock_held_count() == 1
    assert writer_lock_held_count() == 0


def test_writer_lock_releases_on_exception():
    try:
        with with_writer_lock():
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    # Lock must have been released — a second acquisition should succeed
    with with_writer_lock():
        assert writer_lock_held_count() == 1
