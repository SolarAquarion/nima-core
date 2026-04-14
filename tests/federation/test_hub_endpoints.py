"""Tests for nima_core.federation.hub_endpoints — 5 tests."""

from __future__ import annotations

import base64
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nima_core.federation.jwt import (
    generate_admission_token,
    load_or_create_ed25519_keypair,
    sign_jwt,
    verify_jwt,
    RevocationList,
)


def _make_hub_db(tmp_path: Path) -> Path:
    """Create a minimal hub SQLite DB with required tables."""
    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS memory_nodes (
            id INTEGER PRIMARY KEY,
            namespace TEXT DEFAULT 'local',
            text TEXT,
            embedding BLOB,
            created_at INTEGER,
            origin_node TEXT,
            origin_local_id INTEGER,
            federation_sync_status TEXT DEFAULT 'local',
            is_ghost INTEGER DEFAULT 0,
            UNIQUE (origin_node, origin_local_id)
        );
        CREATE TABLE IF NOT EXISTS admission_keys (
            node_id TEXT PRIMARY KEY,
            ed25519_public_key TEXT NOT NULL,
            status TEXT DEFAULT 'active',
            admitted_at INTEGER NOT NULL,
            revoked_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS user_groups (
            user_id TEXT NOT NULL,
            group_namespace TEXT NOT NULL,
            PRIMARY KEY (user_id, group_namespace)
        );
    """)
    conn.commit()
    conn.close()
    return db


def _build_test_app(tmp_path: Path, monkeypatch) -> tuple:
    """Build a test FastAPI app with the federation router mounted.

    Returns (client, priv_bytes, pub_bytes).
    """
    import nima_core.federation.hub_endpoints as hub_mod
    import nima_core.config as cfg_mod

    db = _make_hub_db(tmp_path)
    key_path = tmp_path / "hub.key"
    priv, pub = load_or_create_ed25519_keypair(key_path)

    monkeypatch.setattr(cfg_mod, "NIMA_DB_PATH", db)
    monkeypatch.setattr(hub_mod, "_HUB_PRIV_BYTES", priv)
    monkeypatch.setattr(hub_mod, "_HUB_PUB_BYTES", pub)
    monkeypatch.setattr(hub_mod, "_revocation_list", RevocationList())

    def _test_conn(path=None):
        conn = sqlite3.connect(str(db))
        conn.execute("PRAGMA foreign_keys = OFF")
        return conn

    monkeypatch.setattr(
        "nima_core.federation.hub_endpoints.get_unified_conn",
        _test_conn,
    )

    app = FastAPI()
    from nima_core.federation.hub_endpoints import router
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=True), priv, pub


def _make_jwt(node_id: str, priv: bytes, groups: list = None) -> str:
    return sign_jwt(
        {
            "iss": "nima-hub",
            "sub": node_id,
            "user_id": node_id,
            "groups": groups or [],
            "exp": int(time.time()) + 300,
            "jti": "test-jti",
        },
        priv,
    )


def test_admission_flow(tmp_path: Path, monkeypatch) -> None:
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    admission_token = generate_admission_token("leaf-node-1")
    leaf_pub_b64 = base64.b64encode(pub).decode()

    resp = client.post(
        "/federation/admit",
        json={
            "node_id": "leaf-node-1",
            "ed25519_public_key": leaf_pub_b64,
            "admission_token": admission_token,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["node_id"] == "leaf-node-1"
    assert "jwt" in data
    assert "hub_public_key" in data

    # Returned JWT must verify with hub public key
    claims = verify_jwt(data["jwt"], pub)
    assert claims["sub"] == "leaf-node-1"

    # Single-use: second attempt with same token must fail
    resp2 = client.post(
        "/federation/admit",
        json={
            "node_id": "leaf-node-1",
            "ed25519_public_key": leaf_pub_b64,
            "admission_token": admission_token,
        },
    )
    assert resp2.status_code == 403


def test_ingest_stores_with_origin_node(tmp_path: Path, monkeypatch) -> None:
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    token = _make_jwt("leaf-node-2", priv)

    resp = client.post(
        "/federation/ingest",
        json={
            "memory_id_local": 42,
            "user_id": "leaf-node-2",
            "namespace": "leaf-node-2",
            "text": "test memory text",
            "embedding_b64": "",
            "created_at": 1712345678,
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    hub_id = resp.json()["hub_memory_id"]
    assert isinstance(hub_id, int)

    # Verify origin_node was set from JWT (not body user_id)
    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    row = conn.execute(
        "SELECT origin_node, origin_local_id FROM memory_nodes WHERE id=?", (hub_id,)
    ).fetchone()
    conn.close()
    assert row[0] == "leaf-node-2"
    assert row[1] == 42


def test_ingest_rejects_unauthorized_namespace(tmp_path: Path, monkeypatch) -> None:
    """A leaf cannot write into a namespace outside its JWT claims."""
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    token = _make_jwt("leaf-node-2", priv, groups=["g1"])

    resp = client.post(
        "/federation/ingest",
        json={
            "memory_id_local": 99,
            "user_id": "leaf-node-2",
            "namespace": "other-tenant",  # not in JWT user_id or groups
            "text": "should be rejected",
            "embedding_b64": "",
            "created_at": 1712345678,
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403, resp.text


def test_retrieve_respects_jwt_groups_not_body(tmp_path: Path, monkeypatch) -> None:
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    # Pre-insert rows in different namespaces
    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    g1_cur = conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at) "
        "VALUES ('g1', 'g1-memory', 1712345678)"
    )
    g1_id = g1_cur.lastrowid
    g2_cur = conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at) "
        "VALUES ('g2', 'g2-memory', 1712345678)"
    )
    g2_id = g2_cur.lastrowid
    conn.commit()
    conn.close()

    # Fake retriever: returns whichever ids exist in the caller's
    # authorized namespace set. This bypasses the real RRFRetriever so
    # we can exercise the endpoint's namespace-authz + hydration path
    # without standing up FTS5 / embeddings / graph tables in the
    # stripped-down test schema.
    # Records what the endpoint forwarded so the test can regression-
    # check that req.query actually reaches the retriever — the whole
    # point of this PR. A fake that ignores `query` would let a
    # future regression re-introduce the "ignore req.query" bug
    # silently.
    forwarded: dict = {}

    class _FakeRetriever:
        def retrieve(self, query, namespaces, top_k, **_kw):
            forwarded["query"] = query
            forwarded["namespaces"] = set(namespaces)
            forwarded["top_k"] = top_k
            ranked = []
            if "g1" in namespaces:
                ranked.append((g1_id, 0.9))
            if "g2" in namespaces:
                ranked.append((g2_id, 0.5))
            return ranked[:top_k]

    import nima_core.federation.hub_endpoints as hub_mod
    monkeypatch.setattr(hub_mod, "_retriever_factory", lambda: _FakeRetriever())

    # JWT only grants access to g1
    token = _make_jwt("leaf-node-3", priv, groups=["g1"])

    resp = client.post(
        "/federation/retrieve",
        json={"query": "memory", "top_k": 10},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    results = resp.json()["results"]
    texts = [r["text"] for r in results]
    assert any("g1" in t for t in texts)
    # g2 must not appear — JWT groups do not include g2
    assert not any("g2" in t for t in texts)

    # Regression guard: req.query must actually be forwarded to the
    # retriever. The pre-PR6 implementation ignored the query entirely
    # and returned an arbitrary LIMIT ? slice. If that ever happens
    # again, this assertion fires.
    assert forwarded["query"] == "memory"
    # top_k is clamped to [1, 100] at the endpoint. The caller asked
    # for 10; with dedup window_multiplier=2 the retriever sees fetch_k=20.
    import nima_core.config as _cfg
    expected_fetch_k = min(10 * max(1, int(_cfg.NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER)), 100)
    assert forwarded["top_k"] == expected_fetch_k
    # Namespaces must include the JWT-derived user_id + groups and
    # nothing else. The user_id comes from claims.sub / claims.user_id
    # which _make_jwt sets to the node_id.
    assert forwarded["namespaces"] == {"leaf-node-3", "g1"}


def test_pull_returns_namespace_filtered_and_cursored(tmp_path: Path, monkeypatch) -> None:
    """/federation/pull returns only rows id > cursor in allowed namespaces.

    Also verifies that a row whose origin_node matches the caller's
    sub is excluded (prevents a leaf from pulling its own pushed rows
    back), and that next_cursor advances to the max id returned.
    """
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    # Row 1: in caller's group g1, origin = some other leaf -> should be pulled
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g1', 'pull-me-1', 1000, 'other-leaf', 1)"
    )
    # Row 2: in g2 (not in caller's groups) -> should NOT be pulled
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g2', 'denied-g2', 1000, 'other-leaf', 2)"
    )
    # Row 3: in g1 but origin_node matches caller's sub -> should NOT be pulled
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g1', 'own-push', 1000, 'leaf-puller', 3)"
    )
    # Row 4: in g1, origin = other leaf -> should be pulled
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g1', 'pull-me-2', 1000, 'other-leaf', 4)"
    )
    conn.commit()
    conn.close()

    token = _make_jwt("leaf-puller", priv, groups=["g1"])

    # First pull from cursor=0 — should get row 1 and row 4.
    resp = client.post(
        "/federation/pull",
        json={"cursor": 0, "limit": 10},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    texts = [m["text"] for m in body["memories"]]
    assert texts == ["pull-me-1", "pull-me-2"], texts
    # g2 and own-push must not leak in.
    assert "denied-g2" not in texts
    assert "own-push" not in texts
    # next_cursor should be the hub_memory_id of the last returned row.
    assert body["next_cursor"] == body["memories"][-1]["hub_memory_id"]

    # Second pull from next_cursor — no new rows, cursor unchanged.
    resp2 = client.post(
        "/federation/pull",
        json={"cursor": body["next_cursor"], "limit": 10},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["memories"] == []
    assert body2["next_cursor"] == body["next_cursor"]


def test_metrics_endpoint_reports_auth_failures_and_rows_by_origin(
    tmp_path: Path, monkeypatch
) -> None:
    """GET /federation/metrics returns auth-failure counters + hub rows by origin.

    Also verifies:
    - An expired token increments ``federation_auth_failures_total{expired}``
      via the verify path.
    - A row with ``origin_node IS NULL`` rolls up under the ``"<local>"``
      label as documented.
    - ``samples`` is serialized as an integer count, not a float.
    """
    from nima_core.federation import metrics as metrics_mod
    metrics_mod._reset_for_tests()

    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)

    # Insert rows from distinct leaves + one with NULL origin so the
    # gauge covers each branch (by-leaf labels and the "<local>" rollup).
    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g1', 'a', 1000, 'leaf-a', 1)"
    )
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g1', 'b', 1000, 'leaf-b', 1)"
    )
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g1', 'local-row', 1000, NULL, NULL)"
    )
    conn.commit()
    conn.close()

    # Trip an expired-token auth failure so the counter has a value.
    from nima_core.federation.jwt import sign_jwt
    expired = sign_jwt(
        {
            "iss": "nima-hub",
            "sub": "leaf-expired",
            "user_id": "leaf-expired",
            "groups": [],
            "exp": int(time.time()) - 60,
            "jti": "test-jti-expired",
        },
        priv,
    )
    bad_resp = client.get(
        "/federation/metrics",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert bad_resp.status_code == 401

    # Now scrape with a valid token.
    good = _make_jwt("leaf-scraper", priv, groups=["g1"])
    resp = client.get(
        "/federation/metrics",
        headers={"Authorization": f"Bearer {good}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # Rows-by-origin gauge is fresh from the DB and grouped by origin.
    rows = body["federation_hub_rows_by_origin"]
    assert rows.get("leaf-a") == 1
    assert rows.get("leaf-b") == 1
    # NULL origin rolled up under the "<local>" label.
    assert rows.get("<local>") == 1

    # Auth-failure counter picked up the expired-token attempt.
    assert body["federation_auth_failures_total"].get("expired", 0) >= 1

    # Retrieve-latency summary is always present even with no samples,
    # and `samples` is an int count (not a float).
    rl = body["federation_retrieve_latency_ms"]
    assert "samples" in rl and "p50_ms" in rl and "p95_ms" in rl
    assert isinstance(rl["samples"], int)


def test_pull_paginates_and_clamps_limit(tmp_path: Path, monkeypatch) -> None:
    """/federation/pull returns at most `limit` rows and advances cursor.

    Also verifies that limit=0 clamps up to 1 and limit>500 clamps down to 500.
    """
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    ids = []
    for i in range(5):
        cur = conn.execute(
            "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
            "origin_local_id) VALUES ('g1', ?, 1000, 'other-leaf', ?)",
            (f"row-{i}", i + 1),
        )
        ids.append(cur.lastrowid)
    conn.commit()
    conn.close()

    token = _make_jwt("leaf-page", priv, groups=["g1"])

    # Page 1: limit=2, should get the two lowest-id rows.
    resp = client.post(
        "/federation/pull",
        json={"cursor": 0, "limit": 2},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["memories"]) == 2
    assert [m["text"] for m in body["memories"]] == ["row-0", "row-1"]
    assert body["next_cursor"] == ids[1]

    # Page 2: resume from next_cursor.
    resp2 = client.post(
        "/federation/pull",
        json={"cursor": body["next_cursor"], "limit": 2},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert [m["text"] for m in body2["memories"]] == ["row-2", "row-3"]

    # limit=0 clamps up to 1 (one row returned).
    resp_low = client.post(
        "/federation/pull",
        json={"cursor": 0, "limit": 0},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp_low.status_code == 200
    assert len(resp_low.json()["memories"]) == 1

    # limit=10_000 clamps down to 500 (we only have 5 rows so the
    # cap isn't exercised, but the call must not fail).
    resp_hi = client.post(
        "/federation/pull",
        json={"cursor": 0, "limit": 10000},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp_hi.status_code == 200
    assert len(resp_hi.json()["memories"]) == 5


def test_pull_skips_ghost_rows_and_includes_null_origin(
    tmp_path: Path, monkeypatch
) -> None:
    """Pull excludes is_ghost=1 rows; rows with origin_node IS NULL are returned.

    The NULL-origin check guards the `(origin_node IS NULL OR origin_node != sub)`
    predicate so local-ingest rows (no federation origin) are still pullable.
    """
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, is_ghost, "
        "origin_node, origin_local_id) "
        "VALUES ('g1', 'ghost-row', 1000, 1, 'other-leaf', 1)"
    )
    conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node, "
        "origin_local_id) VALUES ('g1', 'null-origin-row', 1000, NULL, NULL)"
    )
    conn.commit()
    conn.close()

    token = _make_jwt("leaf-ghost", priv, groups=["g1"])
    resp = client.post(
        "/federation/pull",
        json={"cursor": 0, "limit": 10},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    texts = [m["text"] for m in resp.json()["memories"]]
    assert "ghost-row" not in texts
    assert "null-origin-row" in texts


def test_pull_rejects_malformed_groups_claim(tmp_path: Path, monkeypatch) -> None:
    """Same fail-closed claim-shape validation as /retrieve."""
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    from nima_core.federation.jwt import sign_jwt
    bad_token = sign_jwt(
        {
            "iss": "nima-hub",
            "sub": "leaf-pull-bad",
            "user_id": "leaf-pull-bad",
            "groups": "sales",  # bare string
            "exp": int(time.time()) + 300,
            "jti": "test-jti-pull-bad",
        },
        priv,
    )
    resp = client.post(
        "/federation/pull",
        json={"cursor": 0, "limit": 10},
        headers={"Authorization": f"Bearer {bad_token}"},
    )
    assert resp.status_code == 403, resp.text


def test_retrieve_rejects_malformed_groups_claim(tmp_path: Path, monkeypatch) -> None:
    """A JWT with a bare-string `groups` claim must fail closed.

    Without the shape check, `set("sales")` would iterate character-by-
    character and produce `{'s','a','l','e'}` — garbage namespaces that
    bypass the tenant boundary. The endpoint must return 403 up front.
    """
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    # Hand-sign a JWT with a bare-string `groups` claim instead of a list.
    from nima_core.federation.jwt import sign_jwt
    bad_token = sign_jwt(
        {
            "iss": "nima-hub",
            "sub": "leaf-node-bad",
            "user_id": "leaf-node-bad",
            "groups": "sales",  # <- bare string, should be a list
            "exp": int(time.time()) + 300,
            "jti": "test-jti-bad",
        },
        priv,
    )

    resp = client.post(
        "/federation/retrieve",
        json={"query": "memory", "top_k": 10},
        headers={"Authorization": f"Bearer {bad_token}"},
    )
    assert resp.status_code == 403, resp.text
    assert "groups" in resp.json().get("detail", "").lower()


def test_forget_only_deletes_own_origin_rows(tmp_path: Path, monkeypatch) -> None:
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    # Insert a row owned by node-b
    db = tmp_path / "hub.db"
    conn = sqlite3.connect(str(db))
    cur = conn.execute(
        "INSERT INTO memory_nodes (namespace, text, created_at, origin_node) "
        "VALUES ('user-a', 'node-b memory', 1712345678, 'node-b')"
    )
    conn.commit()
    hub_id = cur.lastrowid
    conn.close()

    # JWT for node-a tries to delete node-b's row → 404
    token = _make_jwt("node-a", priv)
    resp = client.post(
        "/federation/forget",
        json={"hub_memory_id": hub_id},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404

    # Row must still exist
    conn = sqlite3.connect(str(db))
    row = conn.execute(
        "SELECT id FROM memory_nodes WHERE id=?", (hub_id,)
    ).fetchone()
    conn.close()
    assert row is not None


def test_revoke_rejects_non_admin(tmp_path: Path, monkeypatch) -> None:
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)

    token = _make_jwt("regular-leaf-node", priv)
    resp = client.post(
        "/federation/revoke",
        json={"node_id": "some-other-node"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


# ── Federation dedup integration tests ────────────────────────────────

def _emb_blob(*values: float) -> bytes:
    """Build a float32 embedding blob from literal values."""
    import numpy as np
    return np.asarray(values, dtype=np.float32).tobytes()


def _seed_memory(
    db_path,
    text: str,
    namespace: str,
    origin_node: str,
    embedding: bytes,
) -> int:
    """Insert a single seed row and return its id.

    Uses a plain sqlite3 connection so we don't reach into
    get_unified_conn from test code.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(
            "INSERT INTO memory_nodes "
            "(namespace, text, embedding, created_at, origin_node, "
            "origin_local_id, federation_sync_status, is_ghost) "
            "VALUES (?, ?, ?, ?, ?, ?, 'synced', 0)",
            (namespace, text, embedding, int(time.time()),
             origin_node, None),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _fake_retriever_factory(ranked_ids):
    """Return a factory producing a retriever that ignores `query` and
    returns the given (id, score) list as-is. Keeps the test DB rows
    deterministic and independent of the real RRF signals.
    """
    class _Fake:
        def retrieve(self, query, namespaces, top_k):
            return list(ranked_ids)[:top_k]
    return lambda: _Fake()


def _pin_dedup_config(
    monkeypatch,
    enabled: bool = True,
    threshold: float = 0.92,
    multiplier: int = 2,
) -> None:
    """Pin NIMA_FEDERATION_DEDUP_* to known values for the duration of
    a test. ``hub_endpoints.retrieve()`` reads these through the config
    module on every request, so a process inheriting a non-default env
    (e.g., ``NIMA_FEDERATION_DEDUP_ENABLED=0`` on a CI runner) would
    otherwise change test semantics out from under us.
    """
    import nima_core.config as cfg_mod
    monkeypatch.setattr(cfg_mod, "NIMA_FEDERATION_DEDUP_ENABLED", enabled)
    monkeypatch.setattr(
        cfg_mod, "NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD", threshold
    )
    monkeypatch.setattr(
        cfg_mod, "NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER", multiplier
    )


def test_retrieve_dedup_collapses_identical_embeddings(tmp_path, monkeypatch):
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    _pin_dedup_config(monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod

    db = cfg_mod.NIMA_DB_PATH
    same = _emb_blob(1.0, 0.0, 0.0, 0.0)
    id_a = _seed_memory(db, "meeting with Sarah", "alice", "leaf-a", same)
    id_b = _seed_memory(db, "Sarah meeting notes", "alice", "leaf-b", same)

    monkeypatch.setattr(
        hub_mod, "_retriever_factory",
        _fake_retriever_factory([(id_a, 1.0), (id_b, 0.9)]),
    )

    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t1"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "sarah", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["results"]) == 1
    winner = body["results"][0]
    assert winner["id"] == id_a
    assert winner["duplicate_count"] == 2
    assert winner["duplicate_origins"] == ["leaf-b"]


def test_retrieve_dedup_window_expansion_preserves_top_k(tmp_path, monkeypatch):
    """Seed 5 unique embeddings each as a near-dup pair, top_k=5."""
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    _pin_dedup_config(monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod

    db = cfg_mod.NIMA_DB_PATH
    # Use 5 distinct orthogonal-ish embeddings so cosine between
    # different winners is well below 0.92, but identical within each
    # pair.
    vectors = [
        (1.0, 0.0, 0.0, 0.0),
        (0.0, 1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
        (1.0, 1.0, 0.0, 0.0),
    ]
    ranked = []
    score = 1.0
    for i, v in enumerate(vectors):
        e = _emb_blob(*v)
        a = _seed_memory(db, f"row-{i}-a", "alice", f"leaf-a-{i}", e)
        b = _seed_memory(db, f"row-{i}-b", "alice", f"leaf-b-{i}", e)
        ranked.append((a, score))
        score -= 0.01
        ranked.append((b, score))
        score -= 0.01

    monkeypatch.setattr(
        hub_mod, "_retriever_factory", _fake_retriever_factory(ranked),
    )
    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t2"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "rows", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    # Window multiplier = 2 means fetch_k = 10 (all 5 pairs). After
    # collapse we expect 5 winners (one per unique embedding), each
    # with duplicate_count=2. Trim to top_k=5 is then a no-op.
    assert len(body["results"]) == 5
    assert all(r["duplicate_count"] == 2 for r in body["results"])


def test_retrieve_dedup_disabled_preserves_defaults(tmp_path, monkeypatch):
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    _pin_dedup_config(monkeypatch, enabled=False)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod

    db = cfg_mod.NIMA_DB_PATH
    same = _emb_blob(1.0, 0.0, 0.0, 0.0)
    id_a = _seed_memory(db, "first", "alice", "leaf-a", same)
    id_b = _seed_memory(db, "second", "alice", "leaf-b", same)
    monkeypatch.setattr(
        hub_mod, "_retriever_factory",
        _fake_retriever_factory([(id_a, 1.0), (id_b, 0.9)]),
    )
    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t3"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "x", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["results"]) == 2
    assert all(r["duplicate_count"] == 1 for r in body["results"])
    assert all(r["duplicate_origins"] == [] for r in body["results"])


def test_retrieve_dedup_failure_falls_back_to_uncollapsed(tmp_path, monkeypatch):
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    _pin_dedup_config(monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod
    import nima_core.federation.dedup as dedup_mod

    db = cfg_mod.NIMA_DB_PATH
    same = _emb_blob(1.0, 0.0, 0.0, 0.0)
    id_a = _seed_memory(db, "first", "alice", "leaf-a", same)
    id_b = _seed_memory(db, "second", "alice", "leaf-b", same)

    def _boom(*a, **kw):
        raise RuntimeError("synthetic dedup failure")

    monkeypatch.setattr(dedup_mod, "collapse_near_duplicates", _boom)
    monkeypatch.setattr(
        hub_mod, "_retriever_factory",
        _fake_retriever_factory([(id_a, 1.0), (id_b, 0.9)]),
    )
    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t4"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "x", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    # Fail-open: both rows returned un-collapsed.
    assert len(body["results"]) == 2
