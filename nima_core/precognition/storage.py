#!/usr/bin/env python3
"""Storage - Persistence layer for precognitions (writes only).

This module handles persistence of predictions to the database.
It manages the precognitions table lifecycle and storage operations.

Usage:
    from nima_core.precognition.storage import PrecognitionStorage

    storage = PrecognitionStorage(db_path="~/.nima/memory/nima.db")
    stored_count = storage.store_predictions(predictions)
    expired_count = storage.cleanup_expired()
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, cast

import sqlite3

from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)


class PrecognitionStorage:
    """Manages persistence of precognitions to SQLite.

    Handles schema creation, writes, deduplication, and cleanup.
    """

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None

    def _get_conn(self) -> sqlite3.Connection:
        """Lazily initialise the precognitions SQLite connection."""
        if self._conn is None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = cast(sqlite3.Connection, get_unified_conn(self.db_path))
            self._conn = conn
            conn.execute("""
                CREATE TABLE IF NOT EXISTS precognitions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    what TEXT NOT NULL,
                    who TEXT,
                    when_predicted TEXT,
                    confidence REAL DEFAULT 0.5,
                    predicted_affect TEXT,
                    source_pattern TEXT,
                    pattern_hash TEXT,
                    status TEXT DEFAULT 'pending',
                    matched_memory_id INTEGER,
                    similarity_score REAL,
                    generated_at TEXT,
                    expires_at TEXT,
                    embedding BLOB
                )
            """)
            conn.commit()
        return cast(sqlite3.Connection, self._conn)

    def close(self) -> None:
        """Close the database connection."""
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception as e:
                logger.warning("Failed to close storage connection: %s", e)
            finally:
                self._conn = None

    def __enter__(self) -> "PrecognitionStorage":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def store_predictions(self, predictions: List[Dict[str, Any]]) -> int:
        """Store predictions in SQLite, deduplicating by content hash.

        Args:
            predictions: List of prediction dicts to store

        Returns:
            Number of predictions actually stored (after deduplication)
        """
        conn = self._get_conn()
        stored = 0
        now = datetime.now().isoformat()
        expires = (datetime.now() + timedelta(days=7)).isoformat()

        for p in predictions:
            what = str(p.get("what", ""))
            if not what:
                continue

            h = hashlib.sha256(what.encode()).hexdigest()[:16]
            exists = conn.execute(
                "SELECT id FROM precognitions WHERE pattern_hash = ?", (h,)
            ).fetchone()
            if exists:
                continue

            emb = self._generate_embedding(what)
            conn.execute(
                """INSERT INTO precognitions
                   (what, who, when_predicted, confidence, predicted_affect,
                    source_pattern, pattern_hash, generated_at, expires_at, embedding)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    what,
                    p.get("who"),
                    p.get("when_predicted"),
                    float(p.get("confidence", 0.5)),
                    json.dumps(p.get("predicted_affect", {})),
                    p.get("source_pattern", ""),
                    h,
                    now,
                    expires,
                    emb,
                ),
            )
            stored += 1

        conn.commit()
        logger.info("Stored %d new precognitions", stored)
        return stored

    def _generate_embedding(self, text: str) -> Optional[bytes]:
        """Generate embedding for semantic matching."""
        try:
            from nima_core.embeddings import embed_to_bytes

            return embed_to_bytes(text)
        except Exception as exc:
            logger.warning("Embedding failed: %s", exc)
            return None

    def get_relevant(
        self,
        task: str,
        top_k: int = 3,
        max_candidates: int = 20,
    ) -> List[Dict[str, Any]]:
        """Retrieve precognitions most relevant to the given task string.

        Uses simple word overlap scoring for relevance.

        Args:
            task: The task/prompt to find relevant predictions for
            top_k: Maximum number of predictions to return
            max_candidates: Maximum candidates to consider from DB

        Returns:
            List of relevant prediction dicts
        """
        conn = self._get_conn()
        now = datetime.now().isoformat()
        rows = conn.execute(
            """SELECT id, what, who, confidence, predicted_affect, source_pattern
               FROM precognitions
               WHERE status = 'pending' AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY confidence DESC LIMIT ?""",
            (now, max_candidates),
        ).fetchall()

        if not rows:
            return []

        task_words = set(task.lower().split())
        scored = []
        for row in rows:
            rid, what, who, conf, affect, pattern = row
            what_words = set(what.lower().split())
            overlap = len(task_words & what_words) / max(len(task_words), 1)
            score = 0.5 * conf + 0.5 * overlap
            scored.append(
                (score, {"id": rid, "what": what, "who": who, "confidence": conf})
            )

        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]

    def cleanup_expired(self) -> int:
        """Mark expired predictions as expired.

        Returns:
            Number of predictions marked expired
        """
        conn = self._get_conn()
        now = datetime.now().isoformat()
        c = conn.execute(
            "UPDATE precognitions SET status = 'expired'"
            " WHERE expires_at < ? AND status = 'pending'",
            (now,),
        )
        conn.commit()
        return c.rowcount

    def get_stats(self) -> Dict[str, Any]:
        """Get storage statistics.

        Returns:
            Dict with total, active/pending counts
        """
        conn = self._get_conn()
        total = conn.execute("SELECT COUNT(*) FROM precognitions").fetchone()[0]
        active = conn.execute(
            "SELECT COUNT(*) FROM precognitions WHERE status IN ('active','pending')"
        ).fetchone()[0]
        return {
            "total": total,
            "active": active,
        }

    def get_recent(self, limit: int = 5) -> List[Dict[str, Any]]:
        """Get most recent precognitions.

        Args:
            limit: Maximum number to return

        Returns:
            List of recent prediction dicts
        """
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT what, confidence, status FROM precognitions ORDER BY rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{"what": r[0], "confidence": r[1], "status": r[2]} for r in rows]


__all__ = ["PrecognitionStorage"]
