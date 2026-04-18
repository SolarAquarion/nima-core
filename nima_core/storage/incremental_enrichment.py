#!/usr/bin/env python3
"""Incremental Enrichment - Online NER enrichment for live memories.

Background worker that processes unenriched memories without conflicting
with batch rebuild operations.
"""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from nima_core.cognition.ontology import NIMA_ONTOLOGY
from nima_core.storage.graph_repository import GraphRepository

logger = logging.getLogger("nima.incremental_enrichment")


class IncrementalEnricher:
    def __init__(
        self,
        repository: Optional[Any] = None,
        ner_extractor: Optional[Any] = None,
        enabled: bool = True,
        db_path: Optional[str] = None,
    ):
        self.db_path = db_path or getattr(repository, "db_path", None)
        self.ner_extractor = ner_extractor
        self.enabled = enabled

        self._repo = GraphRepository(db_path=self.db_path)

        self._queue: queue.Queue[Tuple[int, str]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if not self.enabled:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        logger.info("Incremental enricher started")

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5.0)
            logger.info("Incremental enricher stopped")

    def submit(self, memory_id: int, text: str) -> bool:
        if not self.enabled or not text.strip():
            return False
        self._queue.put((memory_id, text))
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                memory_id, text = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue

            self._process_memory(memory_id, text)
            self._queue.task_done()

    def process_memory(self, memory_id: int, text: str) -> None:
        """Public entry point for single-item enrichment (used by server fire-and-forget)."""
        self._process_memory(memory_id, text)

    def _process_memory(self, memory_id: int, text: str) -> None:
        started = time.perf_counter()
        text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]

        try:
            if not self.ner_extractor:
                logger.warning("No NER extractor configured")
                return

            result = self.ner_extractor.extract(text, NIMA_ONTOLOGY)
            latency_ms = int((time.perf_counter() - started) * 1000)

            entities_added = self._apply_entities(memory_id, result)
            relations_added = self._apply_relations(result)

            entities = result.get("entities", [])
            self._repo.log_extraction(
                memory_id=memory_id,
                text_hash=text_hash,
                entities_found=len(entities),
                relations_found=len(result.get("relations", [])),
                model_used="nima-ner",
                latency_ms=latency_ms,
                status="success",
                entities_added=entities_added,
                relations_added=relations_added,
                confidence_avg=self._compute_avg_confidence(entities),
                person_count=sum(1 for e in entities if e.get("type") == "Person"),
                org_count=sum(1 for e in entities if e.get("type") == "Organization"),
                location_count=sum(1 for e in entities if e.get("type") == "Location"),
            )

            logger.debug(
                "Enriched memory %s: %d entities, %d relations",
                memory_id,
                entities_added,
                relations_added,
            )

        except Exception as exc:
            logger.warning("NER enrichment failed for memory %s: %s", memory_id, exc)
            self._repo.log_extraction(
                memory_id=memory_id,
                text_hash=text_hash,
                entities_found=0,
                relations_found=0,
                model_used="nima-ner",
                latency_ms=int((time.perf_counter() - started) * 1000),
                status="error",
                error=str(exc)[:200],
                entities_added=0,
                relations_added=0,
                confidence_avg=1.0,
                person_count=0,
                org_count=0,
                location_count=0,
            )

    def _apply_entities(self, memory_id: int, result: Dict[str, Any]) -> int:
        entities = result.get("entities", [])
        count = 0

        for entity in entities:
            name = str(entity.get("name", "")).strip()
            if not name:
                continue

            entity_type = str(entity.get("type", "Entity")).strip()
            idempotent_key = f"incremental:{memory_id}:{name.lower()}:{entity_type}"

            entity_id, _ = self._repo.upsert_entity(
                name=name,
                entity_type=entity_type,
                extraction_method="ner",
                attributes=entity.get("attributes"),
                idempotent_key=idempotent_key,
            )

            if entity_id > 0:
                if self._repo.link_memory_to_entity(
                    memory_id=memory_id,
                    entity_id=entity_id,
                    role=entity_type.lower(),
                ):
                    self._repo.mark_enriched(memory_id, entity_id)
                    count += 1

        return count

    def _compute_avg_confidence(self, entities: List[Dict[str, Any]]) -> float:
        if not entities:
            return 1.0
        confidences = [e.get("confidence", 1.0) for e in entities]
        avg = sum(confidences) / len(confidences)
        return round(avg, 3)

    def _apply_relations(self, result: Dict[str, Any]) -> int:
        relations = result.get("relations", [])
        if not relations:
            return 0

        entity_ids: Dict[str, int] = {}
        for entity in result.get("entities", []):
            name = str(entity.get("name", "")).strip().lower()
            if not name:
                continue
            existing = self._repo.get_graph_entity(
                name=name,
                entity_type=entity.get("type"),
            )
            if existing:
                entity_ids[name] = int(existing["id"])

        count = 0
        for relation in relations:
            source_name = str(relation.get("source", "")).lower()
            target_name = str(relation.get("target", "")).lower()

            source_id = entity_ids.get(source_name)
            target_id = entity_ids.get(target_name)

            if source_id and target_id:
                if self._repo.upsert_edge(
                    source_id=source_id,
                    target_id=target_id,
                    relationship=str(relation.get("type", "RELATED_TO")),
                    fact=str(relation.get("fact", "")),
                    directed=True,
                    ner_source=True,
                ):
                    count += 1

        return count

    def process_pending(self, limit: int = 50) -> int:
        if not self.ner_extractor:
            return 0

        pending_pairs = self._repo.get_unenriched_memory_entities(limit=limit)
        pending_memory_ids = []
        seen_memory_ids = set()
        for memory_id, _ in pending_pairs:
            if memory_id in seen_memory_ids:
                continue
            seen_memory_ids.add(memory_id)
            pending_memory_ids.append(memory_id)

        processed = 0

        for memory_id in pending_memory_ids:
            try:
                text = self._repo.get_memory_text(memory_id)
                if text:
                    self._process_memory(memory_id, text)
                    processed += 1
            except Exception as exc:
                logger.warning("Failed to process memory %s: %s", memory_id, exc)

        return processed
