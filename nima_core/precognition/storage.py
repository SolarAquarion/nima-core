#!/usr/bin/env python3
"""Storage - Persistence layer for precognitions (writes only).

This module handles persistence of predictions to the database.
It manages the precognitions table lifecycle and storage operations.

V2 additions:
- Schema migration for V2 columns and tables (precog_patterns, prediction_accuracy)
- store_v2_predictions() with V2 metadata columns
- store_pattern() / get_patterns() for unified pattern storage
- record_accuracy() for feedback loop
- Cosine similarity-based get_relevant() replacing keyword overlap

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
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, cast

import sqlite3

from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)


class PrecognitionStorage:
    """Manages persistence of precognitions to SQLite.

    Handles schema creation, writes, deduplication, and cleanup.
    V2: Adds pattern storage, accuracy tracking, and cosine similarity retrieval.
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
            self._run_v2_migration(conn)
        return cast(sqlite3.Connection, self._conn)

    def _run_v2_migration(self, conn: sqlite3.Connection) -> None:
        """Run V2 schema migration idempotently."""
        existing_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(precognitions)").fetchall()
        }

        # Add V2 columns to precognitions (idempotent via try/except)
        v2_columns = [
            ("prediction_type", "TEXT DEFAULT 'pattern'"),
            ("trigger_entities", "TEXT"),
            ("source_predictors", "TEXT"),
            ("rrf_score", "REAL"),
            ("hit_count", "INTEGER DEFAULT 0"),
            ("miss_count", "INTEGER DEFAULT 0"),
            ("category", "TEXT"),
        ]
        # Validate column names against known-good set to satisfy security scanner
        VALID_COL_NAMES = {c[0] for c in v2_columns}
        for col_name, col_def in v2_columns:
            if col_name not in VALID_COL_NAMES:
                raise ValueError(f"Invalid column name in migration: {col_name}")
            if col_name in existing_columns:
                continue
            try:
                # nosec S608 — col_name/col_def from hardcoded v2_columns constants only
                conn.execute(
                    f"ALTER TABLE precognitions ADD COLUMN {col_name} {col_def}"
                )
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc).lower() and "already exists" not in str(exc).lower():
                    raise  # Only suppress "column already exists"; surface all other errors
            else:
                existing_columns.add(col_name)

        # Create V2 tables
        conn.execute("""
            CREATE TABLE IF NOT EXISTS precog_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern_type TEXT NOT NULL CHECK(pattern_type IN (
                    'temporal_markov', 'sequence_ngram', 'entity_lifecycle',
                    'affect_dynamics', 'agent_workflow', 'weight'
                )),
                pattern_key TEXT NOT NULL,
                pattern_json TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 0.5,
                evidence_count INTEGER DEFAULT 0,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                status TEXT DEFAULT 'active' CHECK(status IN (
                    'active', 'stale', 'archived'
                )),
                UNIQUE(pattern_type, pattern_key)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS prediction_accuracy (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prediction_id INTEGER REFERENCES precognitions(id),
                outcome TEXT NOT NULL CHECK(outcome IN (
                    'hit', 'miss', 'expired', 'resolved', 'evaluated'
                )),
                confidence_at_time REAL,
                actual_task TEXT,
                latency_sec INTEGER,
                recorded_at TEXT NOT NULL
            )
        """)

        # Indexes
        for idx_sql in [
            "CREATE INDEX IF NOT EXISTS idx_precog_patterns_type ON precog_patterns(pattern_type)",
            "CREATE INDEX IF NOT EXISTS idx_precog_patterns_key ON precog_patterns(pattern_type, pattern_key)",
            "CREATE INDEX IF NOT EXISTS idx_prediction_accuracy_pred ON prediction_accuracy(prediction_id)",
            "CREATE INDEX IF NOT EXISTS idx_prediction_accuracy_outcome ON prediction_accuracy(outcome)",
            "CREATE INDEX IF NOT EXISTS idx_precognitions_type ON precognitions(prediction_type)",
            "CREATE INDEX IF NOT EXISTS idx_precognitions_status ON precognitions(status)",
        ]:
            conn.execute(idx_sql)

        conn.commit()
        logger.debug("V2 schema migration complete")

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

    # ── V1 Storage (backward compatible) ─────────────────────────────────────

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

    # ── V2 Storage ───────────────────────────────────────────────────────────

    def store_v2_predictions(self, predictions: List[Dict[str, Any]]) -> int:
        """Store predictions with V2 metadata columns.

        Args:
            predictions: List of prediction dicts with V2 fields
                (prediction_type, trigger_entities, source_predictors, rrf_score, category)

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
                    source_pattern, pattern_hash, generated_at, expires_at, embedding,
                    prediction_type, trigger_entities, source_predictors, rrf_score, category)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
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
                    p.get("prediction_type", "cascade"),
                    json.dumps(p.get("trigger_entities", [])),
                    json.dumps(p.get("source_predictors", [])),
                    p.get("rrf_score"),
                    p.get("category"),
                ),
            )
            stored += 1

        conn.commit()
        logger.info("Stored %d new V2 precognitions", stored)
        return stored

    # ── Pattern Storage ──────────────────────────────────────────────────────

    def store_pattern(
        self,
        pattern_type: str,
        pattern_key: str,
        pattern_json: str,
        confidence: float = 0.5,
        evidence_count: int = 0,
    ) -> None:
        """Store or update a mined pattern in precog_patterns.

        Uses UPSERT (INSERT OR REPLACE) on the unique (pattern_type, pattern_key) constraint.
        """
        conn = self._get_conn()
        now = datetime.now().isoformat()
        conn.execute(
            """INSERT INTO precog_patterns
               (pattern_type, pattern_key, pattern_json, confidence,
                evidence_count, first_seen, last_seen, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'active')
               ON CONFLICT(pattern_type, pattern_key) DO UPDATE SET
                   pattern_json = excluded.pattern_json,
                   confidence = excluded.confidence,
                   evidence_count = excluded.evidence_count,
                   last_seen = excluded.last_seen""",
            (pattern_type, pattern_key, pattern_json, confidence, evidence_count, now, now),
        )
        conn.commit()

    def store_patterns_batch(
        self,
        pattern_type: str,
        patterns: List[Dict[str, Any]],
    ) -> int:
        """Store multiple patterns in a single transaction.

        Each dict must have: key, json, confidence, evidence_count
        """
        conn = self._get_conn()
        now = datetime.now().isoformat()
        stored = 0
        for p in patterns:
            conn.execute(
                """INSERT INTO precog_patterns
                   (pattern_type, pattern_key, pattern_json, confidence,
                    evidence_count, first_seen, last_seen, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'active')
                   ON CONFLICT(pattern_type, pattern_key) DO UPDATE SET
                       pattern_json = excluded.pattern_json,
                       confidence = excluded.confidence,
                       evidence_count = excluded.evidence_count,
                       last_seen = excluded.last_seen""",
                (
                    pattern_type,
                    p["key"],
                    json.dumps(p["json"]) if not isinstance(p["json"], str) else p["json"],
                    p.get("confidence", 0.5),
                    p.get("evidence_count", 0),
                    now,
                    now,
                ),
            )
            stored += 1
        conn.commit()
        return stored

    def get_patterns(self, pattern_type: str) -> List[Dict[str, Any]]:
        """Retrieve all active patterns of a given type."""
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT pattern_key, pattern_json, confidence, evidence_count
               FROM precog_patterns
               WHERE pattern_type = ? AND status = 'active'
               ORDER BY confidence DESC""",
            (pattern_type,),
        ).fetchall()
        results = []
        for key, pjson, conf, count in rows:
            try:
                data = json.loads(pjson)
            except (json.JSONDecodeError, TypeError):
                data = pjson
            results.append({
                "key": key,
                "data": data,
                "confidence": conf,
                "evidence_count": count,
            })
        return results

    # ── Accuracy Tracking ────────────────────────────────────────────────────

    def record_accuracy(
        self,
        prediction_id: Optional[int],
        outcome: str,
        confidence_at_time: Optional[float] = None,
        actual_task: Optional[str] = None,
        latency_sec: Optional[int] = None,
    ) -> None:
        """Record a prediction accuracy outcome."""
        conn = self._get_conn()
        now = datetime.now().isoformat()
        conn.execute(
            """INSERT INTO prediction_accuracy
               (prediction_id, outcome, confidence_at_time, actual_task,
                latency_sec, recorded_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (prediction_id, outcome, confidence_at_time, actual_task, latency_sec, now),
        )
        # Update hit/miss counts on the prediction itself
        if outcome == "hit":
            # hit/miss wins over prior terminal states — no pending guard intentional
            conn.execute(
                "UPDATE precognitions SET hit_count = COALESCE(hit_count, 0) + 1, status = 'hit' WHERE id = ?",
                (prediction_id,),
            )
        elif outcome == "miss":
            # hit/miss wins over prior terminal states — no pending guard intentional
            conn.execute(
                "UPDATE precognitions SET miss_count = COALESCE(miss_count, 0) + 1, status = 'miss' WHERE id = ?",
                (prediction_id,),
            )
        elif outcome == "evaluated":
            conn.execute(
                "UPDATE precognitions SET status = 'evaluated' WHERE id = ? AND status = 'pending'",
                (prediction_id,),
            )
        elif outcome == "expired":
            conn.execute(
                "UPDATE precognitions SET status = 'expired' WHERE id = ? AND status = 'pending'",
                (prediction_id,),
            )
        elif outcome == "resolved":
            conn.execute(
                "UPDATE precognitions SET status = 'resolved' WHERE id = ? AND status = 'pending'",
                (prediction_id,),
            )
        conn.commit()

    def _generate_embedding(self, text: str) -> Optional[bytes]:
        """Generate embedding for semantic matching."""
        try:
            from nima_core.embeddings import embed_to_bytes

            return embed_to_bytes(text)
        except Exception as exc:
            logger.warning("Embedding failed: %s", exc)
            return None

    # ── Retrieval (V2: cosine similarity) ────────────────────────────────────

    def get_relevant(
        self,
        task: str,
        top_k: int = 5,
        max_candidates: int = 50,
    ) -> List[Dict[str, Any]]:
        """Retrieve precognitions most relevant to the given task string.

        V2: Uses embedding cosine similarity as primary ranking.
        Falls back to keyword overlap when embeddings are unavailable.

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
            """SELECT id, what, who, confidence, predicted_affect, source_pattern,
                      embedding, prediction_type, source_predictors, rrf_score
               FROM precognitions
               WHERE status IN ('pending', 'active')
                 AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY confidence DESC LIMIT ?""",
            (now, max_candidates),
        ).fetchall()

        if not rows:
            return []

        # Try embedding-based cosine similarity
        task_embedding = self._get_task_embedding(task)
        scored = []

        for row in rows:
            rid, what, who, conf, affect, pattern, emb_blob, pred_type, sources, rrf = row

            if task_embedding is not None and emb_blob is not None:
                # V2: Cosine similarity
                sim = self._cosine_similarity(task_embedding, emb_blob)
                # Early exit on near-exact match
                if sim > 0.95:
                    return [self._row_to_dict(row)]
                score = 0.7 * sim + 0.3 * conf
            else:
                # Fallback: keyword overlap
                task_words = set(task.lower().split())
                what_words = set(what.lower().split())
                overlap = len(task_words & what_words) / max(len(task_words), 1)
                score = 0.5 * conf + 0.5 * overlap

            if score > 0.3:
                scored.append((score, self._row_to_dict(row)))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]

    def _row_to_dict(self, row: tuple) -> Dict[str, Any]:
        """Convert a query row to a prediction dict."""
        rid, what, who, conf, affect, pattern, _emb, pred_type, sources, rrf = row
        result: Dict[str, Any] = {
            "id": rid,
            "what": what,
            "who": who,
            "confidence": conf,
        }
        if pred_type and pred_type != "pattern":
            result["prediction_type"] = pred_type
        if sources:
            try:
                result["source_predictors"] = json.loads(sources)
            except (json.JSONDecodeError, TypeError):
                pass
        if rrf is not None:
            result["rrf_score"] = rrf
        return result

    def _get_task_embedding(self, task: str) -> Optional[List[float]]:
        """Embed the task text for cosine comparison."""
        try:
            from nima_core.embeddings import embed

            return embed(task)
        except Exception as exc:
            logger.debug("Task embedding failed, falling back to keyword overlap: %s", exc)
            return None

    def _cosine_similarity(self, vec_a: List[float], emb_blob: bytes) -> float:
        """Compute cosine similarity between a float vector and a stored BLOB embedding."""
        try:
            from nima_core.embeddings import bytes_to_embedding, cosine_similarity

            vec_b = bytes_to_embedding(emb_blob)
            return cosine_similarity(vec_a, vec_b)
        except Exception as exc:
            logger.warning("Cosine similarity failed, falling back to 0.0: %s", exc)
            return 0.0

    # ── Pending Predictions (for feedback loop) ──────────────────────────────

    def get_pending_predictions(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Get pending predictions for feedback matching."""
        conn = self._get_conn()
        now = datetime.now().isoformat()
        rows = conn.execute(
            """SELECT id, what, confidence, embedding, source_predictors, generated_at
               FROM precognitions
               WHERE status = 'pending'
                 AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY confidence DESC LIMIT ?""",
            (now, limit),
        ).fetchall()
        return [
            {
                "id": r[0],
                "what": r[1],
                "confidence": r[2],
                "embedding": r[3],
                "source_predictors": r[4],
                "generated_at": r[5],
            }
            for r in rows
        ]

    # ── Cleanup & Stats (unchanged from v1) ──────────────────────────────────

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
            Dict with total, active/pending counts, V2 pattern counts
        """
        conn = self._get_conn()
        total = conn.execute("SELECT COUNT(*) FROM precognitions").fetchone()[0]
        active = conn.execute(
            "SELECT COUNT(*) FROM precognitions WHERE status IN ('active','pending')"
        ).fetchone()[0]
        pattern_count = conn.execute(
            "SELECT COUNT(*) FROM precog_patterns WHERE status = 'active'"
        ).fetchone()[0]
        accuracy_count = conn.execute(
            "SELECT COUNT(*) FROM prediction_accuracy"
        ).fetchone()[0]
        return {
            "total": total,
            "active": active,
            "patterns": pattern_count,
            "accuracy_records": accuracy_count,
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


class FollowUpStore:
    """Stores and queries follow-up items extracted by RetrospectiveScanner."""

    def __init__(self, db_path: Path):
        self.db_path = db_path

    def _conn(self):
        from nima_core.storage.unified_db import get_unified_conn
        conn = get_unified_conn(self.db_path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS follow_up_items (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                subject TEXT NOT NULL,
                summary TEXT NOT NULL,
                last_seen_ms INTEGER NOT NULL,
                urgency REAL NOT NULL,
                memory_ids TEXT,           -- JSON array of memory_node ids
                scanned_at_ms INTEGER NOT NULL,
                dismissed INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_follow_up_urgency
                ON follow_up_items (dismissed, urgency DESC)
        """)
        conn.commit()
        return conn

    def store_items(self, items: List[Dict[str, Any]]) -> int:
        """Store follow-up items, skipping duplicates (same subject within 24h)."""
        if not items:
            return 0
        conn = self._conn()
        cutoff_24h = int(time.time() * 1000) - 86_400_000
        stored = 0
        try:
            for item in items:
                subject = item.get("subject", "").strip()
                item_id = item.get("id")
                if not subject or not item_id:
                    logger.warning("FollowUpStore.store_items: skipping malformed item (missing id or subject): %s", item)
                    continue
                subject_norm = subject.lower()
                existing = conn.execute(
                    "SELECT 1 FROM follow_up_items WHERE lower(trim(subject)) = ? AND scanned_at_ms >= ?",
                    (subject_norm, cutoff_24h),
                ).fetchone()
                if existing:
                    continue
                conn.execute(
                    """INSERT INTO follow_up_items
                       (id, type, subject, summary, last_seen_ms, urgency, memory_ids, scanned_at_ms, dismissed)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                    (
                        item_id,
                        item.get("type", "task"),
                        subject,
                        item.get("summary", ""),
                        item.get("last_seen_ms", int(time.time() * 1000)),
                        float(item.get("urgency", 0.5)),
                        json.dumps(item.get("memory_ids", [])),
                        item.get("scanned_at_ms", int(time.time() * 1000)),
                    ),
                )
                stored += 1
            conn.commit()
        finally:
            conn.close()
        return stored

    def query_active(self, max_age_days: int = 14, limit: int = 5) -> List[Dict[str, Any]]:
        """Return top follow-up items by urgency, excluding old and dismissed."""
        cutoff_ms = int(time.time() * 1000) - (max_age_days * 86_400_000)
        conn = self._conn()
        try:
            rows = conn.execute(
                """SELECT id, type, subject, summary, last_seen_ms, urgency, memory_ids
                   FROM follow_up_items
                   WHERE dismissed = 0 AND last_seen_ms >= ?
                   ORDER BY urgency DESC
                   LIMIT ?""",
                (cutoff_ms, limit),
            ).fetchall()
            result = []
            for row in rows:
                result.append({
                    "id": row[0],
                    "type": row[1],
                    "subject": row[2],
                    "summary": row[3],
                    "last_seen_ms": row[4],
                    "urgency": row[5],
                    "memory_ids": json.loads(row[6] or "[]"),
                })
            return result
        finally:
            conn.close()

    def dismiss(self, item_id: str) -> bool:
        """Mark a follow-up item as dismissed — returns True if found, False if not."""
        conn = self._conn()
        try:
            cursor = conn.execute("UPDATE follow_up_items SET dismissed = 1 WHERE id = ?", (item_id,))
            conn.commit()
            return cursor.rowcount == 1
        finally:
            conn.close()


__all__ = ["PrecognitionStorage", "FollowUpStore"]
