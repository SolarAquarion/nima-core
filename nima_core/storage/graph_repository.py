#!/usr/bin/env python3
"""Graph Repository - Core graph persistence with atomic operations.

Extracted from memory_graph.py to separate concerns:
- Schema/bootstrap
- Atomic upsert operations
- Transaction management
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("nima.graph_repository")

DB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DB_PATH = os.path.join(DB_DIR, "memory_graph.db")


def _now_iso() -> str:
    return datetime.now().isoformat()


class GraphRepository:
    """Pure graph persistence layer with atomic operations."""

    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        """Create connection with proper settings."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_db(self) -> None:
        """Initialize schema with idempotent DDL."""
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL,
                    mention_count INTEGER DEFAULT 1,
                    first_seen TEXT,
                    last_seen TEXT,
                    attributes_json TEXT,
                    extraction_method TEXT DEFAULT 'keyword',
                    UNIQUE(name, type)
                );

                CREATE TABLE IF NOT EXISTS edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id INTEGER NOT NULL,
                    target_id INTEGER NOT NULL,
                    relationship TEXT NOT NULL,
                    weight REAL DEFAULT 1.0,
                    fact TEXT,
                    directed INTEGER DEFAULT 0,
                    ner_source INTEGER DEFAULT 0,
                    timestamp TEXT,
                    FOREIGN KEY (source_id) REFERENCES entities(id),
                    FOREIGN KEY (target_id) REFERENCES entities(id),
                    UNIQUE(source_id, target_id, relationship)
                );

                CREATE TABLE IF NOT EXISTS memory_entities (
                    memory_id INTEGER NOT NULL,
                    entity_id INTEGER NOT NULL,
                    role TEXT,
                    enriched_at TEXT DEFAULT NULL,
                    FOREIGN KEY (entity_id) REFERENCES entities(id),
                    UNIQUE(memory_id, entity_id, role)
                );

                CREATE TABLE IF NOT EXISTS ner_extraction_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id INTEGER,
                    text_hash TEXT,
                    entities_found INTEGER DEFAULT 0,
                    relations_found INTEGER DEFAULT 0,
                    model_used TEXT,
                    latency_ms INTEGER,
                    timestamp TEXT,
                    attempted_at TEXT,
                    status TEXT,
                    error TEXT,
                    entities_added INTEGER,
                    relations_added INTEGER
                );

                CREATE TABLE IF NOT EXISTS entity_processing_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotent_key TEXT UNIQUE NOT NULL,
                    entity_id INTEGER NOT NULL,
                    processed_at TEXT NOT NULL,
                    FOREIGN KEY (entity_id) REFERENCES entities(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_entity_name ON entities(name);
                CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
                CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
                CREATE INDEX IF NOT EXISTS idx_mem_entity ON memory_entities(memory_id);
                CREATE INDEX IF NOT EXISTS idx_ner_log_timestamp ON ner_extraction_log(timestamp);
                CREATE INDEX IF NOT EXISTS idx_ner_log_memory_id ON ner_extraction_log(memory_id);
                CREATE INDEX IF NOT EXISTS idx_edges_ner_source ON edges(ner_source);
                CREATE INDEX IF NOT EXISTS idx_entity_processing_key ON entity_processing_log(idempotent_key);
                """
            )
            conn.commit()

    # -------------------------------------------------------------------------
    # Atomic Entity Operations
    # -------------------------------------------------------------------------

    def upsert_entity(
        self,
        name: str,
        entity_type: str,
        extraction_method: str = "keyword",
        attributes: Optional[Dict[str, Any]] = None,
        idempotent_key: Optional[str] = None,
    ) -> Tuple[int, bool]:
        """Atomic UPSERT with idempotency guard.

        Args:
            name: Entity name
            entity_type: Entity type (will be normalized)
            extraction_method: How the entity was found
            attributes: Optional JSON-serializable attributes
            idempotent_key: Optional (memory_id, entity_id, source) for dedupe

        Returns:
            (entity_id, is_new) tuple
        """
        name_lower = name.lower().strip()
        entity_type = self._normalize_entity_type(entity_type)

        if not name_lower:
            return -1, False

        with self._connect() as conn:
            # Check idempotency if key provided
            if idempotent_key:
                existing = conn.execute(
                    "SELECT entity_id FROM entity_processing_log WHERE idempotent_key = ?",
                    (idempotent_key,),
                ).fetchone()
                if existing:
                    return existing[0], False

            now = _now_iso()

            # Try atomic INSERT OR REPLACE
            cursor = conn.execute(
                """
                INSERT INTO entities (name, type, mention_count, first_seen, last_seen,
                                    attributes_json, extraction_method)
                VALUES (?, ?, 1, ?, ?, ?, ?)
                ON CONFLICT(name, type) DO UPDATE SET
                    mention_count = mention_count + 1,
                    last_seen = excluded.last_seen,
                    attributes_json = COALESCE(excluded.attributes_json, entities.attributes_json),
                    extraction_method = COALESCE(excluded.extraction_method, entities.extraction_method)
                RETURNING id
                """,
                (
                    name_lower,
                    entity_type,
                    now,
                    now,
                    json.dumps(attributes) if attributes else None,
                    extraction_method,
                ),
            )
            entity_id = cursor.fetchone()[0]

            # Log idempotency key if provided
            if idempotent_key:
                conn.execute(
                    "INSERT OR IGNORE INTO entity_processing_log (idempotent_key, entity_id, processed_at) VALUES (?, ?, ?)",
                    (idempotent_key, entity_id, now),
                )

            conn.commit()
            return entity_id, True

    def _normalize_entity_type(self, entity_type: str) -> str:
        """Canonical type normalization."""
        type_map = {
            "person": "person",
            "Person": "person",
            "people": "person",
            "topic": "topic",
            "Topic": "topic",
            "project": "topic",
            "Project": "topic",
            "emotion": "emotion",
            "Emotion": "emotion",
            "feeling": "emotion",
        }
        return type_map.get(entity_type, entity_type.lower())

    # -------------------------------------------------------------------------
    # Atomic Edge Operations
    # -------------------------------------------------------------------------

    def upsert_edge(
        self,
        source_id: int,
        target_id: int,
        relationship: str,
        fact: Optional[str] = None,
        directed: bool = False,
        ner_source: bool = False,
    ) -> bool:
        """Atomic edge UPSERT with idempotent weight increment."""
        if source_id <= 0 or target_id <= 0:
            return False

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO edges (source_id, target_id, relationship, weight, fact, directed, ner_source, timestamp)
                VALUES (?, ?, ?, 1.0, ?, ?, ?, ?)
                ON CONFLICT(source_id, target_id, relationship) DO UPDATE SET
                    weight = edges.weight + 1.0,
                    timestamp = excluded.timestamp
                """,
                (
                    source_id,
                    target_id,
                    relationship,
                    fact,
                    1 if directed else 0,
                    1 if ner_source else 0,
                    _now_iso(),
                ),
            )
            conn.commit()
            return True

    # -------------------------------------------------------------------------
    # Memory-Entity Link Operations
    # -------------------------------------------------------------------------

    def link_memory_to_entity(
        self,
        memory_id: int,
        entity_id: int,
        role: str,
    ) -> bool:
        """Idempotent memory-entity link."""
        if entity_id <= 0:
            return False

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO memory_entities (memory_id, entity_id, role, enriched_at)
                VALUES (?, ?, ?, NULL)
                """,
                (memory_id, entity_id, role.lower()),
            )
            conn.commit()
            return True

    def mark_enriched(self, memory_id: int, entity_id: int) -> bool:
        """Mark a specific memory-entity link as enriched."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE memory_entities
                SET enriched_at = ?
                WHERE memory_id = ? AND entity_id = ? AND enriched_at IS NULL
                """,
                (_now_iso(), memory_id, entity_id),
            )
            conn.commit()
            return conn.total_changes > 0

    # -------------------------------------------------------------------------
    # Audit Logging (Write AFTER Success)
    # -------------------------------------------------------------------------

    def log_extraction(
        self,
        memory_id: int,
        text_hash: str,
        entities_found: int,
        relations_found: int,
        model_used: str,
        latency_ms: int,
        status: str = "success",
        error: Optional[str] = None,
        entities_added: int = 0,
        relations_added: int = 0,
    ) -> None:
        """Log extraction attempt. Call AFTER successful writes."""
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ner_extraction_log
                (memory_id, text_hash, entities_found, relations_found, model_used,
                 latency_ms, timestamp, attempted_at, status, error, entities_added, relations_added)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    text_hash,
                    entities_found,
                    relations_found,
                    model_used,
                    latency_ms,
                    now,
                    now,
                    status,
                    error,
                    entities_added,
                    relations_added,
                ),
            )
            conn.commit()

    # -------------------------------------------------------------------------
    # Query Operations
    # -------------------------------------------------------------------------

    def get_entity(
        self, name: str, entity_type: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Get entity by name and optional type."""
        name_lower = name.lower().strip()

        with self._connect() as conn:
            if entity_type:
                row = conn.execute(
                    "SELECT * FROM entities WHERE name = ? AND type = ? LIMIT 1",
                    (name_lower, self._normalize_entity_type(entity_type)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM entities WHERE name = ? LIMIT 1",
                    (name_lower,),
                ).fetchone()

            if row:
                return dict(row)
            return None

    def get_connected_entities(
        self, entity_name: str, limit: int = 15
    ) -> List[Dict[str, Any]]:
        """Get entities connected to given entity."""
        entity = self.get_entity(entity_name)
        if not entity:
            return []

        entity_id = entity["id"]

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*, edges.relationship, edges.weight, edges.fact
                FROM edges
                JOIN entities e ON (
                    edges.source_id = e.id AND edges.target_id = ?
                    OR edges.target_id = e.id AND edges.source_id = ?
                )
                WHERE edges.source_id = ? OR edges.target_id = ?
                ORDER BY edges.weight DESC, edges.timestamp DESC
                LIMIT ?
                """,
                (entity_id, entity_id, entity_id, entity_id, limit),
            ).fetchall()

            return [dict(row) for row in rows]

    def get_unenriched_memory_entities(self, limit: int = 50) -> List[Tuple[int, int]]:
        """Get (memory_id, entity_id) pairs needing enrichment."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT memory_id, entity_id
                FROM memory_entities
                WHERE enriched_at IS NULL
                ORDER BY memory_id
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [(int(row[0]), int(row[1])) for row in rows]

    def get_stats(self) -> Dict[str, int]:
        """Get graph statistics."""
        with self._connect() as conn:
            entities = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            edges = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            memories = conn.execute(
                "SELECT COUNT(DISTINCT memory_id) FROM memory_entities"
            ).fetchone()[0]
            return {
                "entities": entities,
                "edges": edges,
                "memories_linked": memories,
            }

    def clear_graph(self) -> None:
        """Clear all graph data (for rebuilds)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM edges")
            conn.execute("DELETE FROM memory_entities")
            conn.execute("DELETE FROM entities")
            conn.execute("DELETE FROM ner_extraction_log")
            conn.commit()
