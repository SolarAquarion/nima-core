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
            federation_retry_count INTEGER DEFAULT 0,
            federation_next_retry_at INTEGER DEFAULT 0,
            federation_last_error TEXT,
            hub_memory_id INTEGER,
            who TEXT,
            layer TEXT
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

    # Backoff guarantees federation_next_retry_at is in the future after
    # a failure. The push phase only re-queues rows whose retry window
    # has elapsed, so we rewind federation_next_retry_at to let the
    # second iteration pick up the retry. This models the operator
    # perspective: after the backoff window passes, a retry succeeds.
    conn_mut = sqlite3.connect(str(db))
    try:
        conn_mut.execute(
            "UPDATE memory_nodes SET federation_next_retry_at=0 WHERE id=?",
            (row_id,),
        )
        conn_mut.commit()
    finally:
        conn_mut.close()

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


# ── PR6 pull-path helpers ────────────────────────────────────────────────

def _make_pull_db(tmp_path: Path) -> Path:
    """Build a leaf-side DB with the columns the pull path writes to."""
    db = tmp_path / "pull.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE memory_nodes (
            id INTEGER PRIMARY KEY,
            namespace TEXT DEFAULT 'user-a',
            text TEXT,
            created_at INTEGER,
            embedding BLOB,
            origin_node TEXT,
            origin_local_id INTEGER,
            federation_sync_status TEXT DEFAULT 'local',
            federation_retry_count INTEGER DEFAULT 0,
            federation_next_retry_at INTEGER DEFAULT 0,
            federation_last_error TEXT,
            hub_memory_id INTEGER,
            who TEXT,
            layer TEXT,
            UNIQUE (origin_node, origin_local_id)
        );
        CREATE TABLE federation_pull_cursor (
            hub_url TEXT PRIMARY KEY,
            last_hub_id INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER
        );
    """)
    conn.commit()
    conn.close()
    return db


def test_pull_cursor_read_write_roundtrip(tmp_path: Path) -> None:
    db = _make_pull_db(tmp_path)
    conn = sqlite3.connect(str(db))
    try:
        # No prior cursor -> returns 0
        assert sdmod._read_pull_cursor(conn, "http://hub") == 0
        # First write
        sdmod._write_pull_cursor(conn, "http://hub", 42)
        conn.commit()
        assert sdmod._read_pull_cursor(conn, "http://hub") == 42
        # Update in place (ON CONFLICT path)
        sdmod._write_pull_cursor(conn, "http://hub", 100)
        conn.commit()
        assert sdmod._read_pull_cursor(conn, "http://hub") == 100
        # Different hub has its own cursor
        assert sdmod._read_pull_cursor(conn, "http://other-hub") == 0
    finally:
        conn.close()


def test_apply_pulled_memories_inserts_and_dedups(tmp_path: Path) -> None:
    db = _make_pull_db(tmp_path)
    conn = sqlite3.connect(str(db))
    try:
        memories = [
            {
                "hub_memory_id": 1,
                "namespace": "g1",
                "text": "pulled-row-1",
                "origin_node": "other-leaf",
                "created_at": 1000,
            },
            {
                "hub_memory_id": 2,
                "namespace": "g1",
                "text": "pulled-row-2",
                "origin_node": "other-leaf",
                "created_at": 1001,
            },
        ]
        inserted, updated = sdmod._apply_pulled_memories(
            conn, "http://hub", memories, local_node_id="me-leaf"
        )
        conn.commit()
        assert (inserted, updated) == (2, 0)

        # Re-apply the same batch — UPSERT path: zero fresh inserts,
        # repairs are counted as updates because the row already
        # existed and the UPSERT branch fires.
        inserted2, updated2 = sdmod._apply_pulled_memories(
            conn, "http://hub", memories, local_node_id="me-leaf"
        )
        conn.commit()
        assert (inserted2, updated2) == (0, 2)

        rows = conn.execute(
            "SELECT text, origin_node, origin_local_id FROM memory_nodes "
            "ORDER BY origin_local_id"
        ).fetchall()
        assert rows == [
            ("pulled-row-1", "other-leaf", 1),
            ("pulled-row-2", "other-leaf", 2),
        ]
    finally:
        conn.close()


def test_token_needs_refresh_handles_edge_cases() -> None:
    """_token_needs_refresh is conservative: True only for decodable near-expiry."""
    import base64
    import json
    import time as _t

    # None / empty / malformed / exp-less tokens all return False —
    # proactive refresh is an optimization, the reactive 401 path
    # handles the real cases.
    assert sdmod._token_needs_refresh(None, 300) is False
    assert sdmod._token_needs_refresh("", 300) is False
    assert sdmod._token_needs_refresh("not-a-jwt", 300) is False

    def _b64(d):
        return base64.urlsafe_b64encode(
            json.dumps(d, separators=(",", ":")).encode()
        ).rstrip(b"=").decode()

    def _mint(exp_offset_secs: int) -> str:
        """Hand-build a JWT-shaped token with the given exp offset.

        _token_needs_refresh only decodes the payload, so we skip the
        real signing path and just base64-encode header + payload.
        """
        header = {"alg": "EdDSA", "typ": "JWT"}
        payload = {"exp": int(_t.time()) + exp_offset_secs}
        return f"{_b64(header)}.{_b64(payload)}."

    # Token expiring in 10 seconds, window of 300 -> refresh needed.
    assert sdmod._token_needs_refresh(_mint(10), 300) is True

    # Boundary: exp exactly at now + window_secs -> refresh needed
    # (inclusive boundary, locks in the `>=` semantics).
    assert sdmod._token_needs_refresh(_mint(300), 300) is True

    # Token expiring in 1 hour, window of 300 -> no refresh.
    assert sdmod._token_needs_refresh(_mint(3600), 300) is False

    # Already expired -> refresh needed.
    assert sdmod._token_needs_refresh(_mint(-60), 300) is True

    # Payload without exp claim -> leave alone (False).
    header = {"alg": "EdDSA", "typ": "JWT"}
    no_exp_tok = f"{_b64(header)}.{_b64({'sub': 'leaf'})}."
    assert sdmod._token_needs_refresh(no_exp_tok, 300) is False


@pytest.mark.asyncio
async def test_loads_jwt_from_disk_on_startup(
    tmp_path: Path, monkeypatch
) -> None:
    """A freshly provisioned leaf picks up <key_path>.jwt on daemon startup.

    Regression guard for the bootstrap gap: without this load step
    `_JWT_TOKEN` remained None forever, silently disabling push/pull.
    """
    key_path = tmp_path / "hub.key"
    jwt_path = key_path.with_suffix(".jwt")
    jwt_path.write_text("bootstrap-token\n", encoding="utf-8")

    monkeypatch.setenv("NIMA_FEDERATION_KEY_PATH", str(key_path))
    monkeypatch.setattr(sdmod, "_JWT_TOKEN", None)
    monkeypatch.setattr(sdmod, "_HUB_URL", "")  # skip real sync work

    stop = asyncio.Event()
    stop.set()  # exit the while-loop immediately after bootstrap runs
    await asyncio.wait_for(sdmod._sync_daemon_loop(stop), timeout=2.0)

    assert sdmod._JWT_TOKEN == "bootstrap-token"


@pytest.mark.asyncio
async def test_jwt_bootstrap_tolerates_missing_file(
    tmp_path: Path, monkeypatch
) -> None:
    """If <key_path>.jwt does not exist, bootstrap leaves _JWT_TOKEN at None
    and the daemon does not crash."""
    key_path = tmp_path / "never-written.key"
    # deliberately do NOT create <key_path>.jwt

    monkeypatch.setenv("NIMA_FEDERATION_KEY_PATH", str(key_path))
    monkeypatch.setattr(sdmod, "_JWT_TOKEN", None)
    monkeypatch.setattr(sdmod, "_HUB_URL", "")

    stop = asyncio.Event()
    stop.set()
    await asyncio.wait_for(sdmod._sync_daemon_loop(stop), timeout=2.0)

    assert sdmod._JWT_TOKEN is None


def test_apply_pulled_memories_skips_own_node_id(tmp_path: Path) -> None:
    """A leaf must not re-ingest rows it pushed itself."""
    db = _make_pull_db(tmp_path)
    conn = sqlite3.connect(str(db))
    try:
        memories = [
            {
                "hub_memory_id": 10,
                "namespace": "g1",
                "text": "own-push-should-skip",
                "origin_node": "me-leaf",
                "created_at": 1000,
            },
            {
                "hub_memory_id": 11,
                "namespace": "g1",
                "text": "other-leaf-keep",
                "origin_node": "other-leaf",
                "created_at": 1001,
            },
        ]
        inserted, updated = sdmod._apply_pulled_memories(
            conn, "http://hub", memories, local_node_id="me-leaf"
        )
        conn.commit()
        assert (inserted, updated) == (1, 0)
        rows = conn.execute(
            "SELECT text FROM memory_nodes"
        ).fetchall()
        assert rows == [("other-leaf-keep",)]
    finally:
        conn.close()
