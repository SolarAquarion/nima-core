#!/usr/bin/env python3
"""
Graph Retriever
===============
2-hop Hebbian graph traversal for NIMA 2.0 RRF retrieval.

Starting from seed memory IDs (typically from vector search), expands
the candidate set by traversing the Hebbian co-activation graph up to
2 hops. Nodes are scored by their aggregate Hebbian weight to the seeds.

Usage:
    from nima_core.cognition.graph_retriever import GraphRetriever

    gr = GraphRetriever()
    ranked_ids = gr.retrieve(seed_ids=[42, 17, 88], top_k=20)

Author: NIMA 2.0 Phase 2
Date: 2026-03-27
"""

import logging
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Set

from nima_core.config import NIMA_DB_PATH
from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL
from nima_core.storage.db_health import guard_db_errors
from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)


def _build_graph_namespace_filter(
    namespaces: Set[str],
    a_alias: str = "na",
    b_alias: str = "nb",
):
    """Return (sql_fragment, params) constraining BOTH hebbian endpoints.

    The both-endpoint filter is stricter than "either endpoint":
    a memory in group X must not surface a hebbian edge connecting
    to a private memory in some other namespace, even if one
    endpoint is in the caller's set. Both must be authorized.
    """
    if not namespaces:
        raise ValueError(
            "namespaces is required for GraphRetriever; pass {user_id} "
            f"for single-user reads or {{{NAMESPACE_ADMIN_ALL!r}}} for admin"
        )
    cleaned = []
    for ns in namespaces:
        if not isinstance(ns, str) or not ns.strip():
            raise ValueError(
                f"namespaces must contain non-empty strings; got {ns!r}"
            )
        cleaned.append(ns.strip())
    if NAMESPACE_ADMIN_ALL in cleaned:
        return ("1=1", [])
    sorted_ns = sorted(cleaned)
    placeholders = ",".join("?" * len(sorted_ns))
    fragment = (
        f"{a_alias}.namespace IN ({placeholders}) "
        f"AND {b_alias}.namespace IN ({placeholders})"
    )
    return (fragment, sorted_ns + sorted_ns)


class GraphRetriever:
    """
    2-hop Hebbian memory graph traversal.

    Traverses the ``hebbian_edges`` table in the unified NIMA DB. For each seed
    memory ID, collects all 1-hop neighbours, then all 2-hop neighbours
    of those, scoring every discovered node by the sum of Hebbian weights
    along the path back to the nearest seed.

    The resulting ranked list feeds into RRF fusion alongside vector and
    keyword results.
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        """
        Args:
            db_path: Path to unified nima.db.
                     Defaults to NIMA_DB_PATH (~/.nima/memory/nima.db).
        """
        self._db_path = str(Path(db_path) if db_path else NIMA_DB_PATH)
        self._available = True
        try:
            conn = get_unified_conn(self._db_path)
            conn.close()
        except Exception:
            self._available = False
            logger.warning(
                "[graph_retriever] unified DB unavailable at %s — graph retrieval disabled",
                self._db_path,
            )

    @property
    def available(self) -> bool:
        """True if unified DB connection can be opened."""
        return self._available

    def _get_direct_neighbours(
        self,
        conn,
        node_ids: List[int],
        namespaces: Set[str],
    ) -> Dict[int, float]:
        """
        Return all 1-hop neighbours of *node_ids* with their Hebbian weights.

        PR2a: both endpoints of every traversed hebbian edge must
        belong to the caller's authorized namespace set. This is
        stricter than "either endpoint" — it prevents a group
        member's seed from reaching a private memory in some
        other tenant's namespace via a co-activation edge.

        Args:
            conn:       Open SQLite connection.
            node_ids:   Seed node IDs.
            namespaces: Authorized namespace set from
                        `resolve_read_namespaces(user_id)`.

        Returns:
            Dict mapping neighbour_id → best Hebbian weight from any
            seed, restricted to neighbours whose namespace AND whose
            paired seed both fall inside the authorized set.
        """
        if not node_ids:
            return {}
        if not namespaces:
            raise ValueError(
                "GraphRetriever._get_direct_neighbours: namespaces is required"
            )

        ns_sql, ns_params = _build_graph_namespace_filter(namespaces)
        placeholders = ",".join("?" * len(node_ids))
        try:
            sql = (
                "SELECT he.node_a, he.node_b, he.weight "
                "FROM   hebbian_edges he "
                "JOIN   memory_nodes na ON na.id = he.node_a "
                "JOIN   memory_nodes nb ON nb.id = he.node_b "
                f"WHERE  {ns_sql} "
                f"  AND  (he.node_a IN ({placeholders}) "
                f"        OR he.node_b IN ({placeholders}))"
            )
            rows = conn.execute(
                sql,
                ns_params + node_ids + node_ids,
            ).fetchall()
        except Exception as exc:
            logger.warning("[graph_retriever] Query failed: %s", exc)
            return {}

        seed_set: Set[int] = set(node_ids)
        neighbours: Dict[int, float] = {}

        for node_a, node_b, weight in rows:
            # The neighbour is the endpoint that is NOT the seed.
            if node_a in seed_set:
                neighbour = node_b
            else:
                neighbour = node_a

            if neighbour not in seed_set:
                # Keep the strongest weight if we hit the same neighbour twice.
                if neighbours.get(neighbour, -1.0) < weight:
                    neighbours[neighbour] = weight

        return neighbours

    def retrieve(
        self,
        seed_ids: List[int],
        top_k: int = 20,
        namespaces: Optional[Set[str]] = None,
        max_hops: int = 2,
    ) -> List[int]:
        """
        Expand seed IDs via Hebbian graph traversal and return ranked IDs.

        Args:
            seed_ids:   Initial memory IDs (e.g., from vector search).
            top_k:      Maximum number of IDs to return.
            namespaces: REQUIRED. Set of authorized namespaces. Both
                        endpoints of every traversed hebbian edge must
                        belong to this set.
            max_hops:   Graph traversal depth (default 2).

        Returns:
            List of memory IDs ordered by aggregate Hebbian score
            (best first). Seeds are excluded from the output — this
            returns *new* candidates from inside the authorized set.

        Raises:
            ValueError: when ``namespaces`` is None or empty.
        """
        if not self._available or not seed_ids:
            return []
        if namespaces is None:
            raise ValueError("GraphRetriever.retrieve: namespaces is required")
        # Eager validation (coderabbit PR #258 major): empty set,
        # set containing "" / whitespace-only / non-string elements
        # would otherwise reach `_get_direct_neighbours` and raise
        # ValueError there — but that exception is swallowed by the
        # broad `except Exception` below, which turns a fail-closed
        # violation into a silent `[]`. Surface it at the public
        # API boundary instead so bad call sites fail loudly.
        _build_graph_namespace_filter(namespaces)

        @guard_db_errors(path=str(self._db_path), default=[])
        def _run() -> List[int]:
            try:
                conn = get_unified_conn(self._db_path)
                try:
                    return self._traverse(conn, seed_ids, top_k, max_hops, namespaces)
                finally:
                    conn.close()
            except sqlite3.DatabaseError:
                # Corruption-class errors propagate to the guard wrapper
                # so the health flag is updated. Non-DatabaseError
                # exceptions fall through to the warning handler below.
                raise
            except Exception as exc:
                logger.warning("[graph_retriever] Traversal failed: %s", exc)
                return []

        return _run()

    def _traverse(
        self,
        conn,
        seed_ids: List[int],
        top_k: int,
        max_hops: int,
        namespaces: Set[str],
    ) -> List[int]:
        """Internal graph BFS with Hebbian weight accumulation."""
        seed_set: Set[int] = set(seed_ids)
        # scores[node] = accumulated Hebbian weight from all paths to seeds
        scores: Dict[int, float] = {}

        current_frontier: List[int] = list(seed_ids)

        for hop in range(max_hops):
            if not current_frontier:
                break

            neighbours = self._get_direct_neighbours(
                conn, current_frontier, namespaces
            )
            next_frontier: List[int] = []

            for node_id, weight in neighbours.items():
                if node_id in seed_set:
                    continue
                # Decay weight for each extra hop
                hop_weight = weight * (0.7**hop)
                scores[node_id] = scores.get(node_id, 0.0) + hop_weight
                if node_id not in scores or hop == 0:
                    next_frontier.append(node_id)

            current_frontier = next_frontier

        # Sort by accumulated score descending
        ranked = sorted(scores.keys(), key=lambda n: scores[n], reverse=True)
        return ranked[:top_k]

    def retrieve_with_scores(
        self,
        seed_ids: List[int],
        top_k: int = 20,
        namespaces: Optional[Set[str]] = None,
        max_hops: int = 2,
    ) -> List[tuple]:
        """
        Like retrieve(), but returns (memory_id, score) pairs.

        Useful for diagnostics or when the caller needs raw scores for
        custom fusion beyond standard RRF.

        Args:
            seed_ids:   Initial memory IDs.
            top_k:      Max number of IDs to return.
            namespaces: REQUIRED. Authorized namespace set. Both
                        endpoints of every traversed hebbian edge
                        must fall inside this set.
            max_hops:   Traversal depth.

        Returns:
            List of (memory_id: int, score: float) tuples, best first.

        Raises:
            ValueError: when ``namespaces`` is None or empty.
        """
        if not self._available or not seed_ids:
            return []
        if namespaces is None:
            raise ValueError(
                "GraphRetriever.retrieve_with_scores: namespaces is required"
            )
        # Eager validation (coderabbit PR #258 major) — see
        # GraphRetriever.retrieve above. Surface empty-set /
        # whitespace-only validation at the public API boundary
        # instead of letting the broad except Exception below
        # silently convert it to [].
        _build_graph_namespace_filter(namespaces)

        try:
            conn = get_unified_conn(self._db_path)
            try:
                seed_set: Set[int] = set(seed_ids)
                scores: Dict[int, float] = {}
                current_frontier: List[int] = list(seed_ids)

                for hop in range(max_hops):
                    if not current_frontier:
                        break
                    neighbours = self._get_direct_neighbours(
                        conn, current_frontier, namespaces
                    )
                    next_frontier: List[int] = []
                    for node_id, weight in neighbours.items():
                        if node_id in seed_set:
                            continue
                        hop_weight = weight * (0.7**hop)
                        scores[node_id] = scores.get(node_id, 0.0) + hop_weight
                        if node_id not in scores or hop == 0:
                            next_frontier.append(node_id)
                    current_frontier = next_frontier

                ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
                return ranked[:top_k]
            finally:
                conn.close()

        except Exception as exc:
            logger.warning("[graph_retriever] retrieve_with_scores failed: %s", exc)
            return []
