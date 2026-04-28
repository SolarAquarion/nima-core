#!/usr/bin/env python3
"""
Keyword Retriever
=================
BM25 full-text search via SQLite FTS5 for NIMA 2.0 RRF retrieval.

Queries the NIMA unified SQLite (memory_fts table) and returns
a ranked list of memory IDs suitable for RRF fusion.

Usage:
    from nima_core.cognition.keyword_retriever import KeywordRetriever

    kr = KeywordRetriever()
    ranked_ids = kr.retrieve("David NIMA memory", top_k=20)

Author: NIMA 2.0 Phase 2
Date: 2026-03-27
"""

import re
import sqlite3
import threading
import logging
from pathlib import Path
from typing import List, Optional, Set

from nima_core.config import NIMA_DB_PATH
from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL
from nima_core.storage import open_nima_db
from nima_core.storage.db_health import guard_db_errors

logger = logging.getLogger(__name__)

# Common English stop words that add no signal to FTS5 keyword search.
_FTS5_STOP_WORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "shall", "can", "need", "dare",
    "ought", "used", "i", "me", "my", "we", "our", "you", "your", "he",
    "she", "it", "they", "them", "their", "this", "that", "these", "those",
    "what", "which", "who", "whom", "how", "when", "where", "why", "s",
    "up", "out", "if", "then", "than", "so", "as", "not", "no", "its",
    "also", "just", "about", "any", "all", "each", "other", "more",
    "there", "here", "now", "get", "got", "let", "like", "make", "know",
    "see", "go", "us", "currently", "working", "please", "tell", "show",
})

# FTS5 special characters that must be stripped from query tokens.
_FTS5_SPECIAL = re.compile(r'["\'\(\)\[\]\{\}\*\:\^\~\!\?\,\.\;\<\>\=\+\-]')


def _preprocess_fts_query(query: str) -> str:
    """Convert a natural-language query to an FTS5 OR-joined keyword query.

    Strips stop words and punctuation, then joins remaining terms with OR
    so BM25 ranks by relevance rather than requiring every word to match.
    Falls back to the sanitized original if no meaningful terms remain.
    """
    tokens = _FTS5_SPECIAL.sub(" ", query.lower()).split()
    keywords = [t for t in tokens if len(t) >= 3 and t not in _FTS5_STOP_WORDS]
    if not keywords:
        # Last resort: sanitize original but keep structure
        sanitized = _FTS5_SPECIAL.sub(" ", query).strip()
        return sanitized if sanitized else query
    return " OR ".join(dict.fromkeys(keywords))  # dedup, preserve order


def _build_keyword_namespace_filter(
    namespaces: Set[str],
) -> tuple:
    """Return (sql_fragment, params) for fail-closed namespace filtering.

    Mirrors the helper in rrf_retriever — kept local here so
    KeywordRetriever has no cross-module circular import.
    """
    if not namespaces:
        raise ValueError(
            "namespaces is required for KeywordRetriever; pass {user_id} "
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
    return (f"mn.namespace IN ({placeholders})", sorted_ns)

# Default FTS5 database — NIMA unified SQLite (memory_fts table)
_DEFAULT_FTS_DB = NIMA_DB_PATH


class KeywordRetriever:
    """
    BM25 keyword retriever over SQLite FTS5.

    Returns an ordered list of memory IDs (lowest BM25 rank = best match first),
    suitable for RRF fusion alongside vector and graph results.

    The underlying FTS5 table is `memory_fts` in the NIMA unified SQLite.
    Each row has a `rowid` that maps to the memory_nodes.id column.
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        """
        Args:
            db_path: Path to the SQLite FTS5 database.
                     Defaults to NIMA_DB_PATH.
        """
        self._db_path = Path(db_path) if db_path else _DEFAULT_FTS_DB
        self._available = self._db_path.exists()
        if not self._available:
            logger.warning(
                "[keyword_retriever] FTS5 DB not found at %s — keyword retrieval disabled",
                self._db_path,
            )

    @property
    def available(self) -> bool:
        """True if the FTS5 database exists and can be queried."""
        return self._available

    def retrieve(
        self, query: str, top_k: int = 20, namespaces: Optional[Set[str]] = None
    ) -> List[int]:
        """
        Run a BM25 keyword search and return ranked memory IDs.

        Args:
            query:      Natural-language or keyword search string.
            top_k:      Maximum number of results to return.
            namespaces: REQUIRED. Set of namespaces the caller may
                        read. Empty/None raises ValueError.

        Returns:
            List of integer memory IDs ordered from most to least
            relevant, filtered to the caller's authorized namespace
            set. Empty list if the database is unavailable or the
            query fails.

        Raises:
            ValueError: when ``namespaces`` is None or empty.
        """
        if not self._available:
            return []
        if not query or not query.strip():
            return []
        if namespaces is None:
            raise ValueError("KeywordRetriever.retrieve: namespaces is required")

        ns_sql, ns_params = _build_keyword_namespace_filter(namespaces)
        fts_query = _preprocess_fts_query(query)

        @guard_db_errors(path=str(self._db_path), default=[])
        def _run() -> List[int]:
            return self._run_bm25(fts_query, top_k, ns_sql, ns_params)

        return _run()

    def _run_bm25(
        self,
        query: str,
        top_k: int,
        ns_sql: str,
        ns_params: List[str],
    ) -> List[int]:
        """Execute the BM25 SQL behind :func:`retrieve`.

        Pulled into its own method so :func:`retrieve` can wrap this
        body with ``guard_db_errors`` without dragging the preflight
        validation into the decorator.
        """
        try:
            # Two-step query: FTS5 MATCH first (~1 ms on 30k rows),
            # then namespace post-filter on the narrow result set.
            # The single-statement JOIN against memory_nodes was
            # ~1000× slower because SQLite's planner drove the JOIN
            # from the namespace index (30k rows) and did an FTS5
            # MATCH for each row. Fetching FTS5 over_k = top_k * 4
            # first keeps us under top_k results after namespace
            # survival pruning.
            sql = (
                "SELECT rowid, bm25(memory_fts) AS rank "
                "FROM   memory_fts "
                "WHERE  memory_fts MATCH ? "
                "ORDER  BY rank "
                "LIMIT  ?"
            )
            # Execute with a per-query timeout so a slow FTS5 scan
            # does not block the entire RRF retrieval pipeline. On
            # join timeout we call ``_conn.interrupt()`` from the
            # outer thread — sqlite3's interrupt() is documented as
            # safe to call concurrently and aborts the in-flight
            # query cleanly, so the worker thread exits before the
            # caller's test teardown can unlink the DB file.
            # (Without interrupt, the worker kept running after the
            # join timed out, held a cursor into the DB, and
            # segfaulted when pytest cleaned up tmp_path.)
            _result_holder: list = []
            _exc_holder: list = []
            _conn_holder: list = []

            # Over-fetch aggressively from FTS5 so post-filter
            # survival stays above top_k even when the matching rows
            # are heavily skewed to other namespaces. FTS5 MATCH is
            # ~1 ms for hundreds of hits on a 30k-row DB, so
            # oversizing costs nothing. Floor of 200 keeps small
            # test fixtures happy.
            over_k = max(top_k * 50, 200)

            def _execute() -> None:
                try:
                    _conn = open_nima_db(str(self._db_path), timeout=10.0, readonly=True)
                    _conn_holder.append(_conn)
                    try:
                        _cursor = _conn.cursor()
                        _cursor.execute(sql, [query, over_k])
                        _result_holder.append(_cursor.fetchall())
                    finally:
                        _conn.close()
                except Exception as e:
                    _exc_holder.append(e)

            t = threading.Thread(target=_execute, daemon=True)
            t.start()
            t.join(timeout=3.0)
            if t.is_alive():
                if _conn_holder:
                    try:
                        _conn_holder[0].interrupt()
                    except Exception:
                        pass
                t.join(timeout=1.0)
                logger.debug(
                    "[keyword_retriever] FTS5 query timed out after 3s, interrupted"
                )
                return []
            if _exc_holder:
                if isinstance(_exc_holder[0], sqlite3.OperationalError) and "interrupted" in str(_exc_holder[0]).lower():
                    return []
                raise _exc_holder[0]
            rows = _result_holder[0] if _result_holder else []
            if not rows:
                return []

            candidate_ids = [int(r[0]) for r in rows]

            # Post-filter by namespace on the narrow FTS5 result set.
            # This second query hits memory_nodes via primary key +
            # namespace and is ~1 ms for a few hundred candidates.
            id_placeholders = ",".join("?" * len(candidate_ids))
            post_sql = (
                f"SELECT id FROM memory_nodes mn "
                f"WHERE mn.id IN ({id_placeholders}) AND mn.is_ghost = 0 AND {ns_sql}"
            )
            post_conn = open_nima_db(str(self._db_path), timeout=10.0, readonly=True)
            try:
                allowed_rows = post_conn.execute(
                    post_sql,
                    list(candidate_ids) + ns_params,
                ).fetchall()
            finally:
                post_conn.close()
            allowed = {row[0] for row in allowed_rows}
            ordered = [mid for mid in candidate_ids if mid in allowed]
            return ordered[:top_k]
        except sqlite3.OperationalError as exc:
            # Table may not exist yet (fresh install) — degrade gracefully.
            logger.debug(
                "[keyword_retriever] FTS5 query failed (table may not exist): %s", exc
            )
            return []
        except sqlite3.DatabaseError:
            # Corruption-class errors (malformed, not-a-database, etc.)
            # propagate to the guard_db_errors wrapper in retrieve() so
            # the health flag is updated. Only logged at ERROR by the
            # guard; no duplicate log here.
            raise
        except Exception as exc:
            logger.warning(
                "[keyword_retriever] Unexpected error during keyword search: %s", exc
            )
            return []

    def retrieve_with_scores(
        self, query: str, top_k: int = 20, namespaces: Optional[Set[str]] = None
    ) -> List[tuple]:
        """
        Run a BM25 keyword search and return (memory_id, bm25_score) pairs.

        BM25 scores are negative (lower = better). Useful for diagnostics.

        Args:
            query:      Search string.
            top_k:      Maximum number of results.
            namespaces: REQUIRED. Set of namespaces the caller may read.

        Returns:
            List of (memory_id: int, score: float) tuples, best first,
            filtered to the caller's authorized namespace set.

        Raises:
            ValueError: when ``namespaces`` is None or empty.
        """
        if not self._available:
            return []
        if not query or not query.strip():
            return []
        if namespaces is None:
            raise ValueError(
                "KeywordRetriever.retrieve_with_scores: namespaces is required"
            )

        ns_sql, ns_params = _build_keyword_namespace_filter(namespaces)
        fts_query = _preprocess_fts_query(query)

        # Wire Issue 27: use two-step query (FTS5 then post-filter by namespace)
        # instead of JOIN — the JOIN drove SQLite's planner to scan from the
        # namespace index before FTS5 MATCH, making it ~1000× slower.
        # Mirror the approach used in retrieve() for consistency.
        over_k = max(top_k * 50, 200)
        conn = None
        try:
            conn = open_nima_db(str(self._db_path), timeout=10.0, readonly=True)
            cursor = conn.cursor()
            cursor.execute(
                "SELECT rowid, bm25(memory_fts) AS rank "
                "FROM   memory_fts "
                "WHERE  memory_fts MATCH ? "
                "ORDER  BY rank "
                "LIMIT  ?",
                [fts_query, over_k],
            )
            fts_rows = cursor.fetchall()
            if not fts_rows:
                return []
            candidate_ids = [int(r[0]) for r in fts_rows]
            id_placeholders = ",".join("?" * len(candidate_ids))
            post_sql = (
                f"SELECT id FROM memory_nodes mn "
                f"WHERE mn.id IN ({id_placeholders}) AND mn.is_ghost = 0 AND {ns_sql}"
            )
            post_conn = open_nima_db(str(self._db_path), timeout=10.0, readonly=True)
            try:
                allowed_rows = post_conn.execute(post_sql, list(candidate_ids) + ns_params).fetchall()
            finally:
                post_conn.close()
            allowed_ids = {row[0] for row in allowed_rows}
            # Preserve BM25 rank order for allowed IDs
            return [(mid, rank) for mid, rank in [(int(r[0]), float(r[1])) for r in fts_rows] if mid in allowed_ids][:top_k]
        except Exception as exc:
            logger.warning("[keyword_retriever] retrieve_with_scores failed: %s", exc)
            return []
        finally:
            if conn:
                conn.close()
