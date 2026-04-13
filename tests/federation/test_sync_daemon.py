"""Tests for nima_core.federation.sync_daemon — 4 tests."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import pytest

import nima_core.federation.sync_daemon as sdmod


def _make_db(tmp_path: Path) -> Path:
    """Create a minimal SQLite DB with memory_nodes for sync daemon tests."""
    db = tmp_path / "test.db"
    conn = sqlite3.connect(str(db))
    conn.execute("""
        CREATE TABLE memory_nodes (
            id INTEGER PRIMARY KEY,
            namespace TEXT DEFAULT 'user-a',
            text TEXT,
            created_at INTEGER,
            embedding BLOB,
            federation_sync_status TEXT DEFAULT 'local',
            hub_memory_id INTEGER
        )
    """)
    conn.commit()
    conn.close()
    return db


def _insert_row(db: Path, status: str = "pending") -> int:
    conn = sqlite3.connect(str(db))
    cur = conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, federation_sync_status) "
        "VALUES ('user-a', 'hello world', 1712345678, ?)",
        (status,),
    )
    conn.commit()
    row_id = cur.lastrowid
    conn.close()
    return row_id


def _get_status(db: Path, row_id: int) -> tuple:
    conn = sqlite3.connect(str(db))
    row = conn.execute(
        "SELECT federation_sync_status, hub_memory_id FROM memory_nodes WHERE id=?",
        (row_id,),
    ).fetchone()
    conn.close()
    return row


@pytest.mark.asyncio
async def test_pending_row_pushed_to_hub(tmp_path: Path, monkeypatch) -> None:
    db = _make_db(tmp_path)
    row_id = _insert_row(db, "pending")

    import nima_core.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "NIMA_DB_PATH", db)
    monkeypatch.setattr(sdmod, "_HUB_URL", "http://hub:9000")
    monkeypatch.setattr(sdmod, "_JWT_TOKEN", "valid-token")

    # Patch get_unified_conn so it uses our test db
    monkeypatch.setattr(
        "nima_core.storage.unified_db.get_unified_conn",
        lambda path=None: sqlite3.connect(str(db)),
    )

    class MockResp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"hub_memory_id": 99}

    class MockClient:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, **kw): return MockResp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: MockClient())

    stop = asyncio.Event()
    task = asyncio.create_task(sdmod._sync_daemon_loop(stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2.0)

    status, hub_id = _get_status(db, row_id)
    assert status == "synced"
    assert hub_id == 99


@pytest.mark.asyncio
async def test_failed_sync_marks_failed_then_retries(tmp_path: Path, monkeypatch) -> None:
    db = _make_db(tmp_path)
    row_id = _insert_row(db, "pending")

    import nima_core.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "NIMA_DB_PATH", db)
    monkeypatch.setattr(sdmod, "_HUB_URL", "http://hub:9000")
    monkeypatch.setattr(sdmod, "_JWT_TOKEN", "tok")

    monkeypatch.setattr(
        "nima_core.storage.unified_db.get_unified_conn",
        lambda path=None: sqlite3.connect(str(db)),
    )

    call_count = 0

    class MockRespFail:
        status_code = 500
        def raise_for_status(self):
            import httpx
            raise httpx.HTTPStatusError("err", request=None, response=self)

    class MockRespOk:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"hub_memory_id": 42}

    class MockClient:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, **kw):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return MockRespFail()
            return MockRespOk()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: MockClient())

    # First iteration: fails → status='failed'
    stop = asyncio.Event()
    task = asyncio.create_task(sdmod._sync_daemon_loop(stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2.0)

    status, _ = _get_status(db, row_id)
    assert status == "failed"

    # Second iteration: re-queue + succeed
    stop2 = asyncio.Event()
    task2 = asyncio.create_task(sdmod._sync_daemon_loop(stop2))
    await asyncio.sleep(0.05)
    stop2.set()
    await asyncio.wait_for(task2, timeout=2.0)

    status2, hub_id2 = _get_status(db, row_id)
    assert status2 == "synced"
    assert hub_id2 == 42


@pytest.mark.asyncio
async def test_jwt_refresh_on_401(tmp_path: Path, monkeypatch) -> None:
    db = _make_db(tmp_path)
    _insert_row(db, "pending")

    import nima_core.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "NIMA_DB_PATH", db)
    monkeypatch.setattr(sdmod, "_HUB_URL", "http://hub:9000")
    monkeypatch.setattr(sdmod, "_JWT_TOKEN", "expired-token")

    monkeypatch.setattr(
        "nima_core.storage.unified_db.get_unified_conn",
        lambda path=None: sqlite3.connect(str(db)),
    )

    post_calls: list = []

    class Mock401:
        status_code = 401
        def raise_for_status(self):
            import httpx
            raise httpx.HTTPStatusError("401", request=None, response=self)

    class MockOk:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"hub_memory_id": 77, "jwt": "new-token"}

    class MockClient:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, **kw):
            post_calls.append(url)
            if "refresh" in url:
                return MockOk()
            ingest_calls = [u for u in post_calls if "ingest" in u]
            if len(ingest_calls) == 1:
                return Mock401()
            return MockOk()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: MockClient())

    stop = asyncio.Event()
    task = asyncio.create_task(sdmod._sync_daemon_loop(stop))
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2.0)

    assert any("refresh" in u for u in post_calls)


@pytest.mark.asyncio
async def test_loop_stops_on_event(tmp_path: Path, monkeypatch) -> None:
    db = _make_db(tmp_path)
    import nima_core.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "NIMA_DB_PATH", db)
    monkeypatch.setattr(sdmod, "_HUB_URL", "")  # no hub → fast path

    stop = asyncio.Event()
    stop.set()  # set immediately before loop starts

    await asyncio.wait_for(sdmod._sync_daemon_loop(stop), timeout=2.0)
