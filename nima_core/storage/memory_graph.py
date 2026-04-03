#!/usr/bin/env python3
"""
Memory Knowledge Graph
======================
SQLite-based graph connecting memories through entities and relationships.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import queue
import sqlite3
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from nima_core.cognition.knowledge_miner import KnowledgeMiner
from nima_core.cognition.ontology import NIMA_ONTOLOGY
from nima_core.llm_adapter import NIMALLMAdapter

# New refactored modules
try:
    from nima_core.storage.graph_repository import GraphRepository
    from nima_core.storage.batch_rebuild import BatchGraphRebuilder
    from nima_core.storage.graph_constants import (
        KNOWN_PEOPLE,
        KNOWN_TOPICS,
        EMOTION_WORDS,
    )
except ImportError:
    from .graph_repository import GraphRepository
    from .batch_rebuild import BatchGraphRebuilder
    from .graph_constants import KNOWN_PEOPLE, KNOWN_TOPICS, EMOTION_WORDS

try:
    from nima_core.storage.migration_manager import run_all_migrations
except ImportError:  # pragma: no cover
    from .migration_manager import run_all_migrations

try:
    from nima_core.storage import unified_db  # noqa: F401

    HAS_UNIFIED_DB = True
except ImportError:
    HAS_UNIFIED_DB = False

DB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DB_PATH = os.path.join(DB_DIR, "memory_graph.db")
logger = logging.getLogger("nima.memory_graph")


def _now_iso() -> str:
    return datetime.now().isoformat()


class NEREnrichmentWorker:
    """Background worker that enriches submitted memories via the NER pipeline."""

    def __init__(self, graph: "MemoryGraph", enabled: bool = False):
        self.graph = graph
        self.enabled = enabled
        self._queue: "queue.Queue[tuple[int, str]]" = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        if enabled:
            self._thread = threading.Thread(
                target=self._run,
                name="nima-ner-enrichment",
                daemon=True,
            )
            self._thread.start()

    def submit(self, memory_id: int, text: str) -> None:
        if not self.enabled or not text.strip():
            return
        self._queue.put((memory_id, text))

    def _run(self) -> None:
        extractor = self.graph.ner_extractor or KnowledgeMiner(
            llm_client=NIMALLMAdapter()
        )
        use_unified = os.environ.get("NIMA_USE_UNIFIED_DB_NER", "1") == "1"
        while not self._stop.is_set():
            try:
                memory_id, text = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue

            started = time.perf_counter()
            try:
                result = extractor.extract(text, NIMA_ONTOLOGY)
                latency_ms = int((time.perf_counter() - started) * 1000)
                # Only log to legacy table when NOT using unified path
                # When unified path is enabled, store_knowledge_extraction handles logging
                if not use_unified:
                    self.graph._log_ner_extraction(memory_id, text, result, latency_ms)
                # Pass source text and latency for accurate audit logging
                result["_source_text"] = text
                self.graph.apply_ner_enrichment(
                    memory_id, result, extraction_latency_ms=latency_ms
                )
            except Exception as exc:  # pragma: no cover
                logger.warning(
                    "NER enrichment failed for memory %s: %s", memory_id, exc
                )
            finally:
                self._queue.task_done()


class MemoryGraph:
    """SQLite-backed knowledge graph for memory connections."""

    def __init__(
        self,
        db_path: str = DB_PATH,
        ner_extractor: Optional[KnowledgeMiner] = None,
    ):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self.ner_extractor = ner_extractor
        self._repo = GraphRepository(db_path)
        self._init_db()
        self._run_migrations()
        self._ner_enrichment_worker: Optional[NEREnrichmentWorker] = None
        if os.environ.get("NER_ENABLED") == "1":
            self._ner_enrichment_worker = NEREnrichmentWorker(self, enabled=True)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _run_migrations(self) -> None:
        try:
            run_all_migrations(self.db_path)
        except Exception as exc:
            logger.warning("Migration warning for %s: %s", self.db_path, exc)

    def _ensure_column(
        self,
        conn: sqlite3.Connection,
        table_name: str,
        column_name: str,
        definition: str,
    ) -> None:
        columns = {
            row[1]
            for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        }
        if column_name not in columns:
            conn.execute(
                f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}"
            )

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL,
                    mention_count INTEGER DEFAULT 0,
                    first_seen TEXT,
                    last_seen TEXT,
                    attributes_json TEXT DEFAULT NULL,
                    extraction_method TEXT DEFAULT 'keyword',
                    UNIQUE(name, type)
                );

                CREATE TABLE IF NOT EXISTS edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id INTEGER NOT NULL,
                    target_id INTEGER NOT NULL,
                    weight INTEGER DEFAULT 1,
                    relationship TEXT,
                    ner_source BOOLEAN DEFAULT 0,
                    fact TEXT DEFAULT NULL,
                    directed BOOLEAN DEFAULT 0,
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

                CREATE INDEX IF NOT EXISTS idx_entity_name ON entities(name);
                CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
                CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
                CREATE INDEX IF NOT EXISTS idx_mem_entity ON memory_entities(memory_id);
                CREATE INDEX IF NOT EXISTS idx_ner_log_timestamp ON ner_extraction_log(timestamp);
                CREATE INDEX IF NOT EXISTS idx_ner_log_memory_id ON ner_extraction_log(memory_id);
                CREATE INDEX IF NOT EXISTS idx_edges_ner_source ON edges(ner_source);
                """
            )

            self._ensure_column(
                conn, "entities", "attributes_json", "TEXT DEFAULT NULL"
            )
            self._ensure_column(
                conn, "entities", "extraction_method", "TEXT DEFAULT 'keyword'"
            )
            self._ensure_column(conn, "edges", "ner_source", "BOOLEAN DEFAULT 0")
            self._ensure_column(conn, "edges", "fact", "TEXT DEFAULT NULL")
            self._ensure_column(conn, "edges", "directed", "BOOLEAN DEFAULT 0")
            self._ensure_column(
                conn, "memory_entities", "enriched_at", "TEXT DEFAULT NULL"
            )
            self._ensure_column(conn, "ner_extraction_log", "text_hash", "TEXT")
            self._ensure_column(
                conn, "ner_extraction_log", "entities_found", "INTEGER DEFAULT 0"
            )
            self._ensure_column(
                conn, "ner_extraction_log", "relations_found", "INTEGER DEFAULT 0"
            )
            self._ensure_column(conn, "ner_extraction_log", "model_used", "TEXT")
            self._ensure_column(conn, "ner_extraction_log", "latency_ms", "INTEGER")
            self._ensure_column(conn, "ner_extraction_log", "timestamp", "TEXT")
            self._ensure_column(conn, "ner_extraction_log", "attempted_at", "TEXT")
            self._ensure_column(conn, "ner_extraction_log", "status", "TEXT")
            self._ensure_column(conn, "ner_extraction_log", "error", "TEXT")
            self._ensure_column(conn, "ner_extraction_log", "entities_added", "INTEGER")
            self._ensure_column(
                conn, "ner_extraction_log", "relations_added", "INTEGER"
            )
            conn.commit()

    def _get_or_create_entity(
        self,
        conn: sqlite3.Connection,
        name: str,
        entity_type: str,
        timestamp: Optional[str] = None,
        extraction_method: str = "keyword",
        attributes: Optional[Dict[str, Any]] = None,
    ) -> int:
        name_lower = name.lower().strip()
        if not name_lower:
            return -1

        now = timestamp or _now_iso()
        row = conn.execute(
            "SELECT id FROM entities WHERE name = ? AND type = ? ORDER BY id LIMIT 1",
            (name_lower, entity_type),
        ).fetchone()
        if row:
            conn.execute(
                """
                UPDATE entities
                SET mention_count = mention_count + 1,
                    last_seen = ?,
                    attributes_json = COALESCE(?, attributes_json),
                    extraction_method = COALESCE(?, extraction_method)
                WHERE id = ? AND type = ?
                """,
                (
                    now,
                    json.dumps(attributes) if attributes else None,
                    extraction_method,
                    row[0],
                    entity_type,
                ),
            )
            return int(row[0])

        cursor = conn.execute(
            """
            INSERT INTO entities
            (name, type, mention_count, first_seen, last_seen, attributes_json, extraction_method)
            VALUES (?, ?, 1, ?, ?, ?, ?)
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
        return int(cursor.lastrowid)

    def _add_edge(
        self,
        conn: sqlite3.Connection,
        source_id: int,
        target_id: int,
        relationship: str = "co_occurrence",
        *,
        ner_source: Any = 0,
        fact: Optional[str] = None,
        directed: int = 0,
    ) -> None:
        if source_id < 0 or target_id < 0 or source_id == target_id:
            return

        edge_source_id = source_id
        edge_target_id = target_id
        if not directed and edge_source_id > edge_target_id:
            edge_source_id, edge_target_id = edge_target_id, edge_source_id

        existing = conn.execute(
            """
            SELECT id, weight FROM edges
            WHERE source_id = ? AND target_id = ? AND relationship = ?
            """,
            (edge_source_id, edge_target_id, relationship),
        ).fetchone()

        if existing:
            conn.execute(
                """
                UPDATE edges
                SET weight = weight + 1,
                    ner_source = ?,
                    fact = COALESCE(?, fact),
                    directed = ?
                WHERE id = ?
                """,
                (ner_source, fact, directed, existing[0]),
            )
            return

        conn.execute(
            """
            INSERT INTO edges
            (source_id, target_id, weight, relationship, ner_source, fact, directed)
            VALUES (?, ?, 1, ?, ?, ?, ?)
            """,
            (
                edge_source_id,
                edge_target_id,
                relationship,
                ner_source,
                fact,
                directed,
            ),
        )

    def _upsert_memory_entity_link(
        self,
        conn: sqlite3.Connection,
        memory_id: int,
        entity_id: int,
        role: str,
    ) -> None:
        conn.execute(
            """
            INSERT OR IGNORE INTO memory_entities (memory_id, entity_id, role, enriched_at)
            VALUES (?, ?, ?, NULL)
            """,
            (memory_id, entity_id, role),
        )

    def _log_ner_extraction(
        self,
        memory_id: int,
        text: str,
        result: Dict[str, Any],
        latency_ms: int = 0,
        source_type: str = "episodic",
    ) -> None:
        entities = result.get("entities", [])
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ner_extraction_log
                (
                    memory_id, text_hash, entities_found, relations_found, model_used,
                    latency_ms, timestamp, attempted_at, status, entities_added, relations_added,
                    confidence_avg, person_count, org_count, location_count, source_type
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    hashlib.sha256(text.encode()).hexdigest()[:16],
                    len(entities),
                    len(result.get("relations", [])),
                    "nima-ner",
                    latency_ms,
                    _now_iso(),
                    _now_iso(),
                    "success",
                    len(entities),
                    len(result.get("relations", [])),
                    1.0,
                    sum(1 for e in entities if e.get("type") == "Person"),
                    sum(1 for e in entities if e.get("type") == "Organization"),
                    sum(1 for e in entities if e.get("type") == "Location"),
                    source_type,
                ),
            )
            conn.commit()

    def extract_entities(self, text: str) -> Dict[str, Set[str]]:
        entities = {"person": set(), "topic": set(), "emotion": set()}
        text_lower = text.lower()

        for person in KNOWN_PEOPLE:
            if person in text_lower:
                entities["person"].add(person)

        for topic in KNOWN_TOPICS:
            if topic in text_lower:
                entities["topic"].add(topic)

        for word, emotion in EMOTION_WORDS.items():
            if word in text_lower:
                entities["emotion"].add(emotion)

        return entities

    def _normalize_llm_entity_type(self, entity_type: str) -> str:
        kind = entity_type.strip().lower()
        if kind in {"person", "agent"}:
            return "person"
        if kind in {"organization", "org"}:
            return "organization"
        if kind in {"location", "place"}:
            return "location"
        if kind in {"project", "concept"}:
            return "topic"
        if kind in {"emotion"}:
            return "emotion"
        if kind in {"event"}:
            return "event"
        return kind or "topic"

    def _coerce_ner_result(self, result: Any) -> Dict[str, List[Dict[str, Any]]]:
        if isinstance(result, dict):
            entities = result.get("entities", [])
            relations = result.get("relations", [])
        else:
            entities = getattr(result, "entities", [])
            relations = getattr(result, "relations", [])

        clean_entities = []
        for entity in entities:
            if isinstance(entity, dict):
                clean_entities.append(entity)
                continue
            clean_entities.append(
                {
                    "name": getattr(entity, "name", ""),
                    "type": getattr(entity, "entity_type", getattr(entity, "type", "")),
                    "attributes": getattr(entity, "attributes", {}),
                }
            )

        clean_relations = []
        for relation in relations:
            if isinstance(relation, dict):
                clean_relations.append(relation)
                continue
            clean_relations.append(
                {
                    "source": getattr(relation, "source", ""),
                    "target": getattr(relation, "target", ""),
                    "type": getattr(
                        relation, "relation_type", getattr(relation, "type", "")
                    ),
                    "fact": getattr(relation, "fact", ""),
                }
            )

        return {"entities": clean_entities, "relations": clean_relations}

    def build_from_memories(self, memories: List[Dict[str, Any]]) -> Dict[str, int]:
        """Build graph from memories using refactored BatchGraphRebuilder."""
        rebuilder = BatchGraphRebuilder(repository=self._repo)

        def extraction_callback(content: str, source: str) -> Optional[Dict[str, Any]]:
            if self.ner_extractor is None:
                return None
            try:
                raw_result = self.ner_extractor.extract(content, NIMA_ONTOLOGY)
                return self._coerce_ner_result(raw_result)
            except Exception as exc:
                logger.warning("NER extraction failed: %s", exc)
                return None

        return rebuilder.rebuild_from_memories(
            memories=memories,
            extraction_callback=extraction_callback if self.ner_extractor else None,
        )

    def apply_ner_enrichment(
        self,
        memory_id: int,
        result: Dict[str, Any],
        extraction_latency_ms: int = 0,
    ) -> None:
        use_unified = os.environ.get("NIMA_USE_UNIFIED_DB_NER", "1") == "1"

        if use_unified and HAS_UNIFIED_DB:
            self._apply_ner_via_unified_db(
                memory_id, result, extraction_latency_ms=extraction_latency_ms
            )
            return

        logger.warning(
            "apply_ner_enrichment: Using deprecated legacy path. "
            "Set NIMA_USE_UNIFIED_DB_NER=1 to use unified_db."
        )
        self._apply_ner_legacy(memory_id, result)

    def _apply_ner_via_unified_db(
        self,
        memory_id: int,
        result: Dict[str, Any],
        extraction_latency_ms: int = 0,
    ) -> None:
        from nima_core.storage.unified_db import (
            get_unified_conn,
            store_knowledge_extraction,
        )

        entities = result.get("entities", [])
        relations = result.get("relations", [])
        source_type = result.get("source", "episodic")

        # Hash the source text when available; fall back to memory_id
        source_text = result.get("_source_text", "")
        if source_text:
            text_hash = hashlib.sha256(source_text.encode()).hexdigest()[:16]
        else:
            text_hash = hashlib.sha256(str(memory_id).encode()).hexdigest()[:16]

        kernel = {
            "core_fact": None,
            "memory_type": "episodic",
            "extraction_method": "ner",
        }

        unified_conn = get_unified_conn(self.db_path)
        try:
            store_knowledge_extraction(
                conn=unified_conn,
                memory_id=memory_id,
                kernel=kernel,
                entities=entities,
                relations=relations,
                extraction_latency_ms=extraction_latency_ms,
                source_type=source_type,
                text_hash=text_hash,
            )
            unified_conn.execute(
                """
                UPDATE memory_entities
                SET enriched_at = datetime('now')
                WHERE memory_id = ? AND enriched_at IS NULL
                """,
                (memory_id,),
            )
            unified_conn.commit()
        finally:
            unified_conn.close()

    def _apply_ner_legacy(self, memory_id: int, result: Dict[str, Any]) -> None:
        payload = self._coerce_ner_result(result)

        with self._connect() as conn:
            entity_ids: Dict[str, int] = {}
            for entity in payload["entities"]:
                name = str(entity.get("name", "")).strip()
                if not name:
                    continue
                entity_type = str(entity.get("type", "")).strip() or "Entity"
                entity_id = self._get_or_create_entity(
                    conn,
                    name.lower(),
                    entity_type,
                    extraction_method="ner",
                    attributes=entity.get("attributes") or {},
                )
                entity_ids[name.lower()] = entity_id
                self._upsert_memory_entity_link(
                    conn,
                    memory_id,
                    entity_id,
                    entity_type.lower(),
                )

            for relation in payload["relations"]:
                source_id = entity_ids.get(str(relation.get("source", "")).lower())
                target_id = entity_ids.get(str(relation.get("target", "")).lower())
                if not source_id or not target_id:
                    continue
                self._add_edge(
                    conn,
                    source_id,
                    target_id,
                    str(relation.get("type", "RELATED_TO")),
                    ner_source=1,
                    fact=str(relation.get("fact", "") or None),
                    directed=1,
                )

            conn.execute(
                """
                UPDATE memory_entities
                SET enriched_at = ?
                WHERE memory_id = ? AND enriched_at IS NULL
                """,
                (_now_iso(), memory_id),
            )
            conn.commit()

    def get_unenriched_memories(self, limit: int = 50) -> List[int]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT memory_id
                FROM memory_entities
                WHERE enriched_at IS NULL
                ORDER BY memory_id
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [int(row[0]) for row in rows]

    def query_connections(
        self, entity_name: str, limit: int = 15
    ) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM entities WHERE name = ?",
                (entity_name.lower().strip(),),
            ).fetchone()
            if not row:
                return []

            entity_id = int(row[0])
            connections = conn.execute(
                """
                SELECT e.name, e.type, ed.weight, ed.relationship
                FROM edges AS ed
                JOIN entities AS e ON (
                    CASE WHEN ed.source_id = ? THEN ed.target_id ELSE ed.source_id END = e.id
                )
                WHERE ed.source_id = ? OR ed.target_id = ?
                ORDER BY ed.weight DESC
                LIMIT ?
                """,
                (entity_id, entity_id, entity_id, limit),
            ).fetchall()

        return [
            {"name": row[0], "type": row[1], "weight": row[2], "relationship": row[3]}
            for row in connections
        ]

    def find_path(self, start: str, end: str, max_depth: int = 4) -> List[str]:
        with self._connect() as conn:
            start_row = conn.execute(
                "SELECT id FROM entities WHERE name = ?",
                (start.lower(),),
            ).fetchone()
            end_row = conn.execute(
                "SELECT id FROM entities WHERE name = ?",
                (end.lower(),),
            ).fetchone()
            if not start_row or not end_row:
                return []

            start_id = int(start_row[0])
            end_id = int(end_row[0])
            visited = {start_id}
            bfs_queue: List[tuple[int, List[str]]] = [(start_id, [start.lower()])]

            while bfs_queue and len(bfs_queue[0][1]) <= max_depth:
                current_id, path = bfs_queue.pop(0)
                neighbors = conn.execute(
                    """
                    SELECT CASE WHEN source_id = ? THEN target_id ELSE source_id END
                    FROM edges
                    WHERE source_id = ? OR target_id = ?
                    """,
                    (current_id, current_id, current_id),
                ).fetchall()

                for (neighbor_id,) in neighbors:
                    if neighbor_id == end_id:
                        neighbor_name = conn.execute(
                            "SELECT name FROM entities WHERE id = ?",
                            (neighbor_id,),
                        ).fetchone()[0]
                        return path + [str(neighbor_name)]

                    if neighbor_id in visited:
                        continue
                    visited.add(neighbor_id)
                    neighbor_name = conn.execute(
                        "SELECT name FROM entities WHERE id = ?",
                        (neighbor_id,),
                    ).fetchone()[0]
                    bfs_queue.append((neighbor_id, path + [str(neighbor_name)]))

        return []

    def get_stats(self) -> Dict[str, Any]:
        with self._connect() as conn:
            total_entities = int(
                conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            )
            total_edges = int(conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
            type_counts = conn.execute(
                "SELECT type, COUNT(*) FROM entities GROUP BY type ORDER BY COUNT(*) DESC"
            ).fetchall()
            top_entities = conn.execute(
                """
                SELECT name, type, mention_count
                FROM entities
                ORDER BY mention_count DESC
                LIMIT 10
                """
            ).fetchall()
            strongest = conn.execute(
                """
                SELECT e1.name, e2.name, ed.weight
                FROM edges AS ed
                JOIN entities AS e1 ON ed.source_id = e1.id
                JOIN entities AS e2 ON ed.target_id = e2.id
                ORDER BY ed.weight DESC
                LIMIT 10
                """
            ).fetchall()

        return {
            "total_entities": total_entities,
            "total_edges": total_edges,
            "types": {row[0]: row[1] for row in type_counts},
            "top_entities": [
                {"name": row[0], "type": row[1], "mentions": row[2]}
                for row in top_entities
            ],
            "strongest_connections": [
                {"from": row[0], "to": row[1], "weight": row[2]} for row in strongest
            ],
        }
