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
import re
import struct
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

from nima_core.cognition.cortical_filter import CorticalFilterEngine, HippocampalQueryBuilder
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
    retrieve_affectively_resonant_memories,
)

logger = logging.getLogger(__name__)

# RRF rank-smoothing constant (standard default from the original paper)
_RRF_K: int = 60

# Relationship-question patterns for cross-persona memory expansion
_RELATIONSHIP_RE = re.compile(
    r"\b(?:who|what|how)\s+(?:is|do\s+you|was|were)\s+(\w+)\s+to\s+you\b",
    re.IGNORECASE,
)
_TELL_ME_ABOUT_RE = re.compile(r"\btell\s+me\s+about\s+(\w+)\b", re.IGNORECASE)
# Known persona keywords — used to validate "tell me about X" is a person query
# (avoids routing non-person topics like "tell me about auth" as relationships)
_PERSONA_KEYWORDS = {
    "david", "dorta", "melissa", "nova", "lilu", "stella", "luna",
    "corbin", "diva", "vito", "ruby", "korben", "phil", "atlas", "jac",
    "user", "partner", "wife", "husband", "mom", "dad", "son", "daughter",
    "kid", "kids", "children", "family", "friend", "boss", "colleague",
}


def _is_persona_name(word: str) -> bool:
    """Check if word looks like a person name (not a generic topic)."""
    if not word:
        return False
    w = word.lower()
    # Reject common technical/project terms that might otherwise match
    technical_terms = {
        "auth", "authentication", "api", "database", "docker", "deployment",
        "testing", "benchmark", "config", "pipeline", "router", "llm", "model",
        "memory", "vector", "embedding", "query", "search", "retrieval",
        "nima", "openclaw", "hive", "codex", "claude", "ai", "ml",
    }
    if w in technical_terms:
        return False
    if w in _PERSONA_KEYWORDS:
        return True
    # Accept names that are capitalized (proper nouns) and alphabetic only
    if word[0].isupper() and word.isalpha() and len(word) >= 2:
        return True
    return False


def _extract_relationship_subject(query: str) -> Optional[str]:
    """
    Extract the subject name from relationship-question patterns.

    "Who is Melissa to you?" → "melissa"
    "Tell me about David" → "david"
    "Tell me about auth" → None (not a persona — treated as topical query)

    The "tell me about X" pattern is only accepted when X looks like a persona
    (is in the known persona list, starts with uppercase, or is a known name).
    Otherwise it's treated as a topical query and returns None.

    Returns the keyword (lowercased) or None if no pattern matched.
    """
    m = _RELATIONSHIP_RE.search(query)
    if m:
        return m.group(1).lower()
    m2 = _TELL_ME_ABOUT_RE.search(query)
    if m2:
        subject = m2.group(1)
        # Only treat as relationship if the subject looks like a person
        if _is_persona_name(subject):
            return subject.lower()
        # Otherwise fall through — topic is handled by normal retrieval
    return None


def _get_cross_persona_memories(
    conn,
    subject_name: str,
    exclude_wing: Optional[str] = None,
    limit: int = 30,
) -> set:
    """
    Find memories across ALL lobes that mention subject_name by name.
    
    For relationship questions like "Who is Melissa to you?", the speaker's
    lobe (wing) is used for spatial filtering, but memories from OTHER lobes
    that mention the subject are also relevant — they provide the subject's
    perspective on the relationship.
    
    Args:
        conn: Database connection
        subject_name: Lowercased subject keyword (e.g., "melissa")
        exclude_wing: Wing to exclude (the speaker's lobe — already covered)
        limit: Max memories to return per lobe expansion
    
    Returns:
        Set of memory IDs from other lobes that mention subject_name
    """
    try:
        if exclude_wing:
            rows = conn.execute(
                """
                SELECT id FROM memory_nodes
                WHERE text LIKE '%' || :name || '%'
                  AND is_ghost = 0
                  AND lobe IS NOT NULL
                  AND lobe != :exclude
                ORDER BY timestamp DESC
                LIMIT :limit
                """,
                {"name": subject_name, "exclude": exclude_wing, "limit": limit},
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id FROM memory_nodes
                WHERE text LIKE '%' || :name || '%'
                  AND is_ghost = 0
                  AND lobe IS NOT NULL
                ORDER BY timestamp DESC
                LIMIT :limit
                """,
                {"name": subject_name, "limit": limit},
            ).fetchall()
        
        return {row[0] for row in rows}
    except Exception as exc:
        logger.debug("[ThalamicRoute] Cross-persona memory lookup failed: %s", exc)
        return set()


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
        emotional_top_k: int = 40,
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
            emotional_top_k:        Max candidates from emotional resonance retrieval.
            parallel:      Run retrieval sources concurrently.
        """
        self._k = k
        self._vector_top_k = vector_top_k
        self._keyword_top_k = keyword_top_k
        self._graph_top_k = graph_top_k
        self._response_pattern_top_k = response_pattern_top_k
        self._emotional_top_k = emotional_top_k
        self._parallel = parallel
        self._db_path = str(graph_db or fts_db or NIMA_DB_PATH)

        # Sub-retrievers
        self._keyword = KeywordRetriever(db_path=Path(self._db_path))
        self._graph = GraphRetriever(db_path=Path(self._db_path))
        self._hebbian = HebbianGraphUpdater(db_path=self._db_path)

        # Thalamus routing — cortical pre-filter for spatial memory navigation
        self._cortical_filter = CorticalFilterEngine()
        self._hippocampal_builder = HippocampalQueryBuilder()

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

    def _retrieve_emotional(self, query: str, top_k: int) -> List[int]:
        """
        Retrieve memories based on emotional resonance with the query.
        
        Uses the 7D Panksepp affect vector from the query to find memories
        with similar emotional signatures, boosting affectively similar content.
        
        Args:
            query: Natural language query string
            top_k: Maximum number of results to return
            
        Returns:
            List of memory IDs ranked by emotional similarity
        """
        # Detect affect from query
        affects = detect_affect_from_text(query)
        if not affects:
            logger.debug("[rrf_retriever] No affect detected in query, skipping emotional retrieval")
            return []
        
        # Build 7D Panksepp affect vector
        affect_vector = [0.0] * 7
        affect_order = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
        
        for affect_name, intensity in affects.items():
            if affect_name in affect_order:
                idx = affect_order.index(affect_name)
                affect_vector[idx] = intensity
        
        # Normalize to ensure valid vector
        norm = sum(x * x for x in affect_vector) ** 0.5
        if norm == 0:
            return []
        affect_vector = [x / norm for x in affect_vector]
        
        # Determine valence filter from dominant affect
        # Positive valence: SEEKING, LUST, CARE, PLAY
        # Negative valence: RAGE, FEAR, PANIC
        dominant_affect = max(affects.items(), key=lambda x: x[1])[0]
        positive_affects = {"SEEKING", "LUST", "CARE", "PLAY"}
        negative_affects = {"RAGE", "FEAR", "PANIC"}
        
        if dominant_affect in positive_affects:
            valence_filter = "positive"
        elif dominant_affect in negative_affects:
            valence_filter = "negative"
        else:
            valence_filter = None
        
        # Retrieve affectively resonant memories
        try:
            conn = get_unified_conn(self._db_path)
            try:
                results = retrieve_affectively_resonant_memories(
                    conn,
                    target_affect=affect_vector,
                    top_k=top_k,
                    valence_filter=valence_filter,
                )
                return [r["id"] for r in results if r.get("affect_match_score", 0) > 0.3]
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[rrf_retriever] emotional retrieval failed: %s", exc)
            return []

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    # Relationship-question keyword boost
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Relationship-question keyword boost
    # ------------------------------------------------------------------

    def _keyword_retrieve_for_relationship(
        self,
        subject_name: str,
        speaker_lobe: str,
        subject_lobe: str,
        top_k: int = 20,
    ) -> List[int]:
        """
        Keyword search for relationship questions across ALL lobes.

        For "Who is X to you?" queries, we need memories from ANY lobe that
        mention X — not just the speaker's lobe. Memories tagged with
        person_X (the subject's own lobe) and person_user (generalized facts)
        are the most relevant, but we include all lobes and let RRF weight
        them appropriately alongside other retrieval signals.

        Lobe relevance order for relationship questions:
          1. person_user     — generalized facts about the subject
          2. speaker_lobe    — speaker's own memories about the subject
          3. person_X        — subject's own perspective (less relevant for relationship q's)
          4. other lobes     — everything else mentioning the subject

        Args:
            subject_name: Lowercased name to search for (e.g., "melissa")
            speaker_lobe: Speaker's lobe (e.g., "person_David Dorta") for relevance ordering
            top_k: Maximum results to return

        Returns:
            List of memory IDs mentioning subject_name, ordered by
            lobe relevance + timestamp DESC.
        """
        if not subject_name:
            return []
        try:
            # Order by lobe relevance: person_user first (facts about the person),
            # then speaker's lobe (direct relationship memories), then everything else.
            # This ensures the most relationship-relevant memories rank highest.
            conn = get_unified_conn(self._db_path)
            try:
                rows = conn.execute(
                    """
                    SELECT id, lobe, timestamp FROM memory_nodes
                    WHERE text LIKE '%' || :name || '%'
                      AND is_ghost = 0
                      AND lobe IS NOT NULL
                    ORDER BY
                      CASE lobe
                        WHEN 'person_user' THEN 1
                        WHEN :speaker THEN 2
                        WHEN :subject_lobe THEN 3
                        ELSE 4
                      END,
                      timestamp DESC
                    LIMIT :limit
                    """,
                    {
                        "name": subject_name,
                        "speaker": speaker_lobe,
                        "subject_lobe": subject_lobe,
                        "limit": top_k,
                    },
                ).fetchall()
                return [row[0] for row in rows]
            finally:
                conn.close()
        except Exception as exc:
            logger.debug(
                "[rrf_retriever] relationship keyword search failed: %s", exc
            )
            return []

    # ------------------------------------------------------------------

    def retrieve(
        self,
        query: str,
        top_k: int = 7,
        methods: Optional[List[str]] = None,
        spatial_ids: Optional[set] = None,
        use_cortical_filter: bool = True,
        strict_spatial: Optional[bool] = None,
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
                         When provided, filtered with spatial strategy below.
            use_cortical_filter: If True (default), automatically detect brain
                         regions from the query using the thalamic routing
                         mechanism and pre-filter retrieval candidates.
                         Provides ~34% recall boost per MemPalace evidence.
            strict_spatial: Controls how spatial filtering is applied:
                         - ``True`` (strict mode): Intersect all signals with
                           spatial_ids. Fast (~0ms overhead) but risks recall
                           drop if spatial filter is too narrow.
                         - ``False`` (boost mode, default): Add spatial_ids as
                           an extra RRF signal with high weight. Maintains
                           100% recall, adds ~20ms overhead.
                         - ``None`` (auto mode): Adaptive selection based on
                           spatial coverage. If spatial filter returns >50%
                           of total memories, use strict mode (fast, still
                           comprehensive). If <10%, use boost mode (avoid
                           over-filtering). Auto-selects based on data coverage.

        Returns:
            List of (memory_id, rrf_score) tuples, best first.
        """
        if not query or not query.strip():
            return []

        # Thalamic route: detect brain regions and build spatial filter
        prefiltered_spatial_ids = spatial_ids
        if use_cortical_filter and spatial_ids is None:
            prefiltered_spatial_ids = self._thalamic_route(query)

        enabled = (
            set(methods)
            if methods
            else {
                "vector",
                "keyword",
                "graph",
                "hebbian",
                "response_patterns",
                "emotional",
            }
        )

        # Relationship-question override:
        # For "Who is X to you?" queries, the relationship keyword search
        # is far more semantically correct than vector/keyword search.
        # Vector embedding for "Who is Melissa to you?" matches wrong memories.
        # We replace normal spatial + other retrieval with relationship search
        # as the primary signal, supplemented by other methods only if they
        # also mention the subject name.
        subject_name = _extract_relationship_subject(query)
        is_relationship_question = bool(subject_name)

        if is_relationship_question:
            # Get speaker lobe for relevance ordering
            regions = None
            if use_cortical_filter:
                regions = self._cortical_filter.detect_all_regions(query)
            speaker_lobe = regions.get("wing") if regions else None

            # Resolve the subject's lobe from the cortical filter's frontal map.
            # This ensures "melissa" → "person_Melissa" (correct canonical form)
            # instead of the naive "person_Melissa" via .title() which might not
            # match the actual configured lobe name (e.g., "person_Melissa" vs "person_Melissa G").
            resolved_lobe = self._cortical_filter.detect_frontal_lobe(subject_name)
            actual_subject_lobe = resolved_lobe if resolved_lobe else f"person_{subject_name.title()}"

            relationship_ids = self._keyword_retrieve_for_relationship(
                subject_name,
                speaker_lobe=speaker_lobe or "",
                subject_lobe=actual_subject_lobe,
                top_k=20,
            )
            ranked_lists = [relationship_ids] if relationship_ids else []

            # Supplement: other retrieval methods.
            # We include ALL other ranked lists — RRF fusion naturally boosts
            # memories that appear in both relationship_ids AND other signals.
            # This avoids overly restrictive filtering that would silence
            # relevant vector/graph/hebbian hits that keyword missed.
            if self._parallel:
                other_lists = self._run_parallel(query, enabled)
            else:
                other_lists = self._run_sequential(query, enabled)

            for other_list in other_lists:
                if other_list:
                    ranked_lists.append(other_list)

            logger.debug(
                "[retrieve] Relationship mode for '%s': primary=%d, supplemented=%d lists",
                subject_name, len(relationship_ids), len(ranked_lists) - 1,
            )
        else:
            # Normal retrieval: all signals + spatial filtering
            if self._parallel:
                ranked_lists = self._run_parallel(query, enabled)
            else:
                ranked_lists = self._run_sequential(query, enabled)

            if prefiltered_spatial_ids is not None:
                ranked_lists = self._apply_spatial_strategy(
                    ranked_lists, prefiltered_spatial_ids, strict_spatial
                )

        fused = reciprocal_rank_fusion(ranked_lists, k=self._k)
        
        # Downweight generic prompts (Issue 3 fix)
        fused = self._downweight_generic_prompts(fused)
        
        return fused[:top_k]

    def retrieve_ids(
        self,
        query: str,
        top_k: int = 7,
        methods: Optional[List[str]] = None,
        spatial_ids: Optional[set] = None,
        use_cortical_filter: bool = True,
        strict_spatial: Optional[bool] = None,
    ) -> List[int]:
        """
        Convenience wrapper — returns memory IDs only (no scores).

        Args:
            query:       Search query.
            top_k:       Number of results.
            methods:     Optional method subset.
            spatial_ids: Optional brain-spatial pre-filter set.
            use_cortical_filter: If True, auto-detect brain regions (default).
            strict_spatial: Spatial filtering strategy (see retrieve()).

        Returns:
            List of memory IDs, best first.
        """
        return [mid for mid, _ in self.retrieve(query, top_k=top_k, methods=methods, spatial_ids=spatial_ids, use_cortical_filter=use_cortical_filter, strict_spatial=strict_spatial)]

    # ------------------------------------------------------------------
    # Internal orchestration
    # ------------------------------------------------------------------

    def _run_parallel(self, query: str, enabled: set) -> List[List[int]]:
        """Run all enabled retrieval methods concurrently."""
        ranked_lists: List[List[int]] = []

        futures: Dict[str, concurrent.futures.Future] = {}

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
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
            if "emotional" in enabled:
                futures["emotional"] = pool.submit(
                    self._retrieve_emotional,
                    query,
                    self._emotional_top_k,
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
            for name in ("keyword", "response_patterns", "emotional", "graph", "hebbian"):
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

        if "emotional" in enabled:
            em = self._retrieve_emotional(query, self._emotional_top_k)
            if em:
                ranked_lists.append(em)

        return ranked_lists

    # ------------------------------------------------------------------
    # Thalamic Routing (Cortical Pre-Filter)
    # ------------------------------------------------------------------

    def _thalamic_route(self, query: str) -> Optional[set]:
        """
        Thalamic routing: detect brain regions from query and build
        spatial filter set for memory_ids.

        The thalamus acts as a switch/router — it detects brain regions
        (wing/room/hall) from the query using the CorticalFilterEngine,
        then uses the HippocampalQueryBuilder to generate SQL that
        filters memory_nodes by spatial metadata.

        Args:
            query: Natural language query string.

        Returns:
            Set of memory_ids matching the spatial filter, or None if
            no spatial regions detected (global search).
        """
        # Use cortical filter to detect brain regions
        regions = self._cortical_filter.detect_all_regions(query)
        wing = regions.get("wing")
        room = regions.get("room")
        hall = regions.get("hall")

        logger.debug(
            "[ThalamicRoute] Query='%s' → wing=%s, room=%s, hall=%s",
            query[:80],
            wing,
            room,
            hall,
        )

        # If no regions detected, return None (global search)
        if not any([wing, room, hall]):
            logger.debug("[ThalamicRoute] No brain regions detected — global search")
            return None

        # Build spatial SQL query using hippocampal builder
        sql, params = self._hippocampal_builder.build_spatial_query(
            wing=wing, room=room, hall=hall
        )

        if sql is None:
            return None

        # Execute query against database using parameterized query
        try:
            conn = get_unified_conn(self._db_path)
            try:
                # Parameterized SELECT — sql is safe (from internal builder)
                # but we use execute() params for defense-in-depth
                rows = conn.execute(
                    f"SELECT id FROM memory_nodes WHERE {sql}",
                    params,
                ).fetchall()
                # Use dict.fromkeys to preserve SQL result order while deduplicating.
                # The set-like update() below also preserves insertion order of first occurrence.
                spatial_ids = list(dict.fromkeys(row[0] for row in rows))
                
                # Cross-persona expansion for relationship questions:
                # "Who is X to you?" retrieves the SPEAKER's lobe for memories about X,
                # but should ALSO include memories from OTHER lobes that mention X by name.
                # This brings in e.g. Melissa's perspective on her relationship with David.
                subject_name = _extract_relationship_subject(query)
                if subject_name:
                    cross_persona_ids = _get_cross_persona_memories(conn, subject_name, exclude_wing=wing)
                    if cross_persona_ids:
                        # Merge while preserving spatial_ids order (spatial first, cross-persona appended)
                        existing = set(spatial_ids)
                        spatial_ids.extend(x for x in cross_persona_ids if x not in existing)
                        logger.info(
                            "[ThalamicRoute] Cross-persona expansion: +%d memories "
                            "mentioning '%s' from other lobes",
                            len(cross_persona_ids), subject_name,
                        )
                
                logger.info(
                    "[ThalamicRoute] Spatial filter matched %d memories (wing=%s, room=%s, hall=%s)",
                    len(spatial_ids),
                    wing,
                    room,
                    hall,
                )
                return spatial_ids if spatial_ids else None
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[ThalamicRoute] Spatial query failed: %s", exc)
            return None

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

    # ------------------------------------------------------------------
    # Spatial filtering strategy
    # ------------------------------------------------------------------

    def _apply_spatial_strategy(
        self,
        ranked_lists: List[List[int]],
        spatial_ids: Union[set, List[int]],
        strict_spatial: Optional[bool],
    ) -> List[List[int]]:
        """
        Apply spatial filtering strategy based on strict_spatial mode.

        Three modes:
          - strict (strict_spatial=True):   Intersect all signals with
                                              spatial_ids. Fast, risks recall drop.
          - boost  (strict_spatial=False):  Add spatial_ids as extra RRF signal.
                                             Maintains 100% recall, ~20ms overhead.
          - auto   (strict_spatial=None):   Adaptive selection based on
                                             spatial coverage ratio.

        Args:
            ranked_lists:  Current RRF signal lists from retrieval methods.
            spatial_ids:   Set of spatially-filtered memory IDs.
            strict_spatial: Filtering strategy (True/False/None for auto).

        Returns:
            Modified ranked_lists with spatial strategy applied.
        """
        spatial_list = list(spatial_ids)
        if not spatial_list:
            return ranked_lists

        # Auto mode: decide based on spatial coverage
        if strict_spatial is None:
            total_memories = self._count_total_memories()
            spatial_ratio = len(spatial_ids) / max(1, total_memories)

            if spatial_ratio > 0.50:
                # High coverage: strict mode is safe (fast, still comprehensive)
                strict_spatial = True
                logger.debug(
                    "[SpatialStrategy] Auto → strict (coverage=%.1f%%, %d/%d memories)",
                    spatial_ratio * 100,
                    len(spatial_ids),
                    total_memories,
                )
            elif spatial_ratio < 0.10:
                # Low coverage: boost mode to avoid over-filtering
                strict_spatial = False
                logger.debug(
                    "[SpatialStrategy] Auto → boost (coverage=%.1f%%, %d/%d memories)",
                    spatial_ratio * 100,
                    len(spatial_ids),
                    total_memories,
                )
            else:
                # Middle ground: use boost for safety
                strict_spatial = False
                logger.debug(
                    "[SpatialStrategy] Auto → boost (coverage=%.1f%%, %d/%d memories)",
                    spatial_ratio * 100,
                    len(spatial_ids),
                    total_memories,
                )

        if strict_spatial:
            # Strict mode: intersect all ranked lists with spatial_ids
            filtered_lists = []
            for ranked_list in ranked_lists:
                filtered = [mid for mid in ranked_list if mid in spatial_ids]
                if filtered:
                    filtered_lists.append(filtered)
            # Also add the spatial list itself as a signal for completeness
            if spatial_list:
                filtered_lists.append(spatial_list)
            logger.debug(
                "[SpatialStrategy] Strict mode: %d signals after intersection",
                len(filtered_lists),
            )
            return filtered_lists
        else:
            # Boost mode: add spatial_ids as extra RRF signal
            ranked_lists.append(spatial_list)
            logger.debug(
                "[SpatialStrategy] Boost mode: added %d spatial matches as extra signal",
                len(spatial_list),
            )
            return ranked_lists

    def _count_total_memories(self) -> int:
        """
        Count total memories in the database for coverage ratio calculation.

        Returns:
            Total number of memory_nodes rows.
        """
        try:
            conn = get_unified_conn(self._db_path)
            try:
                row = conn.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()
                return row[0] if row else 0
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[SpatialStrategy] Count failed: %s", exc)
            return 0

    # ------------------------------------------------------------------
    # Generic prompt downweighting (Issue 3 fix)
    # ------------------------------------------------------------------

    # Patterns that indicate system/generic prompts
    _GENERIC_PROMPT_PATTERNS = [
        r"^Hey[!,]?\s",  # "Hey! " or "Hey, "
        r"^Hey!",  # "Hey!" at start
        r"^What's on your mind",
        r"^How can I help",
        r"^Is there anything",  # "Is there anything I can help with?"
        r"^What can I do",  # "What can I do for you?"
        r"^How are you",
        r"^Hello[!,]?\s*$",  # "Hello!" or "Hello,"
        r"^Hi there",  # "Hi there!"
        r"^Hi[!,]?\s",  # "Hi! " or "Hi, "
    ]
    _GENERIC_RE = re.compile("|".join(_GENERIC_PROMPT_PATTERNS), re.IGNORECASE)

    def _is_generic_prompt(self, text: str) -> bool:
        """Check if text matches generic system prompt patterns."""
        if not text or len(text) > 120:  # Generic prompts are typically short
            return False
        return bool(self._GENERIC_RE.search(text))

    def _downweight_generic_prompts(
        self, 
        fused: List[Tuple[int, float]]
    ) -> List[Tuple[int, float]]:
        """
        Downweight memories that appear to be generic system prompts.
        
        These are messages like "Hey! What's on your mind?" that crowd out
        substantive memories. They're detected via pattern matching and
        their RRF scores are significantly reduced.

        Args:
            fused: List of (memory_id, rrf_score) tuples from RRF fusion
            
        Returns:
            Modified list with generic prompts downweighted
        """
        if not fused:
            return fused

        # Get memory texts for all candidates
        memory_ids = [mid for mid, _ in fused]
        if not memory_ids:
            return fused

        placeholders = ",".join("?" * len(memory_ids))
        try:
            conn = get_unified_conn(self._db_path)
            try:
                sql = f"SELECT id, text FROM memory_nodes WHERE id IN ({placeholders})"  # noqa: S608
                rows = conn.execute(sql, memory_ids).fetchall()
                text_map = {row[0]: row[1] for row in rows if row[1]}
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[rrf_retriever] Failed to fetch texts for downweighting: %s", exc)
            return fused

        # Downweight generic prompts
        GENERIC_PENALTY_FACTOR = 0.1  # Reduce score to 10% of original
        result = []
        for mid, score in fused:
            text = text_map.get(mid, "")
            if self._is_generic_prompt(text or ""):
                downweighted_score = score * GENERIC_PENALTY_FACTOR
                logger.debug(
                    "[rrf_retriever] Downweighted generic prompt (id=%d): %.4f → %.4f",
                    mid, score, downweighted_score
                )
                result.append((mid, downweighted_score))
            else:
                result.append((mid, score))

        # Re-sort by score (descending)
        result.sort(key=lambda x: x[1], reverse=True)
        return result
