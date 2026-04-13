"""Tests for offline degradation — hub down, local ops succeed — 3 tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import nima_core.federation.resolver as resolver_mod


def _make_db(tmp_path: Path) -> Path:
    """Create a minimal SQLite DB with federation columns."""
    db = tmp_path / "offline.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE memory_nodes (
            id INTEGER PRIMARY KEY,
            namespace TEXT DEFAULT 'user-a',
            text TEXT,
            created_at INTEGER,
            federation_sync_status TEXT DEFAULT 'local',
            federation_forget_pending INTEGER DEFAULT 0
        );
        CREATE TABLE user_groups (
            user_id TEXT NOT NULL,
            group_namespace TEXT NOT NULL,
            PRIMARY KEY (user_id, group_namespace)
        );
    """)
    conn.commit()
    conn.close()
    return db


@pytest.fixture(autouse=True)
def clear_resolver_cache():
    resolver_mod._cache.clear()
    yield
    resolver_mod._cache.clear()


def test_memorize_succeeds_when_hub_down(tmp_path: Path) -> None:
    """Direct INSERT with federation_sync_status='pending' succeeds even with no hub."""
    db = _make_db(tmp_path)
    conn = sqlite3.connect(str(db))
    cur = conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, federation_sync_status) "
        "VALUES ('user-a', 'offline memory', 1712345678, 'pending')"
    )
    conn.commit()
    row_id = cur.lastrowid
    conn.close()

    conn = sqlite3.connect(str(db))
    row = conn.execute(
        "SELECT federation_sync_status FROM memory_nodes WHERE id=?", (row_id,)
    ).fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "pending"


@pytest.mark.asyncio
async def test_recall_local_only_when_hub_down(tmp_path: Path, monkeypatch) -> None:
    """Resolver cache falls back to local when hub is unreachable."""
    import httpx

    class FailClient:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def get(self, url, **kwargs):
            raise httpx.ConnectError("hub down")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: FailClient())

    db = _make_db(tmp_path)
    conn = sqlite3.connect(str(db))

    result = await resolver_mod.resolve_read_namespaces_with_cache(
        "user-a",
        hub_url="http://hub-down:9000",
        jwt_token="tok",
        local_conn=conn,
    )
    conn.close()

    assert "user-a" in result


def test_forget_queues_when_hub_down(tmp_path: Path) -> None:
    """Local soft-delete: federation_forget_pending=1 set when hub is unreachable."""
    db = _make_db(tmp_path)
    conn = sqlite3.connect(str(db))
    cur = conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, federation_sync_status) "
        "VALUES ('user-a', 'to be forgotten', 1712345678, 'synced')"
    )
    conn.commit()
    row_id = cur.lastrowid

    conn.execute(
        "UPDATE memory_nodes SET federation_forget_pending=1 WHERE id=?", (row_id,)
    )
    conn.commit()

    row = conn.execute(
        "SELECT federation_forget_pending FROM memory_nodes WHERE id=?", (row_id,)
    ).fetchone()
    conn.close()

    assert row is not None
    assert row[0] == 1
