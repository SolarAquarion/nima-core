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
from typing import Any, Callable, Dict, List, Optional, Tuple

from nima_core.storage.graph_repository import GraphRepository

logger = logging.getLogger("nima.incremental_enrichment")


class IncrementalEnricher:
    """Background worker for online NER enrichment.

    Processes memories incrementally without affecting batch rebuilds.
    Uses idempotency keys to prevent double-processing.
    """

    def __init__(
        self,
        repository: Optional[GraphRepository] = None,
        ner_extractor: Optional[Any] = None,
        enabled: bool = True,
    ):
        self.repo = repository or GraphRepository()
        self.ner_extractor = ner_extractor
        self.enabled = enabled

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

    def _process_memory(self, memory_id: int, text: str) -> None:
        started = time.perf_counter()
        text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]

        try:
            if not self.ner_extractor:
                logger.warning("No NER extractor configured")
                return

            result = self.ner_extractor.extract(text)
            latency_ms = int((time.perf_counter() - started) * 1000)

            entities_added = self._apply_entities(memory_id, result)
            relations_added = self._apply_relations(memory_id, result)

            self.repo.log_extraction(
                memory_id=memory_id,
                text_hash=text_hash,
                entities_found=len(result.get("entities", [])),
                relations_found=len(result.get("relations", [])),
                model_used="nima-ner",
                latency_ms=latency_ms,
                status="success",
                entities_added=entities_added,
                relations_added=relations_added,
            )

            logger.debug(
                "Enriched memory %s: %d entities, %d relations",
                memory_id,
                entities_added,
                relations_added,
            )

        except Exception as exc:
            logger.warning("NER enrichment failed for memory %s: %s", memory_id, exc)
            self.repo.log_extraction(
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
            )

    def _apply_entities(self, memory_id: int, result: Dict[str, Any]) -> int:
        entities = result.get("entities", [])
        count = 0

        for entity in entities:
            name = str(entity.get("name", "")).strip()
            if not name:
                continue

            entity_type = str(entity.get("type", "Entity")).strip()

            # Idempotent key for incremental processing
            idempotent_key = f"incremental:{memory_id}:{name.lower()}:{entity_type}"

            entity_id, _ = self.repo.upsert_entity(
                name=name,
                entity_type=entity_type,
                extraction_method="ner",
                attributes=entity.get("attributes"),
                idempotent_key=idempotent_key,
            )

            if entity_id > 0:
                if self.repo.link_memory_to_entity(
                    memory_id=memory_id,
                    entity_id=entity_id,
                    role=entity_type.lower(),
                ):
                    self.repo.mark_enriched(memory_id, entity_id)
                    count += 1

        return count

    def _apply_relations(self, memory_id: int, result: Dict[str, Any]) -> int:
        relations = result.get("relations", [])
        if not relations:
            return 0

        entity_ids: Dict[str, int] = {}
        for entity in result.get("entities", []):
            name = str(entity.get("name", "")).strip().lower()
            if name:
                existing = self.repo.get_entity(name, entity.get("type"))
                if existing:
                    entity_ids[name] = existing["id"]

        count = 0
        for relation in relations:
            source_name = str(relation.get("source", "")).lower()
            target_name = str(relation.get("target", "")).lower()

            source_id = entity_ids.get(source_name)
            target_id = entity_ids.get(target_name)

            if source_id and target_id:
                if self.repo.upsert_edge(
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
        """Process pending unenriched memories synchronously.

        Returns:
            Number of memories processed
        """
        if not self.ner_extractor:
            return 0

        pending = self.repo.get_unenriched_memory_entities(limit)
        processed = 0

        for memory_id, entity_id in pending:
            try:
                row = (
                    self.repo._connect()
                    .execute(
                        "SELECT m.text FROM memory_nodes m WHERE m.id = ?",
                        (memory_id,),
                    )
                    .fetchone()
                )

                if row:
                    self._process_memory(memory_id, row[0])
                    processed += 1

            except Exception as exc:
                logger.warning("Failed to process memory %s: %s", memory_id, exc)

        return processed
