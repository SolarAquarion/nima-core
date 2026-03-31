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
from pathlib import Path
from typing import Dict, List, Optional, Set

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)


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

    def _get_direct_neighbours(self, conn, node_ids: List[int]) -> Dict[int, float]:
        """
        Return all 1-hop neighbours of *node_ids* with their Hebbian weights.

        Args:
            conn:     Open SQLite connection.
            node_ids: Seed node IDs.

        Returns:
            Dict mapping neighbour_id → best Hebbian weight from any seed.
        """
        if not node_ids:
            return {}

        placeholders = ",".join("?" * len(node_ids))
        try:
            rows = conn.execute(
                f"""
                SELECT node_a, node_b, weight
                FROM   hebbian_edges
                WHERE  node_a IN ({placeholders})
                   OR  node_b IN ({placeholders})
                """,
                node_ids + node_ids,
            ).fetchall()
        except Exception:
            rows = conn.execute(
                f"""
                SELECT source_id AS node_a, target_id AS node_b, weight
                FROM   hebbian_edges
                WHERE  source_id IN ({placeholders})
                   OR  target_id IN ({placeholders})
                """,
                node_ids + node_ids,
            ).fetchall()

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
        max_hops: int = 2,
    ) -> List[int]:
        """
        Expand seed IDs via Hebbian graph traversal and return ranked IDs.

        Args:
            seed_ids: Initial memory IDs (e.g., from vector search).
            top_k:    Maximum number of IDs to return.
            max_hops: Graph traversal depth (default 2).

        Returns:
            List of memory IDs ordered by aggregate Hebbian score (best first).
            Seeds are excluded from the output — this returns *new* candidates.
        """
        if not self._available or not seed_ids:
            return []

        try:
            conn = get_unified_conn(self._db_path)
            try:
                return self._traverse(conn, seed_ids, top_k, max_hops)
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("[graph_retriever] Traversal failed: %s", exc)
            return []

    def _traverse(
        self,
        conn,
        seed_ids: List[int],
        top_k: int,
        max_hops: int,
    ) -> List[int]:
        """Internal graph BFS with Hebbian weight accumulation."""
        seed_set: Set[int] = set(seed_ids)
        # scores[node] = accumulated Hebbian weight from all paths to seeds
        scores: Dict[int, float] = {}

        current_frontier: List[int] = list(seed_ids)

        for hop in range(max_hops):
            if not current_frontier:
                break

            neighbours = self._get_direct_neighbours(conn, current_frontier)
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
        max_hops: int = 2,
    ) -> List[tuple]:
        """
        Like retrieve(), but returns (memory_id, score) pairs.

        Useful for diagnostics or when the caller needs raw scores for
        custom fusion beyond standard RRF.

        Returns:
            List of (memory_id: int, score: float) tuples, best first.
        """
        if not self._available or not seed_ids:
            return []

        try:
            conn = get_unified_conn(self._db_path)
            try:
                seed_set: Set[int] = set(seed_ids)
                scores: Dict[int, float] = {}
                current_frontier: List[int] = list(seed_ids)

                for hop in range(max_hops):
                    if not current_frontier:
                        break
                    neighbours = self._get_direct_neighbours(conn, current_frontier)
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
