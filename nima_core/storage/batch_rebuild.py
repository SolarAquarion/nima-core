#!/usr/bin/env python3
"""Batch Rebuild - Full graph reconstruction from memories.

Separates batch rebuild workflow from online enrichment to prevent:
- Double-counting issues
- Replay poisoning
- Conflicting enrichment state
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from nima_core.storage.graph_repository import GraphRepository

logger = logging.getLogger("nima.batch_rebuild")


class BatchGraphRebuilder:
    """Destructive rebuild workflow for initial graph construction or full resets."""

    def __init__(self, repository: Optional[GraphRepository] = None):
        self.repo = repository or GraphRepository()

    def rebuild_from_memories(
        self,
        memories: List[Dict[str, Any]],
        extraction_callback: Optional[
            Callable[[str, str], Optional[Dict[str, Any]]]
        ] = None,
    ) -> Dict[str, int]:
        """Full rebuild: clear graph and reconstruct from scratch.

        Args:
            memories: List of memory dictionaries with keys:
                - what/raw_text/context: Memory content
                - who: Source/author
                - timestamp: Optional timestamp
                - emotions: Optional list of emotions
            extraction_callback: Optional callback for NER extraction

        Returns:
            Stats dict with counts
        """
        stats = {
            "memories_processed": 0,
            "entities_created": 0,
            "edges_created": 0,
            "links_created": 0,
        }

        with self.repo.get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self.repo.clear_graph(conn=conn)
                logger.info("Cleared existing graph for rebuild")

                seen_in_memory: set = set()

                for fallback_memory_id, mem in enumerate(memories):
                    memory_id = self._resolve_memory_id(mem, fallback_memory_id)
                    content = (
                        mem.get("what", "")
                        or mem.get("raw_text", "")
                        or mem.get("context", "")
                    )
                    source = str(mem.get("who", "unknown"))
                    emotions = mem.get("emotions", [])

                    if not content:
                        continue

                    stats["memories_processed"] += 1
                    seen_in_memory.clear()

                    extracted = self._extract_entities_heuristic(content, source)

                    for emotion in emotions:
                        if isinstance(emotion, str):
                            extracted["emotion"].add(emotion.lower())

                    memory_entity_ids: List[int] = []

                    for entity_type, names in extracted.items():
                        for name in names:
                            idempotent_key = (
                                f"rebuild:{memory_id}:{name.lower()}:{entity_type}"
                            )

                            entity_id, _ = self.repo.upsert_entity(
                                name=name,
                                entity_type=entity_type,
                                extraction_method="keyword",
                                idempotent_key=idempotent_key,
                                conn=conn,
                            )

                            if entity_id > 0 and entity_id not in seen_in_memory:
                                seen_in_memory.add(entity_id)
                                memory_entity_ids.append(entity_id)
                                stats["entities_created"] += 1

                                if self.repo.link_memory_to_entity(
                                    memory_id=memory_id,
                                    entity_id=entity_id,
                                    role=entity_type,
                                    conn=conn,
                                ):
                                    stats["links_created"] += 1

                    for i, first_id in enumerate(memory_entity_ids):
                        for second_id in memory_entity_ids[i + 1 :]:
                            if self.repo.upsert_edge(
                                source_id=first_id,
                                target_id=second_id,
                                relationship="co_occurrence",
                                conn=conn,
                            ):
                                stats["edges_created"] += 1

                    if extraction_callback and memory_entity_ids:
                        try:
                            ner_result = extraction_callback(content, source)
                            if ner_result:
                                self._apply_ner_to_rebuild(
                                    memory_id=memory_id,
                                    ner_result=ner_result,
                                    stats=stats,
                                    seen_in_memory=seen_in_memory,
                                    conn=conn,
                                )
                        except Exception as exc:
                            logger.warning(
                                "NER extraction failed for memory %s: %s",
                                memory_id,
                                exc,
                            )

                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise

        logger.info(
            "Rebuild complete: %d memories, %d entities, %d edges",
            stats["memories_processed"],
            stats["entities_created"],
            stats["edges_created"],
        )

        return stats

    def _resolve_memory_id(self, memory: Dict[str, Any], fallback_index: int) -> int:
        memory_id = memory.get("id")
        if isinstance(memory_id, int):
            return memory_id
        if isinstance(memory_id, str) and memory_id.isdigit():
            return int(memory_id)
        return fallback_index

    def _extract_entities_heuristic(self, content: str, source: str) -> Dict[str, set]:
        """Simple keyword-based entity extraction."""
        from nima_core.storage.graph_constants import (
            KNOWN_PEOPLE,
            KNOWN_TOPICS,
            EMOTION_WORDS,
        )

        entities = {"person": set(), "topic": set(), "emotion": set()}
        content_lower = content.lower()

        for person in KNOWN_PEOPLE:
            if person in content_lower:
                entities["person"].add(person)

        for topic in KNOWN_TOPICS:
            if topic in content_lower:
                entities["topic"].add(topic)

        for word, emotion in EMOTION_WORDS.items():
            if word in content_lower:
                entities["emotion"].add(emotion)

        # Add source as person if not generic
        source_lower = source.lower().strip()
        if source_lower and source_lower not in {"user", "unknown", "system"}:
            entities["person"].add(source_lower)

        return entities

    def _apply_ner_to_rebuild(
        self,
        memory_id: int,
        ner_result: Dict[str, Any],
        stats: Dict[str, int],
        seen_in_memory: set,
        conn: Any,
    ) -> None:
        """Apply NER results to rebuild with deduplication."""
        import hashlib

        entities = ner_result.get("entities", [])
        relations = ner_result.get("relations", [])

        entity_ids: Dict[str, int] = {}

        for entity in entities:
            name = str(entity.get("name", "")).strip()
            if not name:
                continue

            entity_type = str(entity.get("type", "Entity")).strip()

            # Deduplicate within this memory
            entity_key = f"{name.lower()}:{entity_type}"
            if entity_key in seen_in_memory:
                continue

            idempotent_key = f"rebuild-ner:{memory_id}:{name.lower()}:{entity_type}"

            entity_id, is_new = self.repo.upsert_entity(
                name=name,
                entity_type=entity_type,
                extraction_method="llm",
                attributes=entity.get("attributes"),
                idempotent_key=idempotent_key,
                conn=conn,
            )

            if entity_id > 0:
                seen_in_memory.add(entity_key)
                entity_ids[name.lower()] = entity_id

                if is_new:
                    stats["entities_created"] += 1

                if self.repo.link_memory_to_entity(
                    memory_id=memory_id,
                    entity_id=entity_id,
                    role=entity_type.lower(),
                    conn=conn,
                ):
                    stats["links_created"] += 1

        # Create edges from NER relations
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
                    ner_source="llm",
                    conn=conn,
                ):
                    stats["edges_created"] += 1

        # Log AFTER successful application
        self.repo.log_extraction(
            memory_id=memory_id,
            text_hash=hashlib.sha256(str(ner_result).encode()).hexdigest()[:16],
            entities_found=len(entities),
            relations_found=len(relations),
            model_used="llm",
            latency_ms=0,
            status="success",
            entities_added=len(entity_ids),
            relations_added=len(relations),
            confidence_avg=1.0,
            person_count=sum(1 for e in entities if e.get("type") == "Person"),
            org_count=sum(1 for e in entities if e.get("type") == "Organization"),
            location_count=sum(1 for e in entities if e.get("type") == "Location"),
            conn=conn,
        )
