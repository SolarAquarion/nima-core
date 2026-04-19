#!/usr/bin/env python3
"""Graph Repository - Core graph persistence with atomic operations.

Extracted from memory_graph.py to separate concerns:
- Schema/bootstrap
- Atomic upsert operations
- Transaction management

This module is the single source of truth for all graph writes (entities,
edges, knowledge_relations, memory_entities). All SQL runs directly against
get_unified_conn() — no delegation to removed unified_db module-level helpers.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from nima_core.config import NIMA_DB_PATH as _NIMA_DB_PATH
from nima_core.storage.db_health import with_writer_lock
from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger("nima.graph_repository")

DB_PATH = str(_NIMA_DB_PATH)


def _locked_write(fn):
    """Wrap an instance method so it runs inside the process-wide writer
    lock (reentrant; callers holding the lock for a multi-write cycle
    re-enter cheaply) and manages transaction boundary. db_path is read
    from ``self.db_path``. Auto-commits at outermost lock level.
    """
    import functools as _ft

    @_ft.wraps(fn)
    def wrapper(self, *args, **kwargs):
        conn = kwargs.get("conn")
        with with_writer_lock(db_path=self.db_path):
            try:
                result = fn(self, *args, **kwargs)
                # Auto-commit if we have a connection and it's in transaction
                if conn is not None and hasattr(conn, "in_transaction") and conn.in_transaction:
                    conn.commit()
                return result
            except Exception:
                if conn is not None and hasattr(conn, "rollback"):
                    conn.rollback()
                raise
    return wrapper


class GraphRepository:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = str(Path(db_path).expanduser()) if db_path else DB_PATH

    def get_conn(self) -> Any:
        return get_unified_conn(self.db_path)

    # ------------------------------------------------------------------
    # Entity operations
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_entity_name(name: str, entity_type: str) -> str:
        """Normalize entity name to prevent near-duplicate storage.

        For Person entities: replace underscores/hyphens between word chars
        with spaces, collapse runs of whitespace.
        For all types: lowercase and strip.
        """
        import re as _re
        name = name.lower().strip()
        if entity_type == "Person":
            name = _re.sub(r"(?<=[a-z0-9])[_\-](?=[a-z0-9])", " ", name)
            name = _re.sub(r"\s+", " ", name).strip()
        return name

    @_locked_write
    def upsert_entity(
        self,
        name: str,
        entity_type: str,
        extraction_method: str = "keyword",
        attributes: Optional[Dict[str, Any]] = None,
        idempotent_key: Optional[str] = None,
        conn: Any | None = None,
    ) -> Tuple[int, bool]:
        """INSERT OR IGNORE entity; return (entity_id, created: bool)."""
        name = self._normalize_entity_name(name, entity_type)
        own_conn = conn is None
        if own_conn:
            conn = get_unified_conn(self.db_path)
        try:
            now_ts = int(time.time())
            now_iso = datetime.now(timezone.utc).isoformat()
            attrs_json = json.dumps(attributes) if attributes else None
            cur = conn.execute(
                "INSERT OR IGNORE INTO entities "
                "(name, type, attributes, first_seen, last_seen, occurrence_count, "
                " created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (name, entity_type, attrs_json, now_ts, now_ts, now_iso, now_iso),
            )
            if cur.lastrowid and cur.rowcount > 0:
                if own_conn:
                    conn.commit()
                return (cur.lastrowid, True)
            # Row already existed — look it up and bump occurrence_count
            row = conn.execute(
                "SELECT id FROM entities WHERE name=? AND type=?", (name, entity_type)
            ).fetchone()
            if row:
                # COALESCE(?, attributes) preserves whatever the row already
                # has when the caller passes no attributes, and replaces
                # when it does — matches unified_db.upsert_entity's contract
                # so callers like upsert_entity_with_confidence continue to
                # write their attributes on subsequent touches.
                conn.execute(
                    "UPDATE entities "
                    "SET occurrence_count=occurrence_count+1, "
                    "    last_seen=?, "
                    "    attributes=COALESCE(?, attributes), "
                    "    updated_at=? "
                    "WHERE id=?",
                    (now_ts, attrs_json, now_iso, row[0]),
                )
                if own_conn:
                    conn.commit()
                return (row[0], False)
            if own_conn:
                conn.commit()
            return (0, False)
        finally:
            if own_conn:
                conn.close()

    def upsert_entity_with_confidence(
        self,
        name: str,
        entity_type: str,
        confidence: Optional[float] = None,
        attributes: Optional[Dict[str, Any]] = None,
        conn: Any | None = None,
    ) -> int:
        """Upsert entity storing confidence in attributes JSON. Returns entity_id."""
        merged_attrs = dict(attributes or {})
        if confidence is not None:
            merged_attrs["confidence"] = float(confidence)
        entity_id, _ = self.upsert_entity(
            name=name,
            entity_type=entity_type,
            attributes=merged_attrs if merged_attrs else None,
            conn=conn,
        )
        return entity_id

    def get_entity(
        self, name: str, entity_type: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        conn = get_unified_conn(self.db_path)
        try:
            if entity_type:
                row = conn.execute(
                    "SELECT id, name, type, attributes, first_seen, last_seen, occurrence_count "
                    "FROM entities WHERE name=? AND type=? LIMIT 1",
                    (name, entity_type),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT id, name, type, attributes, first_seen, last_seen, occurrence_count "
                    "FROM entities WHERE name=? ORDER BY last_seen DESC LIMIT 1",
                    (name,),
                ).fetchone()
            if not row:
                return None
            return {
                "id": row[0], "name": row[1], "type": row[2],
                "attributes": row[3], "first_seen": row[4],
                "last_seen": row[5], "occurrence_count": row[6],
            }
        finally:
            conn.close()

    def get_graph_entity(
        self, name: str, entity_type: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Alias for get_entity — used by incremental_enrichment."""
        return self.get_entity(name=name, entity_type=entity_type)

    def get_memory_text(self, memory_id: int) -> Optional[str]:
        """Return the text field of a memory_nodes row, or None."""
        conn = get_unified_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT text FROM memory_nodes WHERE id=?", (memory_id,)
            ).fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def get_connected_entities(
        self, entity_name: str, limit: int = 15
    ) -> List[Dict[str, Any]]:
        conn = get_unified_conn(self.db_path)
        try:
            rows = conn.execute(
                """SELECT e2.id, e2.name, e2.type, ed.relationship
                   FROM entities e1
                   JOIN edges ed ON ed.source_id=e1.id
                   JOIN entities e2 ON e2.id=ed.target_id
                   WHERE e1.name=?
                   UNION
                   SELECT e2.id, e2.name, e2.type, ed.relationship
                   FROM entities e1
                   JOIN edges ed ON ed.target_id=e1.id
                   JOIN entities e2 ON e2.id=ed.source_id
                   WHERE e1.name=?
                   LIMIT ?""",
                (entity_name, entity_name, limit),
            ).fetchall()
            return [
                {"id": r[0], "name": r[1], "type": r[2], "relationship": r[3]}
                for r in rows
            ]
        finally:
            conn.close()

    def get_unenriched_memory_entities(self, limit: int = 50) -> List[Tuple[int, int]]:
        conn = get_unified_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT memory_id, entity_id FROM memory_entities "
                "WHERE enriched_at IS NULL LIMIT ?",
                (limit,),
            ).fetchall()
            return [(r[0], r[1]) for r in rows]
        finally:
            conn.close()

    def get_stats(self) -> Dict[str, int]:
        conn = get_unified_conn(self.db_path)
        try:
            entity_count = conn.execute("SELECT COUNT(1) FROM entities").fetchone()[0]
            edge_count = conn.execute("SELECT COUNT(1) FROM edges").fetchone()[0]
            return {"entity_count": entity_count, "edge_count": edge_count}
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Edge operations
    # ------------------------------------------------------------------

    @_locked_write
    def upsert_edge(
        self,
        source_id: int,
        target_id: int,
        relationship: str,
        fact: Optional[str] = None,
        directed: bool = False,
        ner_source: Any = False,
        conn: Any | None = None,
    ) -> bool:
        """INSERT OR IGNORE edge. Returns True if a new row was inserted."""
        own_conn = conn is None
        if own_conn:
            conn = get_unified_conn(self.db_path)
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO edges "
                "(source_id, target_id, relationship, fact, directed, ner_source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    source_id, target_id, relationship, fact,
                    int(directed), int(bool(ner_source)),
                ),
            )
            inserted = cur.rowcount > 0
            if own_conn:
                conn.commit()
            return inserted
        finally:
            if own_conn:
                conn.close()

    # ------------------------------------------------------------------
    # Memory–entity link operations
    # ------------------------------------------------------------------

    @_locked_write
    def link_memory_to_entity(
        self,
        memory_id: int,
        entity_id: int,
        role: str,
        conn: Any | None = None,
    ) -> bool:
        own_conn = conn is None
        if own_conn:
            conn = get_unified_conn(self.db_path)
        try:
            now_ts = int(time.time())
            cur = conn.execute(
                "INSERT OR IGNORE INTO memory_entities "
                "(memory_id, entity_id, role, extracted_at) VALUES (?, ?, ?, ?)",
                (memory_id, entity_id, role, now_ts),
            )
            if own_conn:
                conn.commit()
            return cur.rowcount > 0
        finally:
            if own_conn:
                conn.close()

    @_locked_write
    def mark_enriched(
        self, memory_id: int, entity_id: int, conn: Any | None = None
    ) -> bool:
        import datetime
        own_conn = conn is None
        if own_conn:
            conn = get_unified_conn(self.db_path)
        try:
            now_iso = datetime.datetime.utcnow().isoformat()
            cur = conn.execute(
                "UPDATE memory_entities SET enriched_at=? WHERE memory_id=? AND entity_id=?",
                (now_iso, memory_id, entity_id),
            )
            if own_conn:
                conn.commit()
            return cur.rowcount > 0
        finally:
            if own_conn:
                conn.close()

    @_locked_write
    def mark_ner_status(self, memory_id: int, status: str) -> None:
        """Set ner_status on a memory_nodes row. status ∈ {'pending', 'enriched', 'error'}."""
        conn = get_unified_conn(self.db_path)
        try:
            conn.execute(
                "UPDATE memory_nodes SET ner_status=? WHERE id=?",
                (status, memory_id),
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Extraction logging
    # ------------------------------------------------------------------

    @_locked_write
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
        confidence_avg: float = 1.0,
        person_count: int = 0,
        org_count: int = 0,
        location_count: int = 0,
        conn: Any | None = None,
    ) -> None:
        own_conn = conn is None
        if own_conn:
            conn = get_unified_conn(self.db_path)
        try:
            now_ts = int(time.time())
            conn.execute(
                "INSERT INTO ner_extraction_log "
                "(memory_id, text_hash, entities_found, relations_found, model_used, "
                "latency_ms, timestamp, attempted_at, status, error, entities_added, relations_added) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    memory_id, text_hash, entities_found, relations_found, model_used,
                    latency_ms, now_ts, now_ts, status, error, entities_added, relations_added,
                ),
            )
            if own_conn:
                conn.commit()
        finally:
            if own_conn:
                conn.close()

    # ------------------------------------------------------------------
    # Graph maintenance
    # ------------------------------------------------------------------

    @_locked_write
    def clear_graph(self, conn: Any | None = None) -> None:
        own_conn = conn is None
        if own_conn:
            conn = get_unified_conn(self.db_path)
        try:
            conn.execute("DELETE FROM edges")
            conn.execute("DELETE FROM knowledge_relations")
            conn.execute("DELETE FROM memory_entities")
            conn.execute("DELETE FROM entities")
            if own_conn:
                conn.commit()
        finally:
            if own_conn:
                conn.close()
