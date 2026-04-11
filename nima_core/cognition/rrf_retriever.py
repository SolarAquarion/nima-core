#!/usr/bin/env python3
"""
RRF Retriever
=============
Reciprocal Rank Fusion retrieval for NIMA 2.0.

Combines five ranked memory signals:
  1. Vector  — SQLite cosine similarity (memory_nodes embedding blob)
  2. Keyword — BM25 FTS5 full-text search
  3. Graph   — 2-hop Hebbian co-activation traversal
  4. Hebbian — Direct Hebbian boost from HebbianGraphUpdater
  5. Patterns — Learned response-pattern matches for current user affect

RRF formula:
    score(d) = Σ  1 / (k + rank_i(d))    where k = 60

The fused ranked list is returned as a list of memory IDs.

Usage:
    from nima_core.cognition.rrf_retriever import RRFRetriever

    retriever = RRFRetriever()
    results = retriever.retrieve("David's NIMA project updates", top_k=7)
    # → [(memory_id, rrf_score), ...]

    # IDs only:
    ids = retriever.retrieve_ids("what tools did I call last week?", top_k=10)

Author: NIMA 2.0 Phase 2
Date: 2026-03-27
"""

import concurrent.futures
import logging
import struct
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from nima_core.cognition.emotion_detection import detect_affect_from_text
from nima_core.config import NIMA_DB_PATH
from nima_core.embeddings import embed
from nima_core.cognition.graph_retriever import GraphRetriever
from nima_core.cognition.keyword_retriever import KeywordRetriever
from nima_core.storage.hebbian_updater import HebbianGraphUpdater
from nima_core.storage.unified_db import (
    _HAS_SQLITE_VEC,
    get_memories_by_response_pattern,
    get_unified_conn,
)

logger = logging.getLogger(__name__)

# RRF rank-smoothing constant (standard default from the original paper)
_RRF_K: int = 60


def reciprocal_rank_fusion(
    ranked_lists: List[List[int]],
    k: int = _RRF_K,
) -> List[Tuple[int, float]]:
    """
    Fuse multiple ranked memory ID lists into a single ranking.

    Args:
        ranked_lists: Each inner list is an ordered sequence of memory IDs,
                      best match first, from a single retrieval source.
        k:            Rank-smoothing constant (default 60).

    Returns:
        List of (memory_id, fused_score) tuples sorted descending by score.
        Higher score = better fused rank.
    """
    scores: Dict[int, float] = defaultdict(float)
    for ranked_list in ranked_lists:
        for rank, memory_id in enumerate(ranked_list):
            # rank is 0-based; the original RRF paper uses 1-based rank
            scores[memory_id] += 1.0 / (k + rank + 1)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)


class RRFRetriever:
    """
    Multi-signal Reciprocal Rank Fusion retriever.

    Runs all five retrieval methods concurrently and fuses with RRF.
    Gracefully degrades when individual sources are unavailable.

    Retrieval signals:
      - ``vector``   SQLite cosine similarity (memory_nodes embedding blob)
      - ``keyword``  SQLite FTS5 BM25
      - ``graph``    Hebbian 2-hop traversal (seeded from vector results)
      - ``hebbian``  HebbianGraphUpdater boost scores
      - ``response_patterns``  Learned affective response matches

    Config:
      - ``k``              RRF smoothing constant (default 60)
      - ``vector_top_k``   Candidates from vector search (default 40)
      - ``keyword_top_k``  Candidates from keyword search (default 40)
      - ``graph_top_k``    Candidates from graph expansion (default 40)
      - ``parallel``       Run sources concurrently (default True)
    """

    def __init__(
        self,
        graph_db: Optional[Path] = None,
        fts_db: Optional[Path] = None,
        k: int = _RRF_K,
        vector_top_k: int = 40,
        keyword_top_k: int = 40,
        graph_top_k: int = 40,
        response_pattern_top_k: int = 40,
        parallel: bool = True,
    ) -> None:
        """
        Args:
            graph_db:      Optional unified DB path override for graph traversal.
            fts_db:        Optional unified DB path override for keyword retrieval.
            k:             RRF rank-smoothing constant.
            vector_top_k:  Max candidates from vector search.
            keyword_top_k: Max candidates from keyword search.
            graph_top_k:   Max candidates from graph expansion.
            response_pattern_top_k: Max candidates from learned response patterns.
            parallel:      Run retrieval sources concurrently.
        """
        self._k = k
        self._vector_top_k = vector_top_k
        self._keyword_top_k = keyword_top_k
        self._graph_top_k = graph_top_k
        self._response_pattern_top_k = response_pattern_top_k
        self._parallel = parallel
        self._db_path = str(graph_db or fts_db or NIMA_DB_PATH)

        # Sub-retrievers
        self._keyword = KeywordRetriever(db_path=Path(self._db_path))
        self._graph = GraphRetriever(db_path=Path(self._db_path))
        self._hebbian = HebbianGraphUpdater(db_path=self._db_path)

    # ------------------------------------------------------------------
    # Vector retrieval (SQLite cosine similarity)
    # ------------------------------------------------------------------

    def _retrieve_vector(self, query: str, top_k: int) -> List[int]:
        """Return ranked memory IDs via vec0 virtual table (O(log n)) with numpy fallback."""
        try:
            query_vec = embed(query)
            query_arr = np.array(query_vec, dtype=np.float32)
        except Exception as exc:
            logger.debug("[rrf_retriever] Embedding failed: %s", exc)
            return []

        # Fast path: use sqlite-vec vec0 virtual table index
        # NOTE: vec0 returns distance (lower = more similar); numpy fallback uses
        # cosine similarity (higher = more similar). Both paths return IDs in
        # best-first order, which is all RRF needs (it only uses rank position).
        if _HAS_SQLITE_VEC:
            try:
                conn = get_unified_conn(self._db_path)
                try:
                    emb_blob = struct.pack(f"{len(query_arr)}f", *query_arr)
                    rows = conn.execute(
                        "SELECT memory_id, distance FROM memories_vec "
                        f"WHERE embedding MATCH ? ORDER BY distance LIMIT {top_k}",
                        (emb_blob,),
                    ).fetchall()
                    return [row[0] for row in rows]
                finally:
                    conn.close()
            except Exception as exc:
                logger.debug("[rrf_retriever] vec0 query failed, falling back to numpy: %s", exc)

        # Fallback: full table scan with numpy cosine similarity
        try:
            conn = get_unified_conn(self._db_path)
            try:
                rows = conn.execute(
                    "SELECT id, embedding FROM memory_nodes WHERE embedding IS NOT NULL"
                ).fetchall()
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[rrf_retriever] DB query failed: %s", exc)
            return []

        scored = []
        for row_id, blob in rows:
            if not blob:
                continue
            n = len(blob) // 4
            vec = np.array(struct.unpack(f"{n}f", blob), dtype=np.float32)
            if vec.shape[0] != query_arr.shape[0]:
                continue
            norm_q = np.linalg.norm(query_arr)
            norm_v = np.linalg.norm(vec)
            if norm_q == 0 or norm_v == 0:
                continue
            score = float(np.dot(query_arr, vec) / (norm_q * norm_v))
            scored.append((score, row_id))

        scored.sort(reverse=True)
        return [row_id for _, row_id in scored[:top_k]]

    def _retrieve_response_patterns(self, query: str, top_k: int) -> List[int]:
        affects = detect_affect_from_text(query)
        if not affects:
            return []

        dominant_affect, intensity = max(affects.items(), key=lambda item: item[1])
        if intensity <= 0:
            return []

        user_affect_sig = f"{dominant_affect}-{float(intensity):.1f}"

        try:
            conn = get_unified_conn(self._db_path)
            try:
                return get_memories_by_response_pattern(
                    conn,
                    user_affect_sig=user_affect_sig,
                    limit=top_k,
                )
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[rrf_retriever] response-pattern lookup failed: %s", exc)
            return []

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def retrieve(
        self,
        query: str,
        top_k: int = 7,
        methods: Optional[List[str]] = None,
        spatial_ids: Optional[set] = None,
    ) -> List[Tuple[int, float]]:
        """
        Run multi-signal RRF retrieval and return fused results.

        Args:
            query:       Natural-language query string.
            top_k:       Number of fused results to return.
            methods:     Subset of
                         ``["vector", "keyword", "graph", "hebbian", "response_patterns"]``
                         to use. Defaults to all available methods.
            spatial_ids: Optional pre-computed set of memory IDs from
                         brain-spatial filtering (lobe/region/cortex).
                         When provided, all signals are intersected with this
                         set before RRF fusion.

        Returns:
            List of (memory_id, rrf_score) tuples, best first.
        """
        if not query or not query.strip():
            return []

        enabled = (
            set(methods)
            if methods
            else {
                "vector",
                "keyword",
                "graph",
                "hebbian",
                "response_patterns",
            }
        )

        if self._parallel:
            ranked_lists = self._run_parallel(query, enabled)
        else:
            ranked_lists = self._run_sequential(query, enabled)

        # Brain-spatial: intersect each signal's results with the pre-filtered set
        if spatial_ids is not None:
            ranked_lists = [
                [mid for mid in rlist if mid in spatial_ids]
                for rlist in ranked_lists
            ]

        fused = reciprocal_rank_fusion(ranked_lists, k=self._k)
        return fused[:top_k]

    def retrieve_ids(
        self,
        query: str,
        top_k: int = 7,
        methods: Optional[List[str]] = None,
        spatial_ids: Optional[set] = None,
    ) -> List[int]:
        """
        Convenience wrapper — returns memory IDs only (no scores).

        Args:
            query:       Search query.
            top_k:       Number of results.
            methods:     Optional method subset.
            spatial_ids: Optional brain-spatial pre-filter set.

        Returns:
            List of memory IDs, best first.
        """
        return [mid for mid, _ in self.retrieve(query, top_k=top_k, methods=methods, spatial_ids=spatial_ids)]

    # ------------------------------------------------------------------
    # Internal orchestration
    # ------------------------------------------------------------------

    def _run_parallel(self, query: str, enabled: set) -> List[List[int]]:
        """Run all enabled retrieval methods concurrently."""
        ranked_lists: List[List[int]] = []

        futures: Dict[str, concurrent.futures.Future] = {}

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            if "vector" in enabled:
                futures["vector"] = pool.submit(
                    self._retrieve_vector, query, self._vector_top_k
                )
            if "keyword" in enabled and self._keyword.available:
                futures["keyword"] = pool.submit(
                    self._keyword.retrieve, query, self._keyword_top_k
                )
            if "response_patterns" in enabled:
                futures["response_patterns"] = pool.submit(
                    self._retrieve_response_patterns,
                    query,
                    self._response_pattern_top_k,
                )

            # Resolve vector results first so graph can use them as seeds.
            vector_ids: List[int] = []
            if "vector" in futures:
                try:
                    vector_ids = futures["vector"].result(timeout=10.0)
                    if vector_ids:
                        ranked_lists.append(vector_ids)
                except Exception as exc:
                    logger.debug("[rrf_retriever] vector future failed: %s", exc)

            if "graph" in enabled and self._graph.available and vector_ids:
                futures["graph"] = pool.submit(
                    self._graph.retrieve, vector_ids[:20], self._graph_top_k
                )

            if "hebbian" in enabled and vector_ids:
                futures["hebbian"] = pool.submit(self._get_hebbian_ranked, vector_ids)

            # Collect remaining futures
            for name in ("keyword", "response_patterns", "graph", "hebbian"):
                if name in futures:
                    try:
                        result = futures[name].result(timeout=10.0)
                        if result:
                            ranked_lists.append(result)
                    except Exception as exc:
                        logger.debug("[rrf_retriever] %s future failed: %s", name, exc)

        return ranked_lists

    def _run_sequential(self, query: str, enabled: set) -> List[List[int]]:
        """Run all enabled retrieval methods one at a time."""
        ranked_lists: List[List[int]] = []

        vector_ids: List[int] = []
        if "vector" in enabled:
            vector_ids = self._retrieve_vector(query, self._vector_top_k)
            if vector_ids:
                ranked_lists.append(vector_ids)

        if "keyword" in enabled and self._keyword.available:
            kw = self._keyword.retrieve(query, self._keyword_top_k)
            if kw:
                ranked_lists.append(kw)

        if "response_patterns" in enabled:
            rp = self._retrieve_response_patterns(query, self._response_pattern_top_k)
            if rp:
                ranked_lists.append(rp)

        if "graph" in enabled and self._graph.available and vector_ids:
            gr = self._graph.retrieve(vector_ids[:20], self._graph_top_k)
            if gr:
                ranked_lists.append(gr)

        if "hebbian" in enabled and vector_ids:
            hb = self._get_hebbian_ranked(vector_ids)
            if hb:
                ranked_lists.append(hb)

        return ranked_lists

    def _get_hebbian_ranked(self, vector_ids: List[int]) -> List[int]:
        """
        Use HebbianGraphUpdater to produce a Hebbian-ranked list.

        Takes the top half of vector_ids as "top results" and scores
        all vector_ids by Hebbian co-activation strength.

        Returns:
            List of memory IDs sorted by Hebbian boost score, descending.
        """
        if not vector_ids:
            return []
        try:
            top_half = vector_ids[: max(1, len(vector_ids) // 2)]
            boost = self._hebbian.get_hebbian_boost(vector_ids, top_half)
            return sorted(boost.keys(), key=lambda n: boost[n], reverse=True)
        except Exception as exc:
            logger.debug("[rrf_retriever] Hebbian boost failed: %s", exc)
            return []
