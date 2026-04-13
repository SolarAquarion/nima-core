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
from typing import Dict, List, Optional, Set, Tuple, Union

from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL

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


def _build_namespace_filter(
    namespaces: Set[str],
    column: str = "mn.namespace",
) -> Tuple[str, List[str]]:
    """Return a (sql_fragment, bound_params) pair for fail-closed namespace filtering.

    Args:
        namespaces: The authorized namespace set from
                    `resolve_read_namespaces(user_id)`.
        column:     Fully-qualified SQL column to filter on
                    (e.g. ``mn.namespace`` when the query joins
                    `memory_nodes mn`, or ``namespace`` for a
                    bare query against memory_nodes).

    Returns:
        ``(fragment, params)`` where:
          - When ``NAMESPACE_ADMIN_ALL`` is in the set, fragment
            is ``"1=1"`` (no filter) and params is empty — admin
            queries see the whole corpus.
          - Otherwise, fragment is ``"<column> IN (?, ?, ...)"``
            with one placeholder per element, and params is the
            sorted list of namespace strings (sorted for log
            readability and deterministic parameter order).

    Raises:
        ValueError: when ``namespaces`` is None, empty, or any
                    element is empty/non-string. Fail-closed: a
                    caller that forgets to pass namespaces gets
                    a ValueError, never an unscoped query.
    """
    if not namespaces:
        raise ValueError(
            "namespaces is required (got empty set); pass {user_id} for "
            f"single-user reads or {{{NAMESPACE_ADMIN_ALL!r}}} for admin access"
        )
    cleaned: List[str] = []
    for ns in namespaces:
        if not isinstance(ns, str) or not ns.strip():
            raise ValueError(
                f"namespaces must contain non-empty strings; got element {ns!r}"
            )
        cleaned.append(ns.strip())

    if NAMESPACE_ADMIN_ALL in cleaned:
        return ("1=1", [])

    sorted_ns = sorted(cleaned)
    placeholders = ",".join("?" * len(sorted_ns))
    return (f"{column} IN ({placeholders})", sorted_ns)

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
    namespaces: Set[str],
    exclude_lobe: Optional[str] = None,
    limit: int = 30,
) -> set:
    """
    Find memories across ALL lobes that mention subject_name by name.

    For relationship questions like "Who is Melissa to you?", the speaker's
    lobe is used for spatial filtering, but memories from OTHER lobes
    that mention the subject are also relevant — they provide the subject's
    perspective on the relationship.

    PR2a fail-closed: the namespace predicate is applied to EVERY row
    returned by this helper, closing the bleed hole the spatial
    prefilter used to have (cross-namespace memories with a matching
    subject name would otherwise land in the RRF fusion as a standalone
    spatial signal and bypass PR2a's per-signal SQL enforcement).

    Args:
        conn: Database connection
        subject_name: Lowercased subject keyword (e.g., "melissa")
        namespaces: REQUIRED. Authorized namespace set from the caller.
        exclude_lobe: Lobe to exclude (the speaker's lobe — already covered)
        limit: Max memories to return per lobe expansion

    Returns:
        Set of memory IDs from other lobes that mention subject_name,
        restricted to the authorized namespace set.
    """
    if not namespaces:
        raise ValueError(
            "_get_cross_persona_memories: namespaces is required"
        )
    # The shared builder raises ValueError on empty sets, short-
    # circuits the admin sentinel, and emits sorted params for
    # deterministic logging.
    ns_sql, ns_params = _build_namespace_filter(namespaces)
    try:
        like_pattern = f"%{subject_name}%"
        if exclude_lobe:
            sql = (
                "SELECT id FROM memory_nodes mn "
                "WHERE text LIKE ? "
                "  AND is_ghost = 0 "
                "  AND lobe IS NOT NULL "
                "  AND lobe != ? "
                f"  AND {ns_sql} "
                "ORDER BY timestamp DESC "
                "LIMIT ?"
            )
            params = [like_pattern, exclude_lobe] + ns_params + [limit]
        else:
            sql = (
                "SELECT id FROM memory_nodes mn "
                "WHERE text LIKE ? "
                "  AND is_ghost = 0 "
                "  AND lobe IS NOT NULL "
                f"  AND {ns_sql} "
                "ORDER BY timestamp DESC "
                "LIMIT ?"
            )
            params = [like_pattern] + ns_params + [limit]
        rows = conn.execute(sql, params).fetchall()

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

    def _retrieve_vector(self, query: str, top_k: int, namespaces: Set[str]) -> List[int]:
        """Return ranked memory IDs via vec0 virtual table (O(log n)) with numpy fallback.

        Fail-closed namespace enforcement (PR2a):
        Both the vec0 path and the numpy fallback JOIN memory_nodes
        and constrain `mn.namespace IN (?, ?, ...)`. Admin sentinel
        short-circuits the filter via ``1=1``. The caller MUST
        provide a non-empty namespace set; an empty set raises
        ValueError before any SQL is issued.
        """
        ns_sql, ns_params = _build_namespace_filter(namespaces)

        try:
            query_vec = embed(query)
            query_arr = np.array(query_vec, dtype=np.float32)
        except Exception as exc:
            logger.debug("[rrf_retriever] Embedding failed: %s", exc)
            return []

        # Fast path: use sqlite-vec vec0 virtual table index.
        # vec0's MATCH operator can't be combined with arbitrary WHERE
        # clauses on joined tables in a single statement, so we
        # over-retrieve from vec0 (top_k * 4) then post-filter against
        # memory_nodes via a second IN-clause query. The over-retrieval
        # ratio of 4x is a defensive choice — if 75% of the top hits
        # belong to other namespaces, the user still gets `top_k`
        # results from their own. Documented as a perf tradeoff in
        # the PR2a ADR; PR2b's recall test verifies the ratio is
        # sufficient under realistic federation densities.
        if _HAS_SQLITE_VEC:
            try:
                conn = get_unified_conn(self._db_path)
                try:
                    over_k = top_k * 4
                    emb_blob = struct.pack(f"{len(query_arr)}f", *query_arr)
                    raw_rows = conn.execute(
                        "SELECT memory_id, distance FROM memories_vec "
                        f"WHERE embedding MATCH ? ORDER BY distance LIMIT {over_k}",
                        (emb_blob,),
                    ).fetchall()
                    if not raw_rows:
                        return []
                    candidate_ids = [row[0] for row in raw_rows]
                    # Post-filter by namespace: the canonical path is
                    # always to ask memory_nodes, never to trust an
                    # unfiltered intermediate result.
                    id_placeholders = ",".join("?" * len(candidate_ids))
                    sql = (
                        f"SELECT id FROM memory_nodes mn "
                        f"WHERE id IN ({id_placeholders}) AND {ns_sql}"
                    )
                    allowed_rows = conn.execute(
                        sql, list(candidate_ids) + ns_params,
                    ).fetchall()
                    allowed = {row[0] for row in allowed_rows}
                    # Preserve vec0's ordering for the IDs that survived.
                    ordered = [mid for mid in candidate_ids if mid in allowed]
                    return ordered[:top_k]
                finally:
                    conn.close()
            except Exception as exc:
                logger.debug("[rrf_retriever] vec0 query failed, falling back to numpy: %s", exc)

        # Fallback: full-table cosine scan, with the SAME namespace
        # filter applied at SELECT time so we never even compute
        # similarity for rows the caller can't read.
        try:
            conn = get_unified_conn(self._db_path)
            try:
                sql = (
                    "SELECT id, embedding FROM memory_nodes mn "
                    f"WHERE embedding IS NOT NULL AND {ns_sql}"
                )
                rows = conn.execute(sql, ns_params).fetchall()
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

    def _retrieve_response_patterns(
        self, query: str, top_k: int, namespaces: Set[str]
    ) -> List[int]:
        affects = detect_affect_from_text(query)
        if not affects:
            return []

        dominant_affect, intensity = max(affects.items(), key=lambda item: item[1])
        if intensity <= 0:
            return []

        user_affect_sig = f"{dominant_affect}-{float(intensity):.1f}"
        ns_sql, ns_params = _build_namespace_filter(namespaces)

        try:
            conn = get_unified_conn(self._db_path)
            try:
                # Helper returns memory IDs without namespace context;
                # post-filter via memory_nodes to enforce the caller's
                # authorized set. Over-fetch by 4x so the survivor
                # count after filtering still meets top_k.
                raw_ids = get_memories_by_response_pattern(
                    conn,
                    user_affect_sig=user_affect_sig,
                    limit=top_k * 4,
                )
                if not raw_ids:
                    return []
                id_placeholders = ",".join("?" * len(raw_ids))
                sql = (
                    f"SELECT id FROM memory_nodes mn "
                    f"WHERE id IN ({id_placeholders}) AND {ns_sql}"
                )
                allowed_rows = conn.execute(
                    sql, list(raw_ids) + ns_params,
                ).fetchall()
                allowed = {row[0] for row in allowed_rows}
                ordered = [mid for mid in raw_ids if mid in allowed]
                return ordered[:top_k]
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[rrf_retriever] response-pattern lookup failed: %s", exc)
            return []

    def _retrieve_emotional(
        self, query: str, top_k: int, namespaces: Set[str]
    ) -> List[int]:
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
        
        # Retrieve affectively resonant memories, then post-filter by
        # namespace via memory_nodes. Over-fetch by 4x so the
        # survivors after namespace pruning still meet top_k.
        ns_sql, ns_params = _build_namespace_filter(namespaces)
        try:
            conn = get_unified_conn(self._db_path)
            try:
                results = retrieve_affectively_resonant_memories(
                    conn,
                    target_affect=affect_vector,
                    top_k=top_k * 4,
                    valence_filter=valence_filter,
                )
                candidate_ids = [
                    r["id"] for r in results
                    if r.get("affect_match_score", 0) > 0.3
                ]
                if not candidate_ids:
                    return []
                id_placeholders = ",".join("?" * len(candidate_ids))
                sql = (
                    f"SELECT id FROM memory_nodes mn "
                    f"WHERE id IN ({id_placeholders}) AND {ns_sql}"
                )
                allowed_rows = conn.execute(
                    sql, list(candidate_ids) + ns_params,
                ).fetchall()
                allowed = {row[0] for row in allowed_rows}
                ordered = [mid for mid in candidate_ids if mid in allowed]
                return ordered[:top_k]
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
        namespaces: Optional[Set[str]] = None,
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
        if not namespaces:
            raise ValueError("namespaces is required for relationship retrieval")
        ns_sql, ns_params = _build_namespace_filter(namespaces, column="namespace")
        try:
            # Order by lobe relevance: person_user first (facts about
            # the person), then speaker's lobe, then everything else.
            # The namespace filter ensures relationship reads stay
            # inside the caller's authorized set even when a name
            # appears in multiple tenants' memories.
            conn = get_unified_conn(self._db_path)
            try:
                sql = (
                    "SELECT id, lobe, timestamp FROM memory_nodes "
                    "WHERE text LIKE ? "
                    "  AND is_ghost = 0 "
                    "  AND lobe IS NOT NULL "
                    f"  AND {ns_sql} "
                    "ORDER BY "
                    "  CASE lobe "
                    "    WHEN 'person_user' THEN 1 "
                    "    WHEN ? THEN 2 "
                    "    WHEN ? THEN 3 "
                    "    ELSE 4 "
                    "  END, "
                    "  timestamp DESC "
                    "LIMIT ?"
                )
                params = [f"%{subject_name}%"] + ns_params + [speaker_lobe, subject_lobe, top_k]
                rows = conn.execute(sql, params).fetchall()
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
        namespaces: Optional[Set[str]] = None,
        top_k: int = 7,
        methods: Optional[List[str]] = None,
        spatial_ids: Optional[set] = None,
        use_cortical_filter: bool = True,
        strict_spatial: Optional[bool] = None,
        signal_counts: Optional[Dict[str, int]] = None,
    ) -> List[Tuple[int, float]]:
        """
        Run multi-signal RRF retrieval and return fused results.

        Args:
            query:       Natural-language query string.
            namespaces:  REQUIRED. Set of namespace strings the caller
                         is authorized to read. Built by
                         ``resolve_read_namespaces(user_id)`` at the
                         API boundary — typically ``{user_id}`` for
                         single-user calls, ``{user_id, *groups}`` for
                         group-aware calls, ``{NAMESPACE_ADMIN_ALL}``
                         for admin access. An empty set or None
                         raises ValueError before any SQL fires.
                         This is the PR2a fail-closed contract: every
                         SQL-issuing retriever inside this call expands
                         the set into ``WHERE mn.namespace IN (?, ...)``.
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
            strict_spatial: Controls how spatial filtering is applied
                         (see ralplan PR2 step 5 for the auto-mode
                         coverage heuristic).

        Returns:
            List of (memory_id, rrf_score) tuples, best first.

        Raises:
            ValueError: when ``namespaces`` is None, empty, or
                        contains empty/non-string elements.
        """
        # Fail-closed: a caller that forgets to pass namespaces gets
        # a ValueError, never an unscoped query. Validated up front
        # before any SQL fires.
        if namespaces is None:
            raise ValueError(
                "namespaces is required; use {user_id} for single-user reads "
                f"or {{{NAMESPACE_ADMIN_ALL!r}}} for admin access"
            )
        # Run validation eagerly so the helper raises here, not deeper
        # in a sub-retriever where the error would be harder to trace.
        _build_namespace_filter(namespaces)

        if not query or not query.strip():
            return []

        # Thalamic route: detect brain regions and build spatial filter.
        # PR2a critical fix (coderabbit #258): pass namespaces so the
        # spatial prefilter SQL intersects with the authorized set
        # BEFORE spatial_ids reach _apply_spatial_strategy as an RRF
        # signal.
        prefiltered_spatial_ids = spatial_ids
        if use_cortical_filter and spatial_ids is None:
            prefiltered_spatial_ids = self._thalamic_route(query, namespaces)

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
            speaker_lobe = regions.get("lobe") if regions else None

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
                namespaces=namespaces,
            )
            ranked_lists = [relationship_ids] if relationship_ids else []

            # Supplement: other retrieval methods.
            # We include ALL other ranked lists — RRF fusion naturally boosts
            # memories that appear in both relationship_ids AND other signals.
            # This avoids overly restrictive filtering that would silence
            # relevant vector/graph/hebbian hits that keyword missed.
            if self._parallel:
                other_lists = self._run_parallel(query, enabled, namespaces)
            else:
                other_lists = self._run_sequential(query, enabled, namespaces)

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
                ranked_lists = self._run_parallel(query, enabled, namespaces)
            else:
                ranked_lists = self._run_sequential(query, enabled, namespaces)

            if prefiltered_spatial_ids is not None:
                ranked_lists = self._apply_spatial_strategy(
                    ranked_lists,
                    prefiltered_spatial_ids,
                    strict_spatial,
                    namespaces=namespaces,
                )

        # PR2b: populate optional signal_counts output dict for the
        # API layer's search_metadata.
        #
        # IMPORTANT (PR #259 review): these counts are AGGREGATED
        # across all signals, NOT per-signal. The field names
        # `semantic_candidates` / `symbolic_candidates` are kept
        # for API contract stability but their actual semantics
        # are:
        #
        #   semantic_candidates = number of UNIQUE memory ids
        #     across all ranked_lists. Represents the size of the
        #     UNION — the full set of memories the caller's query
        #     reached before RRF fusion deduped and ranked them.
        #     The "semantic" label is historical and does NOT mean
        #     "vector-signal-only".
        #
        #   symbolic_candidates = TOTAL number of mids across all
        #     ranked_lists, WITH DUPLICATES. An id that surfaces
        #     in both the vector and keyword signals counts twice.
        #     Represents the total work the retrievers did across
        #     the signal stack, not any specific signal.
        #
        #   intersection_size = number of unique ids that appeared
        #     in ≥2 signals. These are the strongest fusion
        #     winners — high agreement across independent signals
        #     is a strong relevance indicator.
        #
        # The SearchMetadata pydantic model in the API layer
        # carries a matching "aggregate, not per-signal" comment.
        # PR2c will refactor _run_parallel/_run_sequential to
        # return a {signal_name: ranked_list} dict so true
        # per-signal attribution becomes possible without
        # breaking this contract.
        if signal_counts is not None:
            seen_counts: Dict[int, int] = {}
            for rl in ranked_lists:
                for mid in rl:
                    seen_counts[mid] = seen_counts.get(mid, 0) + 1
            signal_counts["semantic_candidates"] = len(seen_counts)
            signal_counts["symbolic_candidates"] = sum(len(rl) for rl in ranked_lists)
            signal_counts["intersection_size"] = sum(
                1 for c in seen_counts.values() if c >= 2
            )

        fused = reciprocal_rank_fusion(ranked_lists, k=self._k)

        # Downweight generic prompts (Issue 3 fix)
        fused = self._downweight_generic_prompts(fused)

        return fused[:top_k]

    def retrieve_ids(
        self,
        query: str,
        namespaces: Optional[Set[str]] = None,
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
            namespaces:  REQUIRED. See `retrieve()` for semantics.
            top_k:       Number of results.
            methods:     Optional method subset.
            spatial_ids: Optional brain-spatial pre-filter set.
            use_cortical_filter: If True, auto-detect brain regions (default).
            strict_spatial: Spatial filtering strategy (see retrieve()).

        Returns:
            List of memory IDs, best first.

        Raises:
            ValueError: when ``namespaces`` is None or empty.
        """
        return [
            mid for mid, _ in self.retrieve(
                query,
                namespaces=namespaces,
                top_k=top_k,
                methods=methods,
                spatial_ids=spatial_ids,
                use_cortical_filter=use_cortical_filter,
                strict_spatial=strict_spatial,
            )
        ]

    # ------------------------------------------------------------------
    # Internal orchestration
    # ------------------------------------------------------------------

    def _run_parallel(
        self, query: str, enabled: set, namespaces: Set[str]
    ) -> List[List[int]]:
        """Run all enabled retrieval methods concurrently."""
        ranked_lists: List[List[int]] = []

        futures: Dict[str, concurrent.futures.Future] = {}

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            if "vector" in enabled:
                futures["vector"] = pool.submit(
                    self._retrieve_vector, query, self._vector_top_k, namespaces
                )
            if "keyword" in enabled and self._keyword.available:
                futures["keyword"] = pool.submit(
                    self._keyword.retrieve, query, self._keyword_top_k, namespaces
                )
            if "response_patterns" in enabled:
                futures["response_patterns"] = pool.submit(
                    self._retrieve_response_patterns,
                    query,
                    self._response_pattern_top_k,
                    namespaces,
                )
            if "emotional" in enabled:
                futures["emotional"] = pool.submit(
                    self._retrieve_emotional,
                    query,
                    self._emotional_top_k,
                    namespaces,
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
                    self._graph.retrieve, vector_ids[:20], self._graph_top_k, namespaces
                )

            if "hebbian" in enabled and vector_ids:
                futures["hebbian"] = pool.submit(
                    self._get_hebbian_ranked, vector_ids, namespaces
                )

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

    def _run_sequential(
        self, query: str, enabled: set, namespaces: Set[str]
    ) -> List[List[int]]:
        """Run all enabled retrieval methods one at a time."""
        ranked_lists: List[List[int]] = []

        vector_ids: List[int] = []
        if "vector" in enabled:
            vector_ids = self._retrieve_vector(query, self._vector_top_k, namespaces)
            if vector_ids:
                ranked_lists.append(vector_ids)

        if "keyword" in enabled and self._keyword.available:
            kw = self._keyword.retrieve(query, self._keyword_top_k, namespaces)
            if kw:
                ranked_lists.append(kw)

        if "response_patterns" in enabled:
            rp = self._retrieve_response_patterns(
                query, self._response_pattern_top_k, namespaces
            )
            if rp:
                ranked_lists.append(rp)

        if "graph" in enabled and self._graph.available and vector_ids:
            gr = self._graph.retrieve(vector_ids[:20], self._graph_top_k, namespaces)
            if gr:
                ranked_lists.append(gr)

        if "hebbian" in enabled and vector_ids:
            hb = self._get_hebbian_ranked(vector_ids, namespaces)
            if hb:
                ranked_lists.append(hb)

        if "emotional" in enabled:
            em = self._retrieve_emotional(
                query, self._emotional_top_k, namespaces
            )
            if em:
                ranked_lists.append(em)

        return ranked_lists

    # ------------------------------------------------------------------
    # Thalamic Routing (Cortical Pre-Filter)
    # ------------------------------------------------------------------

    def _thalamic_route(
        self, query: str, namespaces: Set[str]
    ) -> Optional[set]:
        """
        Thalamic routing: detect brain regions from query and build
        spatial filter set for memory_ids.

        The thalamus acts as a switch/router — it detects brain regions
        (lobe/region/cortex) from the query using the CorticalFilterEngine,
        then uses the HippocampalQueryBuilder to generate SQL that
        filters memory_nodes by spatial metadata.

        PR2a fail-closed (coderabbit #258 critical fix): the spatial
        pre-filter was bypassing the namespace contract because it
        fetched IDs from a raw SELECT that didn't include the
        namespace predicate. Any cross-namespace memory with a
        matching lobe/region/cortex would then land in the RRF signal
        stack as a "spatial" signal and reach fusion without per-
        signal enforcement. Now the namespace filter is applied at
        the spatial query level AND propagated into the cross-
        persona expansion path.

        Args:
            query:      Natural language query string.
            namespaces: REQUIRED. Authorized namespace set. Every
                        spatial-prefilter ID returned has already
                        been intersected with this set at the SQL
                        level.

        Returns:
            Set of memory_ids matching the spatial filter AND the
            authorized namespace set, or None if no spatial regions
            detected (global search).
        """
        if not namespaces:
            raise ValueError("_thalamic_route: namespaces is required")

        # Use cortical filter to detect brain regions
        regions = self._cortical_filter.detect_all_regions(query)
        lobe = regions.get("lobe")
        region = regions.get("region")
        cortex = regions.get("cortex")

        logger.debug(
            "[ThalamicRoute] Query='%s' → lobe=%s, region=%s, cortex=%s",
            query[:80],
            lobe,
            region,
            cortex,
        )

        # If no regions detected, return None (global search)
        if not any([lobe, region, cortex]):
            logger.debug("[ThalamicRoute] No brain regions detected — global search")
            return None

        # Build spatial SQL query using hippocampal builder
        spatial_sql, spatial_params = self._hippocampal_builder.build_spatial_query(
            lobe=lobe, region=region, cortex=cortex
        )

        if spatial_sql is None:
            return None

        ns_sql, ns_params = _build_namespace_filter(namespaces)

        # Execute query against database using parameterized query.
        # The namespace predicate wraps the hippocampal SQL fragment
        # so both the spatial and tenant constraints apply in one
        # statement — no separate post-filter pass, no bleed window.
        try:
            conn = get_unified_conn(self._db_path)
            try:
                full_sql = (
                    f"SELECT id FROM memory_nodes mn WHERE ({spatial_sql}) AND {ns_sql}"
                )
                rows = conn.execute(
                    full_sql, list(spatial_params) + ns_params,
                ).fetchall()
                # Use dict.fromkeys to preserve SQL result order while deduplicating.
                spatial_ids = list(dict.fromkeys(row[0] for row in rows))

                # Cross-persona expansion for relationship questions.
                # Must run with the same authorized namespace set so
                # "Who is Melissa to you?" can't reach Melissa
                # memories in a tenant the caller isn't part of.
                subject_name = _extract_relationship_subject(query)
                if subject_name:
                    cross_persona_ids = _get_cross_persona_memories(
                        conn,
                        subject_name,
                        namespaces=namespaces,
                        exclude_lobe=lobe,
                    )
                    if cross_persona_ids:
                        existing = set(spatial_ids)
                        spatial_ids.extend(
                            x for x in cross_persona_ids if x not in existing
                        )
                        logger.info(
                            "[ThalamicRoute] Cross-persona expansion: +%d memories "
                            "mentioning '%s' from other lobes (namespace-scoped)",
                            len(cross_persona_ids), subject_name,
                        )

                logger.info(
                    "[ThalamicRoute] Spatial filter matched %d memories "
                    "(lobe=%s, region=%s, cortex=%s, ns=%s)",
                    len(spatial_ids),
                    lobe, region, cortex, sorted(namespaces),
                )
                return spatial_ids if spatial_ids else None
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[ThalamicRoute] Spatial query failed: %s", exc)
            return None

    def _get_hebbian_ranked(
        self, vector_ids: List[int], namespaces: Set[str]
    ) -> List[int]:
        """
        Use HebbianGraphUpdater to produce a Hebbian-ranked list.

        Takes the top half of vector_ids as "top results" and scores
        all vector_ids by Hebbian co-activation strength. The output
        is filtered against the caller's authorized namespace set so
        any boosted IDs that belong to other tenants are dropped.

        PR2a fail-closed semantics: vector_ids are already namespace-
        scoped (they came from `_retrieve_vector` which applied the
        same filter), so this method's filter is defense-in-depth —
        it catches edges where the hebbian boost surfaces a node
        whose namespace differs from the seed.
        """
        if not vector_ids:
            return []
        ns_sql, ns_params = _build_namespace_filter(namespaces)
        try:
            top_half = vector_ids[: max(1, len(vector_ids) // 2)]
            boost = self._hebbian.get_hebbian_boost(vector_ids, top_half)
            ranked = sorted(boost.keys(), key=lambda n: boost[n], reverse=True)
            if not ranked:
                return []
            # Defense-in-depth: filter the boosted IDs by namespace.
            conn = get_unified_conn(self._db_path)
            try:
                id_placeholders = ",".join("?" * len(ranked))
                sql = (
                    f"SELECT id FROM memory_nodes mn "
                    f"WHERE id IN ({id_placeholders}) AND {ns_sql}"
                )
                allowed_rows = conn.execute(
                    sql, list(ranked) + ns_params,
                ).fetchall()
            finally:
                conn.close()
            allowed = {row[0] for row in allowed_rows}
            return [mid for mid in ranked if mid in allowed]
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
        namespaces: Optional[Set[str]] = None,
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
            spatial_ids:   Set of spatially-filtered memory IDs (already
                           namespace-scoped by `_thalamic_route` or the
                           API-layer `get_memory_ids_by_spatial` call).
            strict_spatial: Filtering strategy (True/False/None for auto).
            namespaces:    PR2a round-2 fix (coderabbit PR #258 major):
                           used as the denominator for auto-mode coverage.
                           `spatial_ids` is already tenant-scoped, so
                           comparing its length against the WHOLE corpus
                           would under-estimate coverage and bias auto
                           mode toward `boost` even when the spatial
                           filter actually covers most of what the caller
                           can read. Passing the caller's namespaces set
                           lets `_count_total_memories` restrict its
                           COUNT(*) to the authorized tenant(s) for a
                           fair coverage ratio.

        Returns:
            Modified ranked_lists with spatial strategy applied.
        """
        spatial_list = list(spatial_ids)
        if not spatial_list:
            return ranked_lists

        # Auto mode: decide based on spatial coverage
        if strict_spatial is None:
            total_memories = self._count_total_memories(namespaces=namespaces)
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

    def _count_total_memories(
        self, namespaces: Optional[Set[str]] = None
    ) -> int:
        """
        Count total memories in the database for coverage ratio calculation.

        PR2a round-2 fix (coderabbit PR #258 major): when a
        namespace set is passed, restrict the count to the
        authorized tenant(s) so the spatial auto-mode denominator
        matches the numerator (which is `_thalamic_route`'s
        namespace-filtered spatial_ids). Without this, a tenant
        with a small slice of a large multi-tenant corpus would
        always see spatial_ratio near 0 and get pushed into boost
        mode even when their spatial filter actually covered 80%
        of their own memories.

        When `namespaces` is None or empty we fall back to the
        global count — preserves legacy behavior for the hook
        path that doesn't have a user_id.
        """
        try:
            conn = get_unified_conn(self._db_path)
            try:
                if namespaces:
                    # Round 3 fix (coderabbit PR #258 major):
                    # route through the shared namespace-filter
                    # helper so input normalization matches the rest
                    # of the retriever. Passing `{" alice "}` now
                    # strips the whitespace (just like every other
                    # SQL path) instead of treating it as a
                    # zero-match set and flipping the spatial
                    # auto-mode to the wrong branch.
                    ns_sql, ns_params = _build_namespace_filter(
                        namespaces, column="namespace",
                    )
                    if ns_sql == "1=1":
                        row = conn.execute(
                            "SELECT COUNT(*) FROM memory_nodes"
                        ).fetchone()
                    else:
                        row = conn.execute(
                            f"SELECT COUNT(*) FROM memory_nodes WHERE {ns_sql}",
                            ns_params,
                        ).fetchone()
                else:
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
