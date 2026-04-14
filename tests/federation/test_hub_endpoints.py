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
    # for 10, so we should see 10 here.
    assert forwarded["top_k"] == 10
    # Namespaces must include the JWT-derived user_id + groups and
    # nothing else. The user_id comes from claims.sub / claims.user_id
    # which _make_jwt sets to the node_id.
    assert forwarded["namespaces"] == {"leaf-node-3", "g1"}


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
