"""PR2a integration tests: zero cross-namespace bleed in live retrieval.

Seeds a fresh SQLite database with memories from two tenants
('alice' and 'bob') and verifies that:

1. `alice`'s queries return only alice's memories
2. `bob`'s queries return only bob's memories
3. An admin query (`{NAMESPACE_ADMIN_ALL}`) returns both tenants' rows
4. Every retrieval signal (vector, keyword, graph, hebbian,
   response_patterns, emotional) honors the namespace filter at
   the SQL level, so cross-namespace results never appear in the
   intermediate ranked lists let alone the final fused output.

These tests require ollama + nomic-embed-text for the vector
signal to produce real results. If ollama isn't available, the
vector path is skipped and the remaining signals still exercise
the namespace enforcement.
"""

from __future__ import annotations

import os
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List

import pytest

from nima_core.cognition.rrf_retriever import RRFRetriever
from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL


@dataclass
class SeededDB:
    path: Path
    alice_ids: List[int]
    bob_ids: List[int]


OLLAMA_UP = False
try:
    from nima_core.embeddings import is_ollama_available
    OLLAMA_UP = is_ollama_available()
except Exception:
    pass


# ─── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def seeded_db(tmp_path: Path) -> SeededDB:
    """Create a fresh NIMA DB with 10 memories for alice and 10 for bob.

    Each tenant's memories cover the same topics (NIMA, auth,
    deployment, debugging, etc.) so that a query on any topic
    could in principle match either tenant. The PR2a filter must
    ensure the actual returned memories never cross tenants.
    """
    db_path = tmp_path / "bleed_test.db"

    # Skip embeddings if ollama unavailable — vector signal will
    # return empty but keyword/graph still exercise enforcement.
    from nima_core.storage.unified_db import get_unified_conn, insert_memory_vec
    from nima_core.embeddings import embed, EMBEDDING_DIM

    conn = get_unified_conn(str(db_path))
    try:
        now_ms = int(time.time() * 1000)
        topics = [
            ("NIMA project auth migration", "facts"),
            ("debugging the deployment pipeline", "events"),
            ("discovery about vector search performance", "discoveries"),
            ("preference for sqlite over postgres", "preferences"),
            ("advice on error handling", "advice"),
            ("NIMA retrieval hit rate experiment", "events"),
            ("decision to use nomic-embed-text", "facts"),
            ("pattern in how recall quality degrades", "discoveries"),
            ("recommendation for BM25 tuning", "advice"),
            ("preferred API layout for MCP tools", "preferences"),
        ]

        inserted_ids: dict[str, list[int]] = {"alice": [], "bob": []}

        for tenant in ("alice", "bob"):
            for i, (text, cortex) in enumerate(topics):
                ts = now_ms + i
                cur = conn.execute(
                    """INSERT INTO memory_nodes
                       (timestamp, layer, text, summary, who, affect_json,
                        session_key, conversation_id, turn_id, fe_score,
                        workspace_path, lobe, memory_type, cortex, namespace,
                        is_ghost)
                       VALUES (?, 'input', ?, ?, ?, '{}', '', '',
                               ?, 0.6, '', '', ?, ?, ?, 0)""",
                    (
                        ts, text, text[:100], tenant,
                        f"{tenant}_turn_{i}",
                        cortex, cortex, tenant,
                    ),
                )
                mem_id = int(cur.lastrowid)
                inserted_ids[tenant].append(mem_id)

                # Embed + populate memories_vec so the vector signal
                # returns real hits. Requires ollama; skipped
                # gracefully if unavailable.
                if OLLAMA_UP:
                    try:
                        vec = embed(text)
                        blob = struct.pack(f"{EMBEDDING_DIM}f", *vec)
                        conn.execute(
                            "UPDATE memory_nodes SET embedding = ? WHERE id = ?",
                            (blob, mem_id),
                        )
                        insert_memory_vec(conn, mem_id, blob)
                    except Exception:
                        pass

        conn.commit()
    finally:
        conn.close()

    return SeededDB(
        path=db_path,
        alice_ids=inserted_ids["alice"],
        bob_ids=inserted_ids["bob"],
    )


# ─── Tests ────────────────────────────────────────────────────────────────────


@pytest.mark.skipif(not OLLAMA_UP, reason="vector signal needs ollama for this test")
def test_alice_query_returns_only_alice_memories(seeded_db: SeededDB) -> None:
    """Every memory returned for alice's query must have
    namespace='alice' — none from bob."""
    retriever = RRFRetriever(graph_db=seeded_db.path, fts_db=seeded_db.path)

    results = retriever.retrieve(
        "NIMA auth migration",
        namespaces={"alice"},
        top_k=20,
        use_cortical_filter=False,
    )

    assert results, "expected some hits for alice's own topic"
    alice_ids = set(seeded_db.alice_ids)  # type: ignore[attr-defined]
    bob_ids = set(seeded_db.bob_ids)  # type: ignore[attr-defined]

    for mem_id, _score in results:
        assert mem_id in alice_ids, (
            f"memory {mem_id} should belong to alice; "
            f"bob_ids={bob_ids} alice_ids={alice_ids}"
        )
        assert mem_id not in bob_ids


@pytest.mark.skipif(not OLLAMA_UP, reason="vector signal needs ollama for this test")
def test_bob_query_returns_only_bob_memories(seeded_db: SeededDB) -> None:
    retriever = RRFRetriever(graph_db=seeded_db.path, fts_db=seeded_db.path)

    results = retriever.retrieve(
        "deployment pipeline debugging",
        namespaces={"bob"},
        top_k=20,
        use_cortical_filter=False,
    )

    assert results
    bob_ids = set(seeded_db.bob_ids)  # type: ignore[attr-defined]
    alice_ids = set(seeded_db.alice_ids)  # type: ignore[attr-defined]

    for mem_id, _score in results:
        assert mem_id in bob_ids, f"memory {mem_id} should belong to bob"
        assert mem_id not in alice_ids


def test_keyword_signal_alice_sees_only_alice(seeded_db: SeededDB) -> None:
    """KeywordRetriever.retrieve directly — a BM25 search from
    alice's namespace must return only alice's memories, even
    when identical text exists in both tenants' rows."""
    from nima_core.cognition.keyword_retriever import KeywordRetriever

    kw = KeywordRetriever(db_path=seeded_db.path)
    alice_ids = set(seeded_db.alice_ids)  # type: ignore[attr-defined]
    bob_ids = set(seeded_db.bob_ids)  # type: ignore[attr-defined]

    results = kw.retrieve("NIMA project", top_k=30, namespaces={"alice"})
    assert results, "expected hits for NIMA project query"
    for mem_id in results:
        assert mem_id in alice_ids
        assert mem_id not in bob_ids


def test_keyword_signal_bob_sees_only_bob(seeded_db: SeededDB) -> None:
    from nima_core.cognition.keyword_retriever import KeywordRetriever

    kw = KeywordRetriever(db_path=seeded_db.path)
    alice_ids = set(seeded_db.alice_ids)  # type: ignore[attr-defined]
    bob_ids = set(seeded_db.bob_ids)  # type: ignore[attr-defined]

    results = kw.retrieve("NIMA project", top_k=30, namespaces={"bob"})
    assert results
    for mem_id in results:
        assert mem_id in bob_ids
        assert mem_id not in alice_ids


def test_keyword_signal_admin_sees_both(seeded_db: SeededDB) -> None:
    """Admin sentinel must unlock the full corpus."""
    from nima_core.cognition.keyword_retriever import KeywordRetriever

    kw = KeywordRetriever(db_path=seeded_db.path)
    alice_ids = set(seeded_db.alice_ids)  # type: ignore[attr-defined]
    bob_ids = set(seeded_db.bob_ids)  # type: ignore[attr-defined]

    results = kw.retrieve(
        "NIMA project", top_k=50, namespaces={NAMESPACE_ADMIN_ALL}
    )
    returned = set(results)
    assert returned & alice_ids, "admin must see alice's rows"
    assert returned & bob_ids, "admin must see bob's rows"


def test_unknown_namespace_returns_zero(seeded_db: SeededDB) -> None:
    """A query from a namespace that has no memories at all must
    return zero results — never bleed into other tenants' data."""
    from nima_core.cognition.keyword_retriever import KeywordRetriever

    kw = KeywordRetriever(db_path=seeded_db.path)
    results = kw.retrieve(
        "NIMA project", top_k=30, namespaces={"carol-who-has-no-data"}
    )
    assert results == [], (
        f"unknown namespace must return 0 results, got {results}"
    )


def test_thalamic_route_applies_namespace_filter(seeded_db: SeededDB) -> None:
    """PR #258 review fix (coderabbit critical): the spatial
    prefilter (`_thalamic_route`) used to bypass the namespace
    contract, letting cross-namespace memories reach RRF fusion via
    the spatial signal. Pin the fix with a direct call.

    Seeds a lobe='general' memory for alice and bob, runs the
    prefilter for alice's namespace, and asserts bob's id is never
    returned — even though bob's row has the same spatial address.
    """
    import sqlite3

    conn = sqlite3.connect(str(seeded_db.path))
    try:
        alice_id = seeded_db.alice_ids[0]
        bob_id = seeded_db.bob_ids[0]
        conn.execute(
            "UPDATE memory_nodes SET lobe = 'general', region = 'nima', "
            "cortex = 'facts' WHERE id IN (?, ?)",
            (alice_id, bob_id),
        )
        conn.commit()
    finally:
        conn.close()

    retriever = RRFRetriever(graph_db=seeded_db.path, fts_db=seeded_db.path)

    # Stub the cortical filter so region detection is
    # deterministic. PR #258 round 3 review (coderabbit minor):
    # the previous version let `_thalamic_route` return None on a
    # detection miss and still pass the test, which would hide a
    # namespace-bleed regression. Force a concrete lobe so the
    # spatial SQL actually runs.
    import unittest.mock as mock
    with mock.patch.object(
        retriever._cortical_filter,
        "detect_all_regions",
        return_value={"lobe": "general", "region": None, "cortex": None},
    ):
        alice_prefiltered = retriever._thalamic_route(
            "tell me about nima general facts",
            namespaces={"alice"},
        )

    assert alice_prefiltered is not None, (
        "spatial prefilter returned None even with a stubbed region "
        "detector — the namespace SQL never exercised, test is a no-op"
    )
    assert bob_id not in alice_prefiltered, (
        f"spatial prefilter leaked bob_id={bob_id} into alice's "
        f"authorized set: {alice_prefiltered}"
    )


def test_thalamic_route_rejects_missing_namespaces(seeded_db: SeededDB) -> None:
    """Defense-in-depth: the spatial prefilter must raise when called
    without a namespace set, mirroring the contract the SQL-issuing
    retrievers already enforce."""
    retriever = RRFRetriever(graph_db=seeded_db.path, fts_db=seeded_db.path)
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever._thalamic_route("any query", namespaces=set())


def test_get_memory_ids_by_spatial_respects_namespace(seeded_db: SeededDB) -> None:
    """PR #258 round-2 critical fix: the API-layer
    `get_memory_ids_by_spatial` helper must intersect its SQL
    with the authorized namespace set, so a caller that supplied
    an explicit lobe/region/cortex filter can't see cross-tenant
    memories via the spatial_ids passed into RRFRetriever.
    """
    import sqlite3
    from nima_core.storage.unified_db import (
        get_memory_ids_by_spatial,
        get_unified_conn,
    )

    # Tag one alice row and one bob row with the same brain-spatial
    # address so a naive spatial filter would match both.
    raw = sqlite3.connect(str(seeded_db.path))
    try:
        alice_id = seeded_db.alice_ids[0]
        bob_id = seeded_db.bob_ids[0]
        raw.execute(
            "UPDATE memory_nodes SET lobe = 'shared-wing', region = 'shared-room', "
            "cortex = 'facts' WHERE id IN (?, ?)",
            (alice_id, bob_id),
        )
        raw.commit()
    finally:
        raw.close()

    conn = get_unified_conn(str(seeded_db.path))
    try:
        alice_ids_out = get_memory_ids_by_spatial(
            conn, lobe="shared-wing", region="shared-room", cortex="facts",
            namespaces={"alice"},
        )
        assert alice_ids_out is not None
        assert alice_id in alice_ids_out
        assert bob_id not in alice_ids_out, (
            f"spatial prefilter leaked bob_id={bob_id} into alice's set: {alice_ids_out}"
        )

        bob_ids_out = get_memory_ids_by_spatial(
            conn, lobe="shared-wing", region="shared-room", cortex="facts",
            namespaces={"bob"},
        )
        assert bob_id in bob_ids_out
        assert alice_id not in bob_ids_out

        admin_ids_out = get_memory_ids_by_spatial(
            conn, lobe="shared-wing", region="shared-room", cortex="facts",
            namespaces={NAMESPACE_ADMIN_ALL},
        )
        assert alice_id in admin_ids_out
        assert bob_id in admin_ids_out

        # Legacy hook path (None) falls back to unconstrained
        legacy_ids_out = get_memory_ids_by_spatial(
            conn, lobe="shared-wing", region="shared-room", cortex="facts",
            namespaces=None,
        )
        assert alice_id in legacy_ids_out
        assert bob_id in legacy_ids_out
    finally:
        conn.close()


def test_graph_retriever_validates_namespaces_eagerly(seeded_db: SeededDB) -> None:
    """PR #258 round-2 major fix: empty-set / whitespace-only
    namespace inputs must raise ValueError at the public API
    boundary, NOT get swallowed by the broad `except Exception`
    inside `_get_direct_neighbours`.
    """
    from nima_core.cognition.graph_retriever import GraphRetriever

    retriever = GraphRetriever(db_path=seeded_db.path)
    seed_ids = [seeded_db.alice_ids[0]]

    with pytest.raises(ValueError, match="non-empty strings"):
        retriever.retrieve(seed_ids=seed_ids, namespaces={""})

    with pytest.raises(ValueError, match="non-empty strings"):
        retriever.retrieve(seed_ids=seed_ids, namespaces={"   "})

    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve(seed_ids=seed_ids, namespaces=set())

    with pytest.raises(ValueError, match="non-empty strings"):
        retriever.retrieve_with_scores(seed_ids=seed_ids, namespaces={""})
