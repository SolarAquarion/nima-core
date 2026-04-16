"""Integration tests for /federation/narrative.

Reuses _build_test_app / _make_hub_db fixtures from test_hub_endpoints
so the hub wiring (keys, JWT, DB path) is identical. LLM calls inside
the synthesizer are monkeypatched at module level so the tests don't
depend on a live ollama.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import List

import pytest

from nima_core.federation.jwt import sign_jwt
from tests.federation.test_hub_endpoints import _build_test_app, _make_hub_db  # noqa: F401


# ── Helpers ───────────────────────────────────────────────────────────

def _fixed_llm_narrative(*_args, **_kw) -> str:
    """Deterministic stand-in for the real LLM narrative call."""
    return "A fixed test narrative across the week."


@pytest.fixture(autouse=True)
def _patch_llm(monkeypatch):
    """Short-circuit the synthesizer's LLM call in every test."""
    import nima_core.cognition.temporal_narrative as tn
    monkeypatch.setattr(tn, "_llm_narrative", _fixed_llm_narrative)


def _seed(
    db_path: Path,
    text: str,
    namespace: str,
    origin_node: str,
    created_at: int,
) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(
            "INSERT INTO memory_nodes "
            "(namespace, text, embedding, created_at, origin_node, "
            "origin_local_id, federation_sync_status, is_ghost) "
            "VALUES (?, ?, NULL, ?, ?, NULL, 'synced', 0)",
            (namespace, text, created_at, origin_node),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _make_token(priv: bytes, sub: str = "alice", groups=None) -> str:
    return sign_jwt(
        {
            "iss": "nima-hub",
            "sub": sub,
            "user_id": sub,
            "groups": list(groups or []),
            "exp": int(time.time()) + 60,
            "jti": f"t-{sub}-{int(time.time() * 1000)}",
        },
        priv,
    )


# ── Tests ─────────────────────────────────────────────────────────────

def test_narrative_recency_happy_path(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    # 5 rows, 3 origin_node values, all within a 7-day window.
    _seed(db, "monday standup with sarah", "alice", "leaf-a", now - 6 * day)
    _seed(db, "tuesday pull request review", "alice", "leaf-a", now - 5 * day)
    _seed(db, "wednesday lunch with sarah", "alice", "leaf-b", now - 4 * day)
    _seed(db, "thursday code review", "alice", "leaf-c", now - 3 * day)
    _seed(db, "friday wrap-up with sarah", "alice", "leaf-b", now - 1 * day)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "hub"
    assert len(body["beats"]) >= 3
    assert set(body["beats_by_origin"].keys()) == {"leaf-a", "leaf-b", "leaf-c"}
    assert body["key_insight"] == "A fixed test narrative across the week."


def test_narrative_query_happy_path(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    ids: List[int] = []
    for i in range(10):
        ids.append(_seed(
            db, f"memory {i}", "alice", f"leaf-{i % 3}", now - (i % 6) * day
        ))

    subset = [(ids[0], 1.0), (ids[1], 0.9), (ids[2], 0.8), (ids[3], 0.7)]

    class _FakeRetriever:
        def retrieve(self, query, namespaces, top_k):
            return subset

    monkeypatch.setattr(hub_mod, "_retriever_factory", lambda: _FakeRetriever())

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7, "query": "sarah"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "hub"
    assert len(body["beats"]) >= 3
    returned_ids = {b["memory_id"] for b in body["beats"]}
    assert returned_ids <= {ids[0], ids[1], ids[2], ids[3]}


def test_narrative_query_retriever_failure_falls_back_to_recency(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(5):
        _seed(db, f"memory {i}", "alice", "leaf-a", now - i * day)

    def _boom():
        raise RuntimeError("synthetic retriever failure")

    monkeypatch.setattr(hub_mod, "_retriever_factory", _boom)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7, "query": "anything"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    # Query-path retriever failure falls back to recency slice and
    # still reports healthy status.
    assert body["federation_status"] == "hub"
    assert len(body["beats"]) >= 3


def test_narrative_empty_window(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    # All rows are older than 7 days.
    for i in range(5):
        _seed(db, f"old memory {i}", "alice", "leaf-a", now - (10 + i) * day)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "insufficient_data"
    assert body["arc_type"] == "insufficient_data"
    assert body["beats"] == []


def test_narrative_window_clamp_upper(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    for i in range(5):
        _seed(db, f"m{i}", "alice", "leaf-a", now - i * 86400)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 10000},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200  # clamped to 90 silently


def test_narrative_window_clamp_lower(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    _seed(db, "m0", "alice", "leaf-a", now - 10)  # within 1-day window

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 0},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200  # clamped to 1 silently


def test_narrative_namespace_isolation(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(4):
        _seed(db, f"alice memory {i}", "alice", "leaf-a", now - i * day)
    for i in range(4):
        _seed(db, f"bob memory {i}", "bob", "leaf-b", now - i * day)

    token = _make_token(priv, sub="alice")
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "leaf-b" not in body["beats_by_origin"]
    for beat in body["beats"]:
        assert "bob memory" not in beat["summary"]


def test_narrative_jwt_validation_malformed_groups(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)

    token = sign_jwt(
        {
            "iss": "nima-hub",
            "sub": "alice",
            "user_id": "alice",
            "groups": "sales",  # wrong shape — bare string
            "exp": int(time.time()) + 60,
            "jti": "bad-1",
        },
        priv,
    )
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_narrative_synthesizer_failure_is_hub_degraded(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.dream.temporal_narrative as tn_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(4):
        _seed(db, f"m{i}", "alice", "leaf-a", now - i * day)

    def _boom(self, memories, topic=None, force=False):
        raise RuntimeError("synthetic synth failure")

    monkeypatch.setattr(
        tn_mod.TemporalNarrativeSynthesizer, "synthesize", _boom
    )

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "hub-degraded"
    assert body["beats"] == []
    assert body["key_insight"] == "Narrative synthesis temporarily unavailable."


def test_narrative_beats_by_origin_counts(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(3):
        _seed(db, f"a {i}", "alice", "leaf-a", now - i * day)
    for i in range(2):
        _seed(db, f"b {i}", "alice", "leaf-b", now - i * day)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["beats_by_origin"] == {"leaf-a": 3, "leaf-b": 2}


def test_narrative_metrics_counter_bumps(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.metrics as metrics_mod
    db = cfg_mod.NIMA_DB_PATH

    metrics_mod._reset_for_tests()

    now = int(time.time())
    day = 86400
    for i in range(4):
        _seed(db, f"m{i}", "alice", "leaf-a", now - i * day)

    token = _make_token(priv)

    # Call 1: happy path → hub
    r1 = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 200
    assert r1.json()["federation_status"] == "hub"

    # Call 2: namespace "bob" has no rows → insufficient_data
    token_bob = _make_token(priv, sub="bob")
    r2 = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token_bob}"},
    )
    assert r2.status_code == 200
    assert r2.json()["federation_status"] == "insufficient_data"

    # Call 3: force synthesizer failure → hub-degraded.
    import nima_core.dream.temporal_narrative as tn_mod

    def _boom(self, memories, topic=None, force=False):
        raise RuntimeError("synthetic synth failure for metrics test")

    monkeypatch.setattr(
        tn_mod.TemporalNarrativeSynthesizer, "synthesize", _boom
    )
    r3 = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r3.status_code == 200
    assert r3.json()["federation_status"] == "hub-degraded"

    scrape = client.get(
        "/federation/metrics",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scrape.status_code == 200
    snap = scrape.json()
    assert snap["federation_narrative_requests_total"]["hub"] >= 1
    assert snap["federation_narrative_requests_total"]["insufficient_data"] >= 1
    assert snap["federation_narrative_requests_total"]["hub-degraded"] >= 1
    assert snap["federation_narrative_latency_ms"]["samples"] >= 3


def test_narrative_beats_carry_origin_node(tmp_path, monkeypatch):
    """Each beat in the response must carry its source row's origin_node.

    Regression guard for PR #273 feedback: earlier revision always
    returned origin_node=None on beats even though the data was
    available from the hydration query.
    """
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    id_a = _seed(db, "row-a", "alice", "leaf-a", now - 1 * day)
    id_b = _seed(db, "row-b", "alice", "leaf-b", now - 2 * day)
    id_c = _seed(db, "row-c", "alice", "leaf-c", now - 3 * day)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "hub"

    origin_by_mid = {b["memory_id"]: b["origin_node"] for b in body["beats"]}
    assert origin_by_mid.get(id_a) == "leaf-a"
    assert origin_by_mid.get(id_b) == "leaf-b"
    assert origin_by_mid.get(id_c) == "leaf-c"
