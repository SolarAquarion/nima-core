#!/usr/bin/env python3
"""Graph Repository - Core graph persistence with atomic operations.

Extracted from memory_graph.py to separate concerns:
- Schema/bootstrap
- Atomic upsert operations
- Transaction management
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from nima_core.storage.unified_db import (
    clear_graph as clear_unified_graph,
    get_connected_entities as get_unified_connected_entities,
    get_graph_entity,
    get_graph_stats,
    get_unified_conn,
    get_unenriched_memory_entities,
    link_memory_to_entity as link_unified_memory_to_entity,
    log_extraction as log_unified_extraction,
    mark_enriched as mark_unified_enriched,
    upsert_edge as upsert_unified_edge,
    upsert_entity as upsert_unified_entity,
)

logger = logging.getLogger("nima.graph_repository")

_NIMA_HOME = Path(os.environ.get("NIMA_HOME", Path.home() / ".nima"))
DB_PATH = str(
    Path(os.environ.get("NIMA_DB_PATH", str(_NIMA_HOME / "memory" / "nima.db")))
)


class GraphRepository:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = str(Path(db_path).expanduser()) if db_path else DB_PATH

    def get_conn(self) -> Any:
        return get_unified_conn(self.db_path)

    def upsert_entity(
        self,
        name: str,
        entity_type: str,
        extraction_method: str = "keyword",
        attributes: Optional[Dict[str, Any]] = None,
        idempotent_key: Optional[str] = None,
        conn: Any | None = None,
    ) -> Tuple[int, bool]:
        return upsert_unified_entity(
            name=name,
            entity_type=entity_type,
            extraction_method=extraction_method,
            attributes=attributes,
            idempotent_key=idempotent_key,
            conn=conn,
            db_path=self.db_path,
        )

    def _normalize_entity_type(self, entity_type: str) -> str:
        type_map = {
            "person": "person",
            "Person": "person",
            "people": "person",
            "agent": "person",
            "Agent": "person",
            "topic": "topic",
            "Topic": "topic",
            "concept": "topic",
            "Concept": "topic",
            "project": "topic",
            "Project": "topic",
            "emotion": "emotion",
            "Emotion": "emotion",
            "feeling": "emotion",
            "event": "event",
            "Event": "event",
        }
        return type_map.get(entity_type, entity_type.lower())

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
        return upsert_unified_edge(
            source_id=source_id,
            target_id=target_id,
            relationship=relationship,
            fact=fact,
            directed=directed,
            ner_source=ner_source,
            conn=conn,
            db_path=self.db_path,
        )

    def link_memory_to_entity(
        self,
        memory_id: int,
        entity_id: int,
        role: str,
        conn: Any | None = None,
    ) -> bool:
        return link_unified_memory_to_entity(
            memory_id=memory_id,
            entity_id=entity_id,
            role=role,
            conn=conn,
            db_path=self.db_path,
        )

    def mark_enriched(
        self, memory_id: int, entity_id: int, conn: Any | None = None
    ) -> bool:
        return mark_unified_enriched(
            memory_id=memory_id,
            entity_id=entity_id,
            conn=conn,
            db_path=self.db_path,
        )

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
        log_unified_extraction(
            memory_id=memory_id,
            text_hash=text_hash,
            entities_found=entities_found,
            relations_found=relations_found,
            model_used=model_used,
            latency_ms=latency_ms,
            status=status,
            error=error,
            entities_added=entities_added,
            relations_added=relations_added,
            confidence_avg=confidence_avg,
            person_count=person_count,
            org_count=org_count,
            location_count=location_count,
            conn=conn,
            db_path=self.db_path,
        )

    def get_entity(
        self, name: str, entity_type: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        return get_graph_entity(
            name=name,
            entity_type=entity_type,
            db_path=self.db_path,
        )

    def get_connected_entities(
        self, entity_name: str, limit: int = 15
    ) -> List[Dict[str, Any]]:
        return get_unified_connected_entities(
            entity_name=entity_name,
            limit=limit,
            db_path=self.db_path,
        )

    def get_unenriched_memory_entities(self, limit: int = 50) -> List[Tuple[int, int]]:
        return get_unenriched_memory_entities(limit=limit, db_path=self.db_path)

    def get_stats(self) -> Dict[str, int]:
        return get_graph_stats(db_path=self.db_path)

    def clear_graph(self, conn: Any | None = None) -> None:
        clear_unified_graph(conn=conn, db_path=self.db_path)
