"""PR2a integration test: cross-namespace hebbian edges must not traverse.

Sets up a fresh DB with hebbian edges spanning two tenants, then
asserts that GraphRetriever's both-endpoint namespace filter
prevents a query in tenant A from reaching tenant B's memories
even when a co-activation edge exists between them.

Scenario:
    alice_seed (alice) —edge w=0.9→ bob_neighbour (bob)

A naive "either endpoint" filter would surface bob_neighbour when
alice queries, because alice_seed is in alice's set. The PR2a
contract requires BOTH endpoints to be in the caller's authorized
set — so this query must return zero neighbours from bob.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import List

import pytest

from nima_core.cognition.graph_retriever import GraphRetriever
from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL


@dataclass
class GraphFixture:
    path: Path
    alice_seed: int
    alice_neighbour: int
    bob_seed: int
    bob_neighbour: int


@pytest.fixture
def graph_db(tmp_path: Path) -> GraphFixture:
    """Build a NIMA DB with 4 memories and 4 hebbian edges:

      alice_seed     —edge 0.9→ alice_neighbour    (intra-alice, OK)
      alice_seed     —edge 0.8→ bob_neighbour      (cross-tenant, FORBIDDEN)
      bob_seed       —edge 0.85→ bob_neighbour     (intra-bob, OK)
      alice_neighbour—edge 0.7→ bob_seed           (cross-tenant, FORBIDDEN)

    A query starting from alice_seed in alice's namespace must
    return only alice_neighbour. The cross-tenant edges to
    bob_neighbour and bob_seed must be skipped because the
    BOTH-endpoint filter rejects them.
    """
    db_path = tmp_path / "graph_bleed.db"
    from nima_core.storage.unified_db import get_unified_conn

    conn = get_unified_conn(str(db_path))
    try:
        now_ms = int(time.time() * 1000)

        def _insert(text: str, namespace: str) -> int:
            cur = conn.execute(
                """INSERT INTO memory_nodes
                   (timestamp, layer, text, summary, who, affect_json,
                    session_key, conversation_id, turn_id, fe_score,
                    workspace_path, lobe, memory_type, cortex, namespace,
                    is_ghost)
                   VALUES (?, 'input', ?, ?, ?, '{}', '', '', ?, 0.6,
                           '', '', 'facts', 'facts', ?, 0)""",
                (
                    now_ms,
                    text,
                    text[:80],
                    namespace,
                    f"{namespace}_{text[:10]}_{now_ms}",
                    namespace,
                ),
            )
            return int(cur.lastrowid)

        alice_seed = _insert("alice's seed memory about NIMA", "alice")
        alice_neighbour = _insert("alice's secondary memory", "alice")
        bob_seed = _insert("bob's seed memory about NIMA", "bob")
        bob_neighbour = _insert("bob's secondary memory", "bob")

        # Insert hebbian edges. The schema is (node_a, node_b, weight,
        # co_activations, last_updated).
        edges = [
            (alice_seed, alice_neighbour, 0.9),
            (alice_seed, bob_neighbour, 0.8),       # cross-tenant
            (bob_seed, bob_neighbour, 0.85),
            (alice_neighbour, bob_seed, 0.7),       # cross-tenant
        ]
        for a, b, w in edges:
            conn.execute(
                "INSERT OR REPLACE INTO hebbian_edges "
                "(node_a, node_b, weight, co_activations, last_updated) "
                "VALUES (?, ?, ?, 1, ?)",
                (a, b, w, str(now_ms)),
            )

        conn.commit()
    finally:
        conn.close()

    return GraphFixture(
        path=db_path,
        alice_seed=alice_seed,
        alice_neighbour=alice_neighbour,
        bob_seed=bob_seed,
        bob_neighbour=bob_neighbour,
    )


def test_alice_traversal_skips_cross_tenant_edges(graph_db: GraphFixture) -> None:
    """Starting from alice_seed in alice's namespace must yield
    only alice_neighbour. The two cross-tenant edges must be
    rejected by the both-endpoint filter."""
    retriever = GraphRetriever(db_path=graph_db.path)
    results = retriever.retrieve(
        seed_ids=[graph_db.alice_seed],
        top_k=20,
        namespaces={"alice"},
    )
    assert graph_db.alice_neighbour in results
    assert graph_db.bob_neighbour not in results, (
        "bob_neighbour leaked across the cross-tenant edge"
    )
    assert graph_db.bob_seed not in results
    # The seed itself is excluded from output by design
    assert graph_db.alice_seed not in results


def test_bob_traversal_skips_cross_tenant_edges(graph_db: GraphFixture) -> None:
    """Mirror test from bob's side."""
    retriever = GraphRetriever(db_path=graph_db.path)
    results = retriever.retrieve(
        seed_ids=[graph_db.bob_seed],
        top_k=20,
        namespaces={"bob"},
    )
    assert graph_db.bob_neighbour in results
    assert graph_db.alice_seed not in results
    assert graph_db.alice_neighbour not in results


def test_admin_traversal_sees_all_neighbours(graph_db: GraphFixture) -> None:
    """The admin sentinel must allow traversal across all hebbian
    edges regardless of namespace."""
    retriever = GraphRetriever(db_path=graph_db.path)
    results = retriever.retrieve(
        seed_ids=[graph_db.alice_seed],
        top_k=20,
        namespaces={NAMESPACE_ADMIN_ALL},
    )
    # From alice_seed admin should see both alice_neighbour and
    # bob_neighbour (the two direct neighbours)
    assert graph_db.alice_neighbour in results
    assert graph_db.bob_neighbour in results


def test_alice_with_group_membership_includes_bob_via_group(
    graph_db: GraphFixture,
) -> None:
    """When alice is given access to bob's namespace via a
    multi-element set (simulating group membership), traversal
    crosses the previously-blocked edge because both endpoints
    now fall inside the authorized set."""
    retriever = GraphRetriever(db_path=graph_db.path)
    results = retriever.retrieve(
        seed_ids=[graph_db.alice_seed],
        top_k=20,
        namespaces={"alice", "bob"},  # group membership
    )
    # Now both neighbours are reachable
    assert graph_db.alice_neighbour in results
    assert graph_db.bob_neighbour in results
