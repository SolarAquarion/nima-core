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

import sqlite3
import logging
from pathlib import Path
from typing import List, Optional, Set

from nima_core.config import NIMA_DB_PATH
from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL

logger = logging.getLogger(__name__)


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

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(str(self._db_path), timeout=10.0)
            cursor = conn.cursor()

            # JOIN memory_nodes via rowid → mn.id so we can apply
            # the namespace filter in the same statement that does
            # the BM25 ranking. FTS5 supports this join pattern via
            # `memory_fts MATCH ?` because memory_fts is an external-
            # content table whose content_rowid points at
            # memory_nodes.id.
            sql = (
                "SELECT mf.rowid, bm25(memory_fts) AS rank "
                "FROM   memory_fts mf "
                "JOIN   memory_nodes mn ON mn.id = mf.rowid "
                "WHERE  memory_fts MATCH ? "
                f"  AND {ns_sql} "
                "ORDER  BY rank "
                "LIMIT  ?"
            )
            cursor.execute(sql, [query] + ns_params + [top_k])
            rows = cursor.fetchall()
            return [int(row[0]) for row in rows]

        except sqlite3.OperationalError as exc:
            # Table may not exist yet (fresh install) — degrade gracefully.
            logger.debug(
                "[keyword_retriever] FTS5 query failed (table may not exist): %s", exc
            )
            return []
        except Exception as exc:
            logger.warning(
                "[keyword_retriever] Unexpected error during keyword search: %s", exc
            )
            return []
        finally:
            if conn:
                conn.close()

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

        conn = None
        try:
            conn = sqlite3.connect(str(self._db_path), timeout=10.0)
            cursor = conn.cursor()
            sql = (
                "SELECT mf.rowid, bm25(memory_fts) AS rank "
                "FROM   memory_fts mf "
                "JOIN   memory_nodes mn ON mn.id = mf.rowid "
                "WHERE  memory_fts MATCH ? "
                f"  AND {ns_sql} "
                "ORDER  BY rank "
                "LIMIT  ?"
            )
            cursor.execute(sql, [query] + ns_params + [top_k])
            return [(int(row[0]), float(row[1])) for row in cursor.fetchall()]
        except Exception as exc:
            logger.warning("[keyword_retriever] retrieve_with_scores failed: %s", exc)
            return []
        finally:
            if conn:
                conn.close()
