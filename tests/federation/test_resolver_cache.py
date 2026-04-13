"""Tests for nima_core.federation.resolver — 5 tests."""

from __future__ import annotations

import sqlite3
import time

import pytest

import nima_core.federation.resolver as resolver_mod
from nima_core.federation.resolver import resolve_read_namespaces_with_cache


def _make_conn_with_groups(rows: list) -> sqlite3.Connection:
    """Return an in-memory SQLite connection with user_groups pre-populated."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE user_groups ("
        "user_id TEXT NOT NULL, group_namespace TEXT NOT NULL, "
        "role TEXT DEFAULT 'member', joined_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "PRIMARY KEY (user_id, group_namespace))"
    )
    conn.executemany(
        "INSERT INTO user_groups (user_id, group_namespace) VALUES (?, ?)", rows
    )
    conn.commit()
    return conn


@pytest.fixture(autouse=True)
def clear_cache():
    """Clear resolver cache before each test."""
    resolver_mod._cache.clear()
    yield
    resolver_mod._cache.clear()


@pytest.mark.asyncio
async def test_local_only_single_user() -> None:
    conn = _make_conn_with_groups([])
    result = await resolve_read_namespaces_with_cache(
        "user-a", hub_url=None, jwt_token=None, local_conn=conn
    )
    assert result == {"user-a"}


@pytest.mark.asyncio
async def test_local_with_groups() -> None:
    conn = _make_conn_with_groups([("user-a", "team-alpha"), ("user-a", "shared-ns")])
    result = await resolve_read_namespaces_with_cache(
        "user-a", hub_url=None, jwt_token=None, local_conn=conn
    )
    assert result == {"user-a", "team-alpha", "shared-ns"}


@pytest.mark.asyncio
async def test_hub_cache_refresh_on_miss(monkeypatch) -> None:
    call_count = 0

    class MockResponse:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"groups": ["hub-group-1"]}

    class MockClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def get(self, url, **kwargs):
            nonlocal call_count
            call_count += 1
            return MockResponse()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: MockClient())

    result = await resolve_read_namespaces_with_cache(
        "user-b", hub_url="http://hub:9000", jwt_token="tok", local_conn=None
    )
    assert "hub-group-1" in result
    assert "user-b" in result
    assert call_count == 1

    # Second call within TTL — must use cache, not hit hub
    result2 = await resolve_read_namespaces_with_cache(
        "user-b", hub_url="http://hub:9000", jwt_token="tok", local_conn=None
    )
    assert result2 == result
    assert call_count == 1  # still 1 — cache hit


@pytest.mark.asyncio
async def test_hub_cache_ttl_expiry(monkeypatch) -> None:
    call_count = 0

    class MockResponse:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"groups": ["hub-group-ttl"]}

    class MockClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def get(self, url, **kwargs):
            nonlocal call_count
            call_count += 1
            return MockResponse()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: MockClient())

    await resolve_read_namespaces_with_cache(
        "user-c", hub_url="http://hub:9000", jwt_token="tok", local_conn=None
    )
    assert call_count == 1

    # Manually expire the cache entry
    resolver_mod._cache["user-c"] = (time.time() - 400, resolver_mod._cache["user-c"][1])

    await resolve_read_namespaces_with_cache(
        "user-c", hub_url="http://hub:9000", jwt_token="tok", local_conn=None
    )
    assert call_count == 2  # cache miss → hub called again


@pytest.mark.asyncio
async def test_hub_unreachable_falls_back_to_local(monkeypatch) -> None:
    import httpx

    class FailClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def get(self, url, **kwargs):
            raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: FailClient())

    conn = _make_conn_with_groups([("user-d", "local-group")])
    result = await resolve_read_namespaces_with_cache(
        "user-d", hub_url="http://hub-down:9000", jwt_token="tok", local_conn=conn
    )
    # Fail-closed: returns local set
    assert "user-d" in result
    assert "local-group" in result
