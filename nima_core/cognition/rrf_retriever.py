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
import sqlite3
import struct
import threading
import time as _perf_time
from collections import defaultdict
from pathlib import Path
from typing import ClassVar, Dict, List, Optional, Set, Tuple, Union

from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL
from nima_core.cognition.embedding_cache import get_embedding_cache
from nima_core.storage import open_nima_db
from nima_core.storage.db_health import (
    DBHealthStatus,
    get_db_health,
    guard_db_errors,
)
from nima_core.federation.metrics import (
    record_nima_retrieve_latency,
    record_nima_signal_latency,
    record_nima_signal_orphaned,
)


# Signals that survive DB corruption. Keyword (FTS5) has no viable
# fallback when the shadow tables are damaged, so it is dropped on
# CORRUPT. Vector has a numpy fallback inside _retrieve_vector. Graph,
# hebbian, response_patterns, and emotional are plain SQL against
# memory_nodes / hebbian_edges and can be retried (the guard_db_errors
# wrapper absorbs any residual failures without crashing retrieve()).
_CORRUPT_SAFE_SIGNALS: frozenset[str] = frozenset(
    {"vector", "response_patterns", "emotional", "graph", "hebbian", "entity"}
)

# Entity signal constants (used by _retrieve_entity)
_ENTITY_TOKEN_RE = re.compile(r"\b[\w'-]{3,}\b")
_ENTITY_COUNT_CACHE: Dict[str, Tuple[int, float]] = {}
_ENTITY_CACHE_TTL: float = 5.0  # seconds — one DB roundtrip per TTL window

# Sentinel used by the thalamic LRU to distinguish "cached None"
# (spatial filter ran and returned no usable ids) from "not cached".
_MISSING = object()

# Thalamic LRU entries older than this are treated as cache misses.
# 5 s is short enough that a memory written by ``_store_turn`` is
# almost immediately visible to repeat queries on the same key, and
# long enough to amortize the spatial query cost across burst-pattern
# usage (chat back-and-forth, retry loops).
_THALAMIC_CACHE_TTL_SEC: float = 5.0
_RESPONSE_PATTERNS_TTL: float = 300.0  # re-check every 5 min


def _fts5_quote(term: str) -> str:
    """Wrap *term* as a literal FTS5 phrase, immune to FTS5 syntax.

    FTS5 ``MATCH`` interprets bareword input as its query DSL: ``OR``,
    ``NOT``, ``NEAR``, ``+``, ``-``, ``*``, parens, and column filters
    all have meaning. Names like ``C++``, ``AT&T``, or any string
    containing ``OR`` would either raise a syntax error or silently
    change the search semantics.

    Wrapping the value in double quotes turns it into an FTS5 phrase
    literal — the contents are tokenized but not parsed as operators.
    Any internal ``"`` is escaped by doubling. Returns a string that
    is safe to bind into a ``MATCH ?`` placeholder.
    """
    return '"' + term.replace('"', '""') + '"'

import numpy as np  # noqa: E402

from nima_core.cognition.cortical_filter import CorticalFilterEngine, HippocampalQueryBuilder  # noqa: E402
from nima_core.cognition.emotion_detection import detect_affect_from_text  # noqa: E402
from nima_core.config import NIMA_DB_PATH, NIMA_EMBEDDING_CACHE, NER_ENABLED, RRF_ENTITY_WEIGHT  # noqa: E402
from nima_core.embeddings import embed  # noqa: E402
from nima_core.cognition.graph_retriever import GraphRetriever  # noqa: E402
from nima_core.cognition.keyword_retriever import KeywordRetriever  # noqa: E402
from nima_core.storage.hebbian_updater import HebbianGraphUpdater  # noqa: E402
from nima_core.storage.unified_db import (  # noqa: E402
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
    # Shared builder raises on empty sets / normalizes admin sentinel.
    ns_sql, ns_params = _build_namespace_filter(namespaces)
    try:
        # Two-step: FTS5 MATCH on the subject name (~1 ms) then
        # post-filter for lobe / is_ghost / namespace / order on the
        # narrow result set. Replaces a LIKE '%name%' full table scan
        # that was ~200 ms on 30k rows and dominated p99 for
        # relationship queries ("Who is X to you?").
        over_k = max(limit * 20, 200)
        # Wrap subject_name as an FTS5 literal phrase. Names with
        # punctuation (``C++``, ``AT&T``) or words coinciding with FTS5
        # operators (``OR``, ``NOT``) would otherwise raise a syntax
        # error or silently change semantics.
        fts_rows = conn.execute(
            "SELECT rowid FROM memory_fts "
            "WHERE memory_fts MATCH ? "
            "ORDER BY rank "
            "LIMIT ?",
            (_fts5_quote(subject_name), over_k),
        ).fetchall()
        if not fts_rows:
            return set()
        candidate_ids = [int(r[0]) for r in fts_rows]
        id_placeholders = ",".join("?" * len(candidate_ids))
        if exclude_lobe:
            post_sql = (
                f"SELECT id FROM memory_nodes mn "
                f"WHERE mn.id IN ({id_placeholders}) "
                f"  AND mn.is_ghost = 0 "
                f"  AND mn.lobe IS NOT NULL "
                f"  AND mn.lobe != ? "
                f"  AND {ns_sql} "
                f"ORDER BY mn.timestamp DESC "
                f"LIMIT ?"
            )
            params = candidate_ids + [exclude_lobe] + ns_params + [limit]
        else:
            post_sql = (
                f"SELECT id FROM memory_nodes mn "
                f"WHERE mn.id IN ({id_placeholders}) "
                f"  AND mn.is_ghost = 0 "
                f"  AND mn.lobe IS NOT NULL "
                f"  AND {ns_sql} "
                f"ORDER BY mn.timestamp DESC "
                f"LIMIT ?"
            )
            params = candidate_ids + ns_params + [limit]
        rows = conn.execute(post_sql, params).fetchall()
        return {row[0] for row in rows}
    except Exception as exc:
        logger.debug("[ThalamicRoute] Cross-persona memory lookup failed: %s", exc)
        return set()


def reciprocal_rank_fusion(
    ranked_lists: List[List[int]],
    k: int = _RRF_K,
    weights: Optional[List[float]] = None,
) -> List[Tuple[int, float]]:
    """
    Fuse multiple ranked memory ID lists into a single ranking.

    Args:
        ranked_lists: Each inner list is an ordered sequence of memory IDs,
                      best match first, from a single retrieval source.
        k:            Rank-smoothing constant (default 60).
        weights:      Optional per-list multipliers (same length as
                      ranked_lists). Defaults to 1.0 for each list.
                      Used to apply RRF_ENTITY_WEIGHT to the entity signal.

    Returns:
        List of (memory_id, fused_score) tuples sorted descending by score.
        Higher score = better fused rank.
    """
    scores: Dict[int, float] = defaultdict(float)
    for i, ranked_list in enumerate(ranked_lists):
        w = weights[i] if weights and i < len(weights) else 1.0
        for rank, memory_id in enumerate(ranked_list):
            # rank is 0-based; the original RRF paper uses 1-based rank
            scores[memory_id] += w / (k + rank + 1)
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
        keyword_first: bool = True,
        keyword_vector_threshold: int = 8,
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
            keyword_first:  Run keyword FTS5 synchronously in the main thread
                           first; use its top-N IDs to constrain/shortcut vector
                           search. Trades slight latency for much better recall on
                           queries with specific terms. Default True.
            keyword_vector_threshold: When keyword finds ≥ this many hits, skip
                           vector search entirely and return keyword results as
                           the primary signal. Set lower for more keyword reliance,
                           higher for more semantic depth. Default 20.
        """
        self._k = k
        self._vector_top_k = vector_top_k
        self._keyword_top_k = keyword_top_k
        self._graph_top_k = graph_top_k
        self._response_pattern_top_k = response_pattern_top_k
        self._emotional_top_k = emotional_top_k
        self._parallel = parallel
        self._keyword_first = keyword_first
        self._keyword_vector_threshold = keyword_vector_threshold
        self._db_path = str(graph_db or fts_db or NIMA_DB_PATH)

        # Sub-retrievers
        self._keyword = KeywordRetriever(db_path=Path(self._db_path))
        self._graph = GraphRetriever(db_path=Path(self._db_path))
        self._hebbian = HebbianGraphUpdater(db_path=self._db_path)

        # Thalamus routing — cortical pre-filter for spatial memory navigation
        self._cortical_filter = CorticalFilterEngine()
        self._hippocampal_builder = HippocampalQueryBuilder()

        # Wire Issue 25: cache layer mapping to avoid a DB round-trip every retrieve
        self._layer_cache: Dict[int, Tuple[str, float]] = {}  # memory_id → (layer, cached_at)
        self._layer_cache_ttl = 30.0  # seconds
        #
        # Lazily constructed. Kept for the lifetime of the retriever
        # because ``ThreadPoolExecutor.__exit__`` calls
        # ``shutdown(wait=True)`` which blocks on any thread still
        # running — and Python can't cancel a worker thread. Re-
        # creating the pool inside every ``_run_parallel`` call was the
        # mechanism that turned a single slow signal into a pipeline-
        # wide hang, even after per-future timeouts expired.
        #
        # max_workers=8 gives headroom for orphaned signals that
        # exceeded the wall-clock budget and are still draining.
        self._pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._slow_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._pool_lock = threading.Lock()

        # Thalamic-route LRU. The spatial SQL + cross-persona
        # lookup together cost 30-100 ms for relationship queries
        # and common lobes — duplicate queries within a session
        # burn it repeatedly. 128 entries is cheap.
        #
        # Each entry is (timestamp, value). Entries older than
        # ``_THALAMIC_CACHE_TTL_SEC`` are treated as stale, so a
        # newly stored memory becomes visible to repeat queries
        # within at most that window. The TTL is also bumped to
        # zero by ``invalidate_thalamic_cache`` (called from the
        # write path) for immediate eviction on local writes.
        self._thalamic_cache: "dict[tuple, tuple[float, Optional[set]]]" = {}
        self._thalamic_cache_order: list[tuple] = []
        self._thalamic_cache_lock = threading.Lock()
        self._thalamic_ns_invalidated_at: "dict[str, float]" = {}   # namespace → monotonic ts
        self._thalamic_global_invalidated_at: float = 0.0            # admin/unknown-namespace writes

        # Lazy gate for response_patterns signal: None = unchecked,
        # True/False = cached result with TTL so a later HebbianAffectiveLearner
        # write is eventually detected without requiring a process restart.
        self._response_patterns_populated: Optional[bool] = None
        self._response_patterns_check_time: float = 0.0

        # Edge-table density gating. The two signals share
        # ``hebbian_edges`` but have very different cost/benefit
        # profiles:
        #
        #  * **Hebbian boost** (1-hop): cheap (~3 ms) and produces
        #    top_k hits per call when the seed nodes have any
        #    neighbours. Net positive on any non-trivial graph.
        #
        #  * **Graph traversal** (2-hop): more expensive (~7 ms)
        #    and only the second hop adds anything beyond hebbian.
        #    On a sparse graph the 2-hop expansion typically
        #    surfaces 0-2 extra memories — not worth the latency.
        #
        # Threshold: hebbian needs >1500 edges (covers the early
        # boot phase). Graph needs >50000 to be net positive given
        # the marginal 2-hop yield.
        self._hebbian_signal_enabled: bool = True
        self._graph_signal_enabled: bool = True
        try:
            _c = get_unified_conn(self._db_path)
            try:
                _cnt = _c.execute(
                    "SELECT COUNT(*) FROM hebbian_edges"
                ).fetchone()[0]
                self._hebbian_signal_enabled = int(_cnt) > 1500
                self._graph_signal_enabled = int(_cnt) > 50000
            finally:
                _c.close()
        except Exception:
            pass
        # Backwards-compat alias used elsewhere in the code path.
        self._graph_worth_running = self._hebbian_signal_enabled

    def invalidate_thalamic_cache(self, namespace: "str | None" = None) -> None:
        """Mark cached thalamic-route entries for the given namespace as stale.

        Called from the write path (``_store_turn`` and friends) so a
        memory written *during* an active session is visible to the
        next retrieve() instead of being filtered out by an older
        spatial_ids snapshot.

        When ``namespace`` is provided only cache entries whose key
        includes that namespace are considered stale — entries for
        other namespaces remain valid. When ``namespace`` is None
        (admin write or unknown origin) the global timestamp is
        bumped, which invalidates all entries regardless of namespace.
        """
        ts = _perf_time.monotonic()
        with self._thalamic_cache_lock:
            if namespace is None:
                # Admin write or unknown namespace — flush everything.
                self._thalamic_global_invalidated_at = ts
            else:
                self._thalamic_ns_invalidated_at[namespace] = ts
                # Bound dict size to prevent unbounded growth with many one-off namespaces.
                if len(self._thalamic_ns_invalidated_at) > 1000:
                    sorted_ns = sorted(
                        self._thalamic_ns_invalidated_at,
                        key=lambda k: self._thalamic_ns_invalidated_at[k],
                    )
                    for old_ns in sorted_ns[:500]:
                        del self._thalamic_ns_invalidated_at[old_ns]
                    # Bump global so evicted namespaces can't sneak stale entries through.
                    self._thalamic_global_invalidated_at = ts

    def prewarm(self) -> None:
        """Warm up the retriever so the first user query is fast.

        Loads the embedding cache (~200 ms on 30k rows), starts the
        fast-signal pool workers, and pre-warms the Ollama HTTP
        connection. Safe to call multiple times. Callers should
        invoke this during API startup so no user request pays the
        cold-path cost.
        """
        try:
            cache = get_embedding_cache(self._db_path)
            # Force load now so the first user request doesn't pay
            # the ~180ms cold-path cost of loading 33k embeddings.
            cache.load_or_refresh()
            logger.debug("[rrf_retriever] prewarm: embedding_cache loaded %d rows", cache.row_count)
        except Exception as exc:
            logger.debug("[rrf_retriever] prewarm cache failed: %s", exc)
        # Kick the pool so worker threads exist before the first real submit.
        try:
            pool = self._get_pool()
            pool.submit(lambda: None).result(timeout=1.0)
        except Exception:
            pass
        # Pre-embed a primer so the HTTP connection to Ollama is warm.
        try:
            embed("prewarm primer")
        except Exception:
            pass

    def _get_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        """Lazily build and return the persistent fast-signal executor.

        Used by vector, response_patterns, emotional, graph, and
        hebbian — every signal that typically finishes in under 30ms.
        """
        if self._pool is None:
            with self._pool_lock:
                if self._pool is None:
                    self._pool = concurrent.futures.ThreadPoolExecutor(
                        max_workers=24,  # Increased for concurrent burst: keyword-first means
                        thread_name_prefix="rrf-fast",  # graph/hebbian fire after vector resolves,
                    )  # so we need more headroom for the fan-out
        return self._pool

    def _get_slow_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        """Lazily build and return the slow-signal executor.

        Keyword FTS5 is ~900ms on a 30k-row DB even with a healthy
        index. Its thread always orphans past the tail budget, so if
        it shares the main pool with the fast signals it starves
        them on high-QPS runs. A dedicated pool with generous
        headroom keeps the fast-signal critical path clean.

        256 slots gives 256 * 900ms = 230s of keyword orphan
        headroom. At 10 QPS with a 900ms keyword per call, we'd
        accumulate 10 new orphans per second minus however many
        drained in the last second = net zero at steady state, with
        plenty of burst headroom.
        """
        if self._slow_pool is None:
            with self._pool_lock:
                if self._slow_pool is None:
                    self._slow_pool = concurrent.futures.ThreadPoolExecutor(
                        max_workers=256,
                        thread_name_prefix="rrf-slow",
                    )
        return self._slow_pool

    def _filter_enabled_signals(self, enabled: set) -> set:
        """Drop signals that can't survive the current DB health state.

        When the DB is CORRUPT, FTS5 keyword search burns its entire
        internal timeout and returns nothing — it's pure dead weight.
        Skip it so the tail budget isn't wasted waiting for it to
        orphan. UNKNOWN and OK keep every signal the caller asked for.
        """
        health = get_db_health(self._db_path)
        if health is DBHealthStatus.CORRUPT:
            dropped = enabled - _CORRUPT_SAFE_SIGNALS
            if dropped:
                logger.warning(
                    "[rrf_retriever] DB health=CORRUPT, dropping signals: %s",
                    sorted(dropped),
                )
            return enabled & _CORRUPT_SAFE_SIGNALS
        return enabled

    def _check_response_patterns_populated(self) -> bool:
        """Return True if response_patterns table has at least one row.

        Result is cached with a TTL of _RESPONSE_PATTERNS_TTL seconds so
        that rows written by HebbianAffectiveLearner are eventually visible
        without a process restart.
        """
        now = _perf_time.monotonic()
        if (self._response_patterns_populated is not None and
                now - self._response_patterns_check_time < _RESPONSE_PATTERNS_TTL):
            return self._response_patterns_populated
        try:
            conn = open_nima_db(self._db_path)
            count = conn.execute(
                "SELECT COUNT(*) FROM response_patterns"
            ).fetchone()[0]
            conn.close()
            self._response_patterns_populated = count > 0
        except Exception:
            self._response_patterns_populated = False
        self._response_patterns_check_time = now
        return self._response_patterns_populated

    def _guarded(self, fn):
        """Return a callable that runs *fn* under guard_db_errors.

        Centralises health-flag bookkeeping for every signal method so
        a DatabaseError at any query site flips the health flag to
        CORRUPT and returns an empty signal list instead of crashing
        the pipeline. The path is bound at call time (late binding)
        so subclasses overriding ``_db_path`` still see the right
        target.
        """
        guarded = guard_db_errors(path=self._db_path, default=[])(fn)
        return guarded

    def _timed_signal(self, signal_name: str, fn):
        """Wrap *fn* so its wall-clock duration is recorded as a metric.

        Combined with :meth:`_guarded` at the submit site for full
        coverage: health bookkeeping + per-signal timing histogram.
        """
        def wrapper(*args, **kwargs):
            t0 = _perf_time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                record_nima_signal_latency(
                    signal_name,
                    (_perf_time.perf_counter() - t0) * 1000.0,
                )
        wrapper.__name__ = getattr(fn, "__name__", "wrapper")
        return wrapper

    def _submit_signal(self, pool, signal_name, fn, *args):
        """Submit *fn* to *pool* under guard + timing.

        One-line helper so every ``pool.submit`` in ``_run_parallel``
        goes through the same guard-then-time pipeline. Guard runs
        INSIDE timing so we also record the latency of any corruption-
        triggered soft failure.
        """
        return pool.submit(
            self._timed_signal(signal_name, self._guarded(fn)),
            *args,
        )

    def close(self, wait: bool = True) -> None:
        """Shut down both signal executors. Safe to call multiple times.

        When *wait* is True (the default), blocks until every in-flight
        task on both pools has drained. This matters for tests whose
        DB file lives in a ``tmp_path`` that pytest will unlink after
        the test returns: if the keyword slow-pool orphan is still
        mid-query when the file vanishes, sqlite segfaults. Tests
        MUST call ``close()`` (with wait=True) before teardown.
        Production callers usually hit this on process shutdown and
        can afford the short wait.
        """
        with self._pool_lock:
            fast = self._pool
            slow = self._slow_pool
            self._pool = None
            self._slow_pool = None
        if fast is not None:
            fast.shutdown(wait=wait)
        if slow is not None:
            slow.shutdown(wait=wait)

    def __enter__(self) -> "RRFRetriever":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Vector retrieval (SQLite cosine similarity)
    # ------------------------------------------------------------------

    def _retrieve_vector(
        self,
        query: str,
        top_k: int,
        namespaces: Set[str],
        spatial_ids: Optional[set] = None,
        query_vec: Optional[list] = None,
    ) -> List[int]:
        """Return ranked memory IDs for *query*.

        Three-tier fast path:
          1. In-memory ``EmbeddingCache`` (NumPy matmul) — single-digit
             ms on 30k rows. Supports the cortical pre-filter via
             ``spatial_ids``.
          2. ``sqlite-vec`` vec0 virtual table — ~40 ms brute-force.
          3. Full-table numpy cosine fallback — slow, only if both
             above paths fail.

        Fail-closed namespace enforcement (PR2a):
        Every path filters by the caller's authorized namespace set
        before returning. Admin sentinel short-circuits the filter via
        ``1=1``. An empty or ``None`` namespace set raises
        ``ValueError`` before any SQL is issued.
        """
        ns_sql, ns_params = _build_namespace_filter(namespaces)

        # Skip re-embedding if the caller already computed the query
        # vector (retrieve() runs embed in parallel with the thalamic
        # route to collapse two main-thread costs).
        if query_vec is None:
            try:
                query_vec = embed(query)
            except Exception as exc:
                logger.debug("[rrf_retriever] Embedding failed: %s", exc)
                return []
        try:
            query_arr = np.array(query_vec, dtype=np.float32)
        except Exception as exc:
            logger.debug("[rrf_retriever] query_vec coercion failed: %s", exc)
            return []

        # Fast path 1: in-memory embedding cache (NumPy matmul).
        # The cache holds L2-normalized embeddings in a (N, 768)
        # float32 matrix; the query becomes a single dot product
        # against the masked subset. On a 30k-row healthy DB this is
        # <10 ms including the namespace mask and optional spatial
        # pre-filter — an order of magnitude faster than vec0.
        # Set NIMA_EMBEDDING_CACHE=0 to skip for debugging.
        if NIMA_EMBEDDING_CACHE:
            try:
                cache = get_embedding_cache(self._db_path)
                hits = cache.top_k(
                    query_arr,
                    namespaces_set=set(namespaces),
                    spatial_ids=spatial_ids,
                    top_k=top_k,
                )
                if hits:
                    return hits
            except Exception as exc:
                logger.debug(
                    "[rrf_retriever] embedding cache miss, falling back: %s",
                    exc,
                )

        # Fast path 2: sqlite-vec vec0 virtual table.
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
            except sqlite3.DatabaseError:
                # Let corruption bubble to the guard_db_errors wrapper
                raise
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
        except sqlite3.DatabaseError:
            raise  # propagate corruption to guard_db_errors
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
        except sqlite3.DatabaseError:
            raise  # propagate corruption to guard_db_errors
        except Exception as exc:
            logger.debug("[rrf_retriever] response-pattern lookup failed: %s", exc)
            return []

    def _retrieve_emotional(
        self, query: str, top_k: int, namespaces: Set[str],
        current_affect: Optional[List[float]] = None,
    ) -> List[int]:
        """
        Retrieve memories based on emotional resonance with the query.

        Uses the 7D Panksepp affect vector from the query (or the caller-supplied
        ``current_affect`` session vector) to find memories with similar emotional
        signatures, boosting affectively similar content.

        Args:
            query: Natural language query string
            top_k: Maximum number of results to return
            namespaces: Authorized namespace set (SQL-scoped)
            current_affect: Optional 7-element Panksepp vector supplied by the
                caller (e.g. ``req.currentAffect``).  When provided and valid,
                used directly as the affect vector, bypassing keyword detection.

        Returns:
            List of memory IDs ranked by emotional similarity
        """
        affect_order = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]

        if current_affect is not None and len(current_affect) == 7:
            # Use caller-supplied session affect vector directly.
            affect_vector = list(current_affect)
            norm = sum(x * x for x in affect_vector) ** 0.5
            if norm == 0:
                return []
            affect_vector = [x / norm for x in affect_vector]
            # Derive dominant affect for valence filter from the normalised vector.
            dominant_idx = affect_vector.index(max(affect_vector))
            dominant_affect = affect_order[dominant_idx]
        else:
            # Detect affect from query text (original path).
            affects = detect_affect_from_text(query)
            if not affects:
                logger.debug("[rrf_retriever] No affect detected in query, skipping emotional retrieval")
                return []

            # Build 7D Panksepp affect vector
            affect_vector = [0.0] * 7
            for affect_name, intensity in affects.items():
                if affect_name in affect_order:
                    idx = affect_order.index(affect_name)
                    affect_vector[idx] = intensity

            # Normalize to ensure valid vector
            norm = sum(x * x for x in affect_vector) ** 0.5
            if norm == 0:
                return []
            affect_vector = [x / norm for x in affect_vector]

            # Determine dominant affect for valence filter
            dominant_affect = max(affects.items(), key=lambda x: x[1])[0]

        # Determine valence filter from dominant affect
        # Positive valence: SEEKING, LUST, CARE, PLAY
        # Negative valence: RAGE, FEAR, PANIC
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
        except sqlite3.DatabaseError:
            raise  # propagate corruption to guard_db_errors
        except Exception as exc:
            logger.debug("[rrf_retriever] emotional retrieval failed: %s", exc)
            return []

    # ------------------------------------------------------------------
    # Entity signal (6th RRF signal — NER_ENABLED only)
    # ------------------------------------------------------------------

    def _retrieve_entity(
        self,
        query: str,
        namespaces: Optional[Set[str]] = None,
        limit: int = 50,
    ) -> List[int]:
        """6th RRF signal: memory_entities join by case-insensitive entity-name matching.

        Tokenizes the query, looks up entity rows whose lowercased name matches
        any token, and returns the associated memory IDs ranked by recency with
        optional lifecycle modulation (re-emerging +20 %, declining -20 %).

        Gated by a 5-second TTL count cache so the first DB roundtrip per
        TTL window is the only overhead when the entities table is empty.
        """
        now = _perf_time.monotonic()
        cached = _ENTITY_COUNT_CACHE.get(self._db_path)
        if not cached or (now - cached[1]) >= _ENTITY_CACHE_TTL:
            try:
                conn = open_nima_db(self._db_path, timeout=5.0, readonly=True)
                try:
                    count = conn.execute("SELECT COUNT(1) FROM entities").fetchone()[0]
                finally:
                    conn.close()
            except Exception:
                count = 0
            _ENTITY_COUNT_CACHE[self._db_path] = (count, now)
        else:
            count = cached[0]

        if count == 0:
            return []

        tokens = {t.lower() for t in _ENTITY_TOKEN_RE.findall(query)}
        if not tokens:
            return []

        try:
            conn = open_nima_db(self._db_path, timeout=5.0)
            try:
                placeholders = ",".join("?" * len(tokens))
                if namespaces:
                    ns_sql, ns_params = _build_namespace_filter(namespaces)
                else:
                    ns_sql, ns_params = "1=1", []
                rows = conn.execute(
                    f"SELECT DISTINCT me.memory_id, e.name "
                    f"FROM entities e "
                    f"JOIN memory_entities me ON me.entity_id = e.id "
                    f"JOIN memory_nodes mn ON mn.id = me.memory_id "
                    f"WHERE lower(e.name) IN ({placeholders}) "
                    f"AND {ns_sql} "
                    f"ORDER BY me.memory_id DESC LIMIT ?",
                    (*tokens, *ns_params, limit),
                ).fetchall()

                phase_map: Dict[str, str] = {}
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("[rrf_retriever] entity signal failed: %s", exc)
            return []

        scores: List[Tuple[int, float]] = []
        for memory_id, name in rows:
            base = 1.0
            phase = phase_map.get(name.lower() if name else "")
            if phase == "re-emerging":
                base *= 1.2
            elif phase == "declining":
                base *= 0.8
            scores.append((memory_id, base))
        scores.sort(key=lambda x: x[1], reverse=True)
        return [mid for mid, _ in scores]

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
        current_affect: Optional[List[float]] = None,
    ) -> List[Tuple[int, float]]:
        _t_retrieve_start = _perf_time.perf_counter()
        try:
            return self._retrieve_impl(
                query,
                namespaces=namespaces,
                top_k=top_k,
                methods=methods,
                spatial_ids=spatial_ids,
                use_cortical_filter=use_cortical_filter,
                strict_spatial=strict_spatial,
                signal_counts=signal_counts,
                current_affect=current_affect,
            )
        finally:
            record_nima_retrieve_latency(
                (_perf_time.perf_counter() - _t_retrieve_start) * 1000.0
            )

    def _retrieve_impl(
        self,
        query: str,
        namespaces: Optional[Set[str]] = None,
        top_k: int = 7,
        methods: Optional[List[str]] = None,
        spatial_ids: Optional[set] = None,
        use_cortical_filter: bool = True,
        strict_spatial: Optional[bool] = None,
        signal_counts: Optional[Dict[str, int]] = None,
        current_affect: Optional[List[float]] = None,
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
            cache_key = (query, tuple(sorted(namespaces)))
            now = _perf_time.monotonic()
            hit = _MISSING
            with self._thalamic_cache_lock:
                entry = self._thalamic_cache.get(cache_key)
                if entry is not None:
                    ts, value = entry
                    # Stale if older than the TTL OR predates the most
                    # recent invalidate call from the write path.
                    # Per-namespace check: any namespace in the key that
                    # was invalidated after this entry was cached makes
                    # the entry stale (only for the affected namespaces).
                    namespaces_in_key = cache_key[1] if isinstance(cache_key[1], (tuple, list)) else ()
                    ns_stale = any(
                        self._thalamic_ns_invalidated_at.get(ns, 0.0) > ts
                        for ns in namespaces_in_key
                    )
                    if (
                        now - ts <= _THALAMIC_CACHE_TTL_SEC
                        and ts >= self._thalamic_global_invalidated_at
                        and not ns_stale
                    ):
                        hit = value
            if hit is not _MISSING:
                prefiltered_spatial_ids = hit
            else:
                _guarded_thalamic = guard_db_errors(
                    path=self._db_path, default=None
                )(self._thalamic_route)
                prefiltered_spatial_ids = _guarded_thalamic(query, namespaces)
                with self._thalamic_cache_lock:
                    self._thalamic_cache[cache_key] = (
                        _perf_time.monotonic(),
                        prefiltered_spatial_ids,
                    )
                    # Refresh LRU position so a re-cached key is
                    # promoted to the back of the eviction queue.
                    try:
                        self._thalamic_cache_order.remove(cache_key)
                    except ValueError:
                        pass
                    self._thalamic_cache_order.append(cache_key)
                    while len(self._thalamic_cache_order) > 128:
                        evict = self._thalamic_cache_order.pop(0)
                        self._thalamic_cache.pop(evict, None)
        query_vec = None  # vector signal will embed on its own worker thread

        _default_signals = {
            "vector",
            "keyword",
            "graph",
            "hebbian",
            "response_patterns",
            "emotional",
        }
        if NER_ENABLED:
            _default_signals.add("entity")
        enabled = set(methods) if methods else _default_signals
        # Drop signals that can't survive the current DB health state.
        enabled = self._filter_enabled_signals(enabled)
        # Gate response_patterns: skip entirely when the table is empty
        # (zero rows = HebbianAffectiveLearner has never run).  The check
        # is lazy-cached so it costs at most one DB round-trip per process.
        if "response_patterns" in enabled and not self._check_response_patterns_populated():
            enabled.discard("response_patterns")

        # Relationship-question override:
        # For "Who is X to you?" queries, the relationship keyword search
        # is far more semantically correct than vector/keyword search.
        # Vector embedding for "Who is Melissa to you?" matches wrong memories.
        # We replace normal spatial + other retrieval with relationship search
        # as the primary signal, supplemented by other methods only if they
        # also mention the subject name.
        subject_name = _extract_relationship_subject(query)
        is_relationship_question = bool(subject_name)
        entity_idx: Optional[int] = None
        emotional_idx: Optional[int] = None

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
                other_lists, _, _ = self._run_parallel(query, enabled, namespaces, current_affect=current_affect)
            else:
                other_lists, _, _ = self._run_sequential(query, enabled, namespaces, current_affect=current_affect)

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
                ranked_lists, entity_idx, emotional_idx = self._run_parallel(query, enabled, namespaces, prefiltered_spatial_ids, query_vec, current_affect)
            else:
                ranked_lists, entity_idx, emotional_idx = self._run_sequential(query, enabled, namespaces, current_affect=current_affect)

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

        rrf_weights: Optional[List[float]] = None
        if entity_idx is not None and RRF_ENTITY_WEIGHT != 1.0:
            rrf_weights = [1.0] * len(ranked_lists)
            rrf_weights[entity_idx] = RRF_ENTITY_WEIGHT
        # Boost emotional signal weight when caller explicitly provides a
        # session affect vector — doubles influence so minority-affect memories
        # (RAGE=1.5%, FEAR=0.7%) can break through semantic dominance.
        if emotional_idx is not None and current_affect is not None and len(current_affect) == 7:
            if rrf_weights is None:
                rrf_weights = [1.0] * len(ranked_lists)
            rrf_weights[emotional_idx] = 2.0
        fused = reciprocal_rank_fusion(ranked_lists, k=self._k, weights=rrf_weights)

        # Downweight generic prompts (Issue 3 fix)
        fused = self._downweight_generic_prompts(fused)

        # Boost consolidated/distilled layers over raw input/output turns
        fused = self._apply_layer_boost(fused)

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

    # Wall-clock budgets (seconds). The vector future gates graph +
    # hebbian seeding so it gets its own slot; the rest share a single
    # global budget so no combination of slow signals can exceed the
    # total. Both are intentionally well under the API layer's 3.0 s
    # outer timeout so we fail fast inside the signal stack instead of
    # bubbling a timeout up to the FastAPI handler.
    #
    # These are deliberately tight. Vector is normally <50 ms against
    # the vec0 index on a healthy DB. The tail budget must be short
    # enough that a consistently-slow signal (FTS5 keyword search is
    # ~900ms on 30k rows even on a healthy DB) orphans quickly and
    # retrieve() stays lightning-fast; the non-keyword tail signals
    # (response_patterns, emotional, graph, hebbian) almost always
    # finish under 5 ms, so the budget only needs to cover them.
    #
    # NOTE: These budgets must stay at or above embeddings._TIMEOUT
    # (3.0s) so embed() calls complete before their futures time out.
    # If _TIMEOUT exceeds these budgets, orphaned threads exhaust the
    # ThreadPoolExecutor and retrieve() hangs indefinitely.
    _VECTOR_BUDGET_SECONDS = 3.5  # embed() timeout + margin for cache lookup
    _TAIL_BUDGET_SECONDS = 0.50  # 2x typical tail latency (5ms → 50ms buffer)

    def _run_parallel(
        self,
        query: str,
        enabled: set,
        namespaces: Set[str],
        spatial_ids: Optional[set] = None,
        query_vec: Optional[list] = None,
        current_affect: Optional[List[float]] = None,
    ) -> Tuple[List[List[int]], Optional[int]]:
        """Run all enabled retrieval methods.

        When ``_keyword_first`` is True (default), keyword FTS5 runs
        SYNCHRONOUSLY in the main thread first (~1 ms) and its top-K
        results become the search space for vector search. This avoids
        scanning all 33k memories when keyword already found targeted
        hits — keyword recall for specific-term queries (e.g., "David
        reminders") is often better than semantic search and 100× faster.

        The signal ordering is:
          1. keyword (sync, main thread) → keyword_ids
          2. vector  (async, pool)       → scoped to keyword_ids if available
          3. graph / hebbian (async, pool) → seeded from vector_ids
          4. response_patterns / emotional (async, pool)
          5. entity (async, pool)

        If keyword finds ≥ ``_keyword_vector_threshold`` hits, vector
        search is SKIPPED entirely (keyword results are returned directly).
        This gives a sub-10ms first response for keyword-heavy queries.
        """
        pool = self._get_pool()
        ranked_lists: List[List[int]] = []
        entity_idx: Optional[int] = None
        emotional_idx: Optional[int] = None
        futures: Dict[str, concurrent.futures.Future] = {}
        keyword_ids: List[int] = []

        # ── Fire embed on pool (runs in parallel with keyword main-thread) ──
        embed_future: Optional[concurrent.futures.Future] = None
        if "vector" in enabled:
            embed_future = pool.submit(lambda: embed(query))

        # ── Keyword (synchronous, main thread) ─────────────────────────────
        # Runs while embed computes on the pool. ~1 ms on 33k rows.
        if self._keyword_first and "keyword" in enabled and self._keyword.available:
            try:
                keyword_ids = self._keyword.retrieve(
                    query, self._keyword_top_k, namespaces,
                )
            except Exception as exc:
                logger.debug("[rrf_retriever] keyword sync failed: %s", exc)

            # Wire Issue 5: always contribute keyword_ids to ranked_lists when non-empty,
            # even if below threshold — sub-threshold hits still narrow vector search
            # and improve exact-match recall.
            if keyword_ids:
                ranked_lists.append(keyword_ids)

        # ── Keyword hits → skip vector (keyword IS the vector signal) ────────
        # Still fire remaining signals for RRF diversity, using keyword_ids
        # as the graph/hebbian seed instead of vector_ids.
        keyword_skip_vector = len(keyword_ids) >= self._keyword_vector_threshold

        # ── Resolve embed + fire vector (blocking on embed) ──────────────────
        vector_ids: List[int] = []
        if "vector" in enabled:
            if keyword_skip_vector:
                # Skip vector entirely — keyword replaced it
                pass
            else:
                # Block on embed (~28 ms), then submit vector retrieval.
                # This fires ~28 ms after keyword started, vs ~29 ms sequential.
                query_vec_actual: Optional[list] = None
                if embed_future:
                    try:
                        query_vec_actual = embed_future.result(timeout=5.0)
                    except Exception as exc:
                        logger.debug("[rrf_retriever] embed future failed: %s", exc)
                        query_vec_actual = None

                # Build spatial narrowing from keyword or spatial_ids
                vector_spatial_ids: Optional[set] = None
                if keyword_ids and len(keyword_ids) < self._keyword_vector_threshold:
                    vector_spatial_ids = set(keyword_ids)
                elif spatial_ids:
                    vector_spatial_ids = spatial_ids

                if query_vec_actual is not None:
                    futures["vector"] = self._submit_signal(
                        pool, "vector", self._retrieve_vector,
                        query, self._vector_top_k, namespaces,
                        vector_spatial_ids, query_vec_actual,
                    )

        # ── response_patterns + emotional ───────────────────────────────────
        _has_affect = False
        if "response_patterns" in enabled or "emotional" in enabled:
            try:
                _has_affect = bool(detect_affect_from_text(query))
            except Exception:
                # Wire Issue 11: default to False on exception — True forces
                # unnecessary affect signal processing on parse/infra errors.
                _has_affect = False
        if _has_affect and "response_patterns" in enabled:
            futures["response_patterns"] = self._submit_signal(
                pool, "response_patterns", self._retrieve_response_patterns,
                query, self._response_pattern_top_k, namespaces,
            )
        # Emotional signal fires when query has detectable affect OR when the
        # caller passes a session affect vector (current_affect).  The latter
        # ensures minority-affect memories (e.g. RAGE, ~1.5 % of corpus) can
        # enter the result set via a dedicated signal even when they rank low
        # on semantic similarity alone.
        _fire_emotional = _has_affect or (
            current_affect is not None and len(current_affect) == 7
        )
        if _fire_emotional and "emotional" in enabled:
            futures["emotional"] = self._submit_signal(
                pool, "emotional", self._retrieve_emotional,
                query, self._emotional_top_k, namespaces, current_affect,
            )

        # ── entity ──────────────────────────────────────────────────────────
        if "entity" in enabled:
            futures["entity"] = self._submit_signal(
                pool, "entity", self._retrieve_entity,
                query, namespaces, 50,
            )

        # ── Resolve vector future ───────────────────────────────────────────
        if "vector" in futures:
            try:
                vector_ids = futures["vector"].result(
                    timeout=self._VECTOR_BUDGET_SECONDS
                )
                if vector_ids:
                    ranked_lists.append(vector_ids)
            except concurrent.futures.TimeoutError:
                logger.debug(
                    "[rrf_retriever] vector exceeded %.1fs budget — orphaning",
                    self._VECTOR_BUDGET_SECONDS,
                )
            except Exception as exc:
                logger.debug("[rrf_retriever] vector future failed: %s", exc)

        # ── graph + hebbian (seeded from vector_ids OR keyword_ids) ─────────
        # If vector was skipped, use keyword_ids as the seed for graph/hebbian.
        seed_ids = vector_ids if vector_ids else (keyword_ids if keyword_ids else [])
        if "graph" in enabled and self._graph.available and seed_ids and self._graph_signal_enabled:
            # Graph traversal is a chronically slow signal on this corpus, often
            # multi-second, so keep it off the fast pool and out of the hot-path
            # tail wait. If it finishes quickly we still pick it up later, but it
            # should never impose a fixed latency floor on interactive retrieve().
            futures["graph"] = self._submit_signal(
                self._get_slow_pool(),
                "graph",
                self._graph.retrieve,
                seed_ids[:20], self._graph_top_k, namespaces,
            )
        if "hebbian" in enabled and seed_ids and self._hebbian_signal_enabled:
            futures["hebbian"] = self._submit_signal(
                pool, "hebbian", self._get_hebbian_ranked,
                seed_ids, namespaces,
            )

        # ── Tail wait ────────────────────────────────────────────────────────
        fast_names = ("response_patterns", "emotional", "hebbian", "entity")
        fast_remaining = [(n, f) for n, f in futures.items() if n in fast_names]
        if fast_remaining:
            concurrent.futures.wait(
                [f for _, f in fast_remaining],
                timeout=self._TAIL_BUDGET_SECONDS,
                return_when=concurrent.futures.ALL_COMPLETED,
            )
            for name, fut in fast_remaining:
                if not fut.done():
                    record_nima_signal_orphaned(name)
                    continue
                try:
                    result = fut.result()
                    if result:
                        if name == "entity":
                            entity_idx = len(ranked_lists)
                        elif name == "emotional":
                            emotional_idx = len(ranked_lists)
                        ranked_lists.append(result)
                except Exception as exc:
                    logger.debug("[rrf_retriever] %s future failed: %s", name, exc)

        # Opportunistic graph collection: keep graph off the interactive tail
        # wait, but still include it when it happens to finish by merge time.
        graph_fut = futures.get("graph")
        if graph_fut is not None:
            if graph_fut.done():
                try:
                    graph_result = graph_fut.result()
                    if graph_result:
                        ranked_lists.append(graph_result)
                except Exception as exc:
                    logger.debug("[rrf_retriever] graph future failed: %s", exc)
            else:
                record_nima_signal_orphaned("graph")

        return ranked_lists, entity_idx, emotional_idx

    def _run_sequential(
        self, query: str, enabled: set, namespaces: Set[str],
        current_affect: "Optional[List[float]]" = None,
    ) -> Tuple[List[List[int]], Optional[int], Optional[int]]:
        """Run all enabled retrieval methods one at a time.

        Returns:
            (ranked_lists, entity_idx, emotional_idx)
        """
        ranked_lists: List[List[int]] = []
        entity_idx: Optional[int] = None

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

        emotional_idx: Optional[int] = None
        if "emotional" in enabled:
            em = self._retrieve_emotional(
                query, self._emotional_top_k, namespaces,
                current_affect=current_affect,
            )
            if em:
                emotional_idx = len(ranked_lists)
                ranked_lists.append(em)

        if "entity" in enabled:
            ent = self._retrieve_entity(query, namespaces, 50)
            if ent:
                entity_idx = len(ranked_lists)
                ranked_lists.append(ent)

        return ranked_lists, entity_idx, emotional_idx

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
        # Cap the spatial fetch: the brain-spatial filter is only a
        # speed-up if it actually NARROWS the candidate set. When the
        # detected lobe/region is broad (e.g. the user's own
        # ``person_<user>`` lobe, which owns most memories), the
        # SELECT returns thousands of rows, costs ~75 ms, AND yields
        # a spatial_ids set so large that downstream signals gain
        # nothing from the mask. Cap at ``_SPATIAL_EFFECTIVE_LIMIT``;
        # if we hit the cap, treat the filter as ineffective and
        # return None (global search).
        _SPATIAL_EFFECTIVE_LIMIT = 2000
        try:
            conn = get_unified_conn(self._db_path)
            try:
                full_sql = (
                    f"SELECT id FROM memory_nodes mn "
                    f"WHERE ({spatial_sql}) AND {ns_sql} "
                    f"LIMIT {_SPATIAL_EFFECTIVE_LIMIT + 1}"
                )
                rows = conn.execute(
                    full_sql, list(spatial_params) + ns_params,
                ).fetchall()
                if len(rows) > _SPATIAL_EFFECTIVE_LIMIT:
                    logger.debug(
                        "[ThalamicRoute] spatial filter matched >%d rows — "
                        "treating as ineffective, falling back to global search",
                        _SPATIAL_EFFECTIVE_LIMIT,
                    )
                    return None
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
        except sqlite3.DatabaseError:
            raise  # propagate corruption to guard_db_errors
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
        except sqlite3.DatabaseError:
            raise  # propagate corruption to guard_db_errors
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

        # Fast path: ask the embedding cache. It pre-computes the
        # generic flag for every memory at load time so the hot path
        # does O(1) set lookups instead of a fresh connection, SQL
        # round-trip, and regex loop per retrieve (the old path was
        # ~4 ms per call - 37% of total retrieve time).
        try:
            cache = get_embedding_cache(self._db_path)
        except Exception:
            cache = None

        GENERIC_PENALTY_FACTOR = 0.1
        result: List[Tuple[int, float]] = []
        any_generic = False

        if cache is not None and cache.row_count > 0:
            for mid, score in fused:
                if cache.is_generic_prompt(mid):
                    result.append((mid, score * GENERIC_PENALTY_FACTOR))
                    any_generic = True
                else:
                    result.append((mid, score))
            if any_generic:
                result.sort(key=lambda x: x[1], reverse=True)
            return result

        # Fallback: no cache available (very early startup or test).
        # Defer to the old SQL-based path.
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
        for mid, score in fused:
            text = text_map.get(mid, "")
            if self._is_generic_prompt(text or ""):
                result.append((mid, score * GENERIC_PENALTY_FACTOR))
                any_generic = True
            else:
                result.append((mid, score))
        if any_generic:
            result.sort(key=lambda x: x[1], reverse=True)
        return result

    # ------------------------------------------------------------------
    # Layer-quality boost
    # ------------------------------------------------------------------

    # Consolidated/distilled layers carry higher signal than raw turns.
    _LAYER_BOOST: ClassVar[dict] = {
        "episodic": 1.6,
        "insight": 1.5,
        "semantic": 1.3,
        "contemplation": 1.2,
        "milestone": 1.4,
        "core": 1.4,
        "skill": 1.1,
        "procedural": 1.1,
    }

    def _apply_layer_boost(
        self,
        fused: List[Tuple[int, float]],
    ) -> List[Tuple[int, float]]:
        """Boost RRF scores for consolidated memory layers.

        Raw input/output turns dominate by sheer count (35K vs a few
        hundred episodic distillations). Applying a multiplier to
        higher-signal layers lets them surface ahead of raw conversation
        noise without replacing the RRF fusion signal.

        Wire Issue 25: layer mapping is cached per memory_id with a 30s TTL
        to avoid a DB round-trip on every retrieve call.
        """
        if not fused:
            return fused

        now = _perf_time.monotonic()
        memory_ids = [mid for mid, _ in fused]

        # Try to satisfy from cache first
        layer_map: dict[int, str] = {}
        uncached_ids: list[int] = []
        for mid in memory_ids:
            entry = self._layer_cache.get(mid)
            if entry is not None:
                layer, cached_at = entry
                if now - cached_at < self._layer_cache_ttl:
                    layer_map[mid] = layer
                else:
                    uncached_ids.append(mid)
            else:
                uncached_ids.append(mid)

        # Fetch uncached IDs from DB
        if uncached_ids:
            placeholders = ",".join("?" * len(uncached_ids))
            try:
                conn = get_unified_conn(self._db_path)
                try:
                    # SECURITY FIX: Use fixed column list (id, layer) instead of
                    # dynamic _cols to prevent SQL injection via column manipulation.
                    rows = conn.execute(
                        "SELECT id, layer FROM memory_nodes WHERE id IN ("
                        + placeholders
                        + ")",
                        uncached_ids,
                    ).fetchall()
                    for row in rows:
                        layer_map[row[0]] = row[1] or ""
                        self._layer_cache[row[0]] = (row[1] or "", now)
                finally:
                    conn.close()
            except Exception as exc:
                logger.debug("[rrf_retriever] Layer boost lookup failed: %s", exc)
                # Fallback: treat uncached as unknown layer

        boosted = [
            (mid, score * self._LAYER_BOOST.get(layer_map.get(mid, ""), 1.0))
            for mid, score in fused
        ]
        boosted.sort(key=lambda x: x[1], reverse=True)
        return boosted
