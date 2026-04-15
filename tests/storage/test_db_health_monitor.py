"""Tests for nima_core.storage.db_health_monitor."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from nima_core.storage.db_health import (
    DBHealthStatus,
    get_db_health,
    reset_health_for_tests,
)
from nima_core.storage.db_health_monitor import DBHealthMonitor


@pytest.fixture
def healthy_db(tmp_path: Path) -> Path:
    path = tmp_path / "healthy.db"
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE t (id INTEGER)")
        conn.execute("INSERT INTO t(id) VALUES (1)")
        conn.commit()
    finally:
        conn.close()
    return path


def test_monitor_marks_healthy_db_ok(healthy_db):
    reset_health_for_tests()
    m = DBHealthMonitor(db_path=healthy_db, interval_seconds=0.1)
    m.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if get_db_health(str(healthy_db)) is DBHealthStatus.OK:
                return
            time.sleep(0.05)
        pytest.fail(
            f"monitor did not mark DB healthy within 5s; "
            f"current={get_db_health(str(healthy_db))}"
        )
    finally:
        m.stop()


def test_monitor_stop_is_clean(healthy_db):
    m = DBHealthMonitor(db_path=healthy_db, interval_seconds=0.1)
    m.start()
    m.stop()
    assert not m.is_alive()


def test_monitor_flags_corrupt_file(tmp_path: Path):
    path = tmp_path / "bad.db"
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE memory_nodes(id INTEGER PRIMARY KEY, text TEXT)")
        conn.execute("INSERT INTO memory_nodes(id, text) VALUES (1, 'x')")
        conn.commit()
    finally:
        conn.close()

    # Corrupt page 2
    data = bytearray(path.read_bytes())
    for i in range(4096, min(8192, len(data))):
        data[i] = 0xFF
    path.write_bytes(bytes(data))

    reset_health_for_tests()
    m = DBHealthMonitor(db_path=path, interval_seconds=0.1)
    m.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if get_db_health(str(path)) is DBHealthStatus.CORRUPT:
                return
            time.sleep(0.05)
        pytest.fail(
            f"monitor did not mark DB corrupt within 5s; "
            f"current={get_db_health(str(path))}"
        )
    finally:
        m.stop()
