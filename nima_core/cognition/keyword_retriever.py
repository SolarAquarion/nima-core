#!/usr/bin/env python3
"""
Keyword Retriever
=================
BM25 full-text search via SQLite FTS5 for NIMA 2.0 RRF retrieval.

Queries the NIMA unified SQLite (memory_fts table) and returns
a ranked list of memory IDs suitable for RRF fusion.

NIMA 2.0: Uses unified nima.db with native FTS5 (memory_fts table)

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
from typing import List, Optional

from nima_core.config import NIMA_DB_PATH

logger = logging.getLogger(__name__)

# NIMA 2.0: Unified database with FTS5 extension
_DEFAULT_FTS_DB = NIMA_DB_PATH


class KeywordRetriever:
    """
    BM25 keyword retriever over SQLite FTS5.

    Returns an ordered list of memory IDs (lowest BM25 rank = best match first),
    suitable for RRF fusion alongside vector and graph results.

    NIMA 2.0: Uses memory_fts table in unified nima.db (FTS5 extension).
    Each row has a `rowid` that maps to memory_nodes.id via external content.
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        """
        Args:
            db_path: Path to the SQLite FTS5 database.
                     Defaults to ~/.openclaw/memory/main.sqlite.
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

    def retrieve(self, query: str, top_k: int = 20) -> List[int]:
        """
        Run a BM25 keyword search and return ranked memory IDs.

        Args:
            query:  Natural-language or keyword search string.
            top_k:  Maximum number of results to return.

        Returns:
            List of integer memory IDs ordered from most to least relevant.
            Empty list if the database is unavailable or the query fails.
        """
        if not self._available:
            return []
        if not query or not query.strip():
            return []

        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(str(self._db_path), timeout=10.0)
            cursor = conn.cursor()

            # BM25 rank is negative — ORDER BY rank (ascending) = best first.
            cursor.execute(
                """
                SELECT rowid, bm25(memory_fts) AS rank
                FROM   memory_fts
                WHERE  memory_fts MATCH ?
                ORDER  BY rank
                LIMIT  ?
                """,
                (query, top_k),
            )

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

    def retrieve_with_scores(self, query: str, top_k: int = 20) -> List[tuple]:
        """
        Run a BM25 keyword search and return (memory_id, bm25_score) pairs.

        BM25 scores are negative (lower = better).  Useful for diagnostics.

        Args:
            query:  Search string.
            top_k:  Maximum number of results.

        Returns:
            List of (memory_id: int, score: float) tuples, best first.
        """
        if not self._available:
            return []
        if not query or not query.strip():
            return []

        conn = None
        try:
            conn = sqlite3.connect(str(self._db_path), timeout=10.0)
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT rowid, bm25(memory_fts) AS rank
                FROM   memory_fts
                WHERE  memory_fts MATCH ?
                ORDER  BY rank
                LIMIT  ?
                """,
                (query, top_k),
            )
            return [(int(row[0]), float(row[1])) for row in cursor.fetchall()]
        except Exception as exc:
            logger.warning("[keyword_retriever] retrieve_with_scores failed: %s", exc)
            return []
        finally:
            if conn:
                conn.close()
