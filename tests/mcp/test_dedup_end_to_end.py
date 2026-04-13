"""PR2b: dedup hash + 2-hour rolling lookback + admin write guard.

These tests verify the /memorize side of PR2b:

1. Two writes of identical text in the same namespace within an
   hour collapse to one row (the second call returns the first
   row's id).
2. Different namespaces never collide — alice and bob can both
   say "remember the password" without dedup interfering.
3. The admin sentinel is rejected as a userId at the API edge.
4. The dedup hash helper is pure and deterministic: same
   (namespace, hour_bucket, text) → same 16-char hex digest,
   different inputs produce different digests, whitespace is
   normalized before hashing.

Note: a true 23:59:59 → 00:00:01 hour-boundary integration test
would require mocking the current time inside the /memorize
transaction so the write path computes an "earlier hour" hash
that collides with a fresh call a second later. That is
deferred to PR2c alongside the 50×50 recall harness. The
rolling-window LOGIC is exercised indirectly by the helper
determinism tests below — `_store_turn` computes both the
current-hour and the previous-hour hashes on every write, and
any failure in the helper would cascade into the dedup
integration tests.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# tests/mcp/conftest.py sets NIMA_DB_PATH to a fresh temp directory
# BEFORE any nima_core imports happen — read the resolved path back
# from the env var rather than generating our own (which would
# come too late and get ignored by the cached config module).
_TEST_DB_PATH = Path(os.environ["NIMA_DB_PATH"])

from nima_core.api.server import app, _compute_dedup_hash  # noqa: E402
from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL  # noqa: E402


PR2B_NS_A = "pr2b-dedup-test-alice"
PR2B_NS_B = "pr2b-dedup-test-bob"


@pytest.fixture(scope="module", autouse=True)
def _bootstrap_schema():
    """Initialize the temp DB's schema once per module.

    The /memorize handler uses raw sqlite3.connect (not
    get_unified_conn), so schema migrations don't run automatically
    when the API touches the file. Force-run them once here so
    every test starts with a fresh, fully-migrated DB.
    """
    from nima_core.storage.unified_db import get_unified_conn
    conn = get_unified_conn(str(_TEST_DB_PATH))
    conn.close()
    yield


def _cleanup() -> None:
    if not _TEST_DB_PATH.exists():
        return
    conn = sqlite3.connect(str(_TEST_DB_PATH))
    try:
        conn.execute(
            "DELETE FROM memory_nodes WHERE namespace IN (?, ?)",
            (PR2B_NS_A, PR2B_NS_B),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def isolated_namespaces():
    _cleanup()
    yield
    _cleanup()


def test_dedup_hash_is_deterministic_per_namespace_per_hour() -> None:
    """Same (namespace, hour, text) → same hash. Different ns or
    hour or text → different hash."""
    h1 = _compute_dedup_hash("alice", 12345, "hello world")
    h2 = _compute_dedup_hash("alice", 12345, "hello world")
    h3 = _compute_dedup_hash("bob", 12345, "hello world")
    h4 = _compute_dedup_hash("alice", 12346, "hello world")
    h5 = _compute_dedup_hash("alice", 12345, "hello WORLD")
    assert h1 == h2
    assert h1 != h3
    assert h1 != h4
    assert h1 != h5
    assert len(h1) == 16


def test_dedup_hash_strips_whitespace() -> None:
    """Leading/trailing whitespace is normalized away."""
    h1 = _compute_dedup_hash("alice", 12345, "hello world")
    h2 = _compute_dedup_hash("alice", 12345, "  hello world  ")
    h3 = _compute_dedup_hash("alice", 12345, "\nhello world\n")
    assert h1 == h2 == h3


def test_double_memorize_returns_same_id(isolated_namespaces: None) -> None:
    """Posting identical content twice in the same namespace within
    the same hour bucket must return the same memory_id. Only one
    row is inserted."""
    with TestClient(app) as client:
        r1 = client.post(
            "/memorize",
            json={
                "messages": [{
                    "role": "user",
                    "content": "PR2b dedup sentinel — same text twice",
                    "who": "test",
                }],
                "userId": PR2B_NS_A,
            },
        )
        r2 = client.post(
            "/memorize",
            json={
                "messages": [{
                    "role": "user",
                    "content": "PR2b dedup sentinel — same text twice",
                    "who": "test",
                }],
                "userId": PR2B_NS_A,
            },
        )
    assert r1.status_code == 200
    assert r2.status_code == 200
    id1 = r1.json().get("memory_id")
    id2 = r2.json().get("memory_id")
    assert id1 is not None
    assert id1 == id2, (
        f"second memorize should have hit dedup and returned {id1}, "
        f"got {id2}"
    )

    # Verify only one input row exists in the DB for that namespace.
    conn = sqlite3.connect(str(_TEST_DB_PATH))
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM memory_nodes "
            "WHERE namespace = ? AND layer = 'input'",
            (PR2B_NS_A,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1, f"expected exactly 1 input row, found {count}"


def test_different_namespaces_never_dedup(isolated_namespaces: None) -> None:
    """Identical content in two different namespaces must produce
    two distinct rows — the dedup hash is namespace-scoped."""
    with TestClient(app) as client:
        r1 = client.post(
            "/memorize",
            json={
                "messages": [{
                    "role": "user",
                    "content": "PR2b cross-namespace dedup test text",
                    "who": "test",
                }],
                "userId": PR2B_NS_A,
            },
        )
        r2 = client.post(
            "/memorize",
            json={
                "messages": [{
                    "role": "user",
                    "content": "PR2b cross-namespace dedup test text",
                    "who": "test",
                }],
                "userId": PR2B_NS_B,
            },
        )
    id1 = r1.json().get("memory_id")
    id2 = r2.json().get("memory_id")
    assert id1 is not None and id2 is not None
    assert id1 != id2, (
        "different namespaces must not dedup — alice and bob got "
        f"the same id {id1}"
    )


def test_admin_sentinel_rejected_at_memorize(isolated_namespaces: None) -> None:
    """A real user attempting to write under the NAMESPACE_ADMIN_ALL
    sentinel must get HTTP 400."""
    with TestClient(app) as client:
        r = client.post(
            "/memorize",
            json={
                "messages": [{
                    "role": "user",
                    "content": "trying to squat on admin",
                    "who": "evil",
                }],
                "userId": NAMESPACE_ADMIN_ALL,
            },
        )
    assert r.status_code == 400
    assert "reserved admin sentinel" in r.json().get("detail", "")


def test_dedup_does_not_affect_unrelated_writes(isolated_namespaces: None) -> None:
    """Different content in the same namespace produces distinct rows."""
    with TestClient(app) as client:
        r1 = client.post(
            "/memorize",
            json={
                "messages": [{"role": "user", "content": "first unique text", "who": "test"}],
                "userId": PR2B_NS_A,
            },
        )
        r2 = client.post(
            "/memorize",
            json={
                "messages": [{"role": "user", "content": "second unique text", "who": "test"}],
                "userId": PR2B_NS_A,
            },
        )
    id1 = r1.json().get("memory_id")
    id2 = r2.json().get("memory_id")
    assert id1 is not None and id2 is not None
    assert id1 != id2
