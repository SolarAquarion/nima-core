"""
NER/RE Extractor — entity and relation extraction via local LLM

Replaces Zep Cloud's built-in NER/RE pipeline.
Uses LLMClient.chat_json() with a structured prompt to extract
entities and relations from text chunks, guided by the graph's ontology.
"""

import logging
from importlib import import_module
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, Optional

from nima_core.cognition.ner_prompts import SYSTEM_PROMPT, USER_PROMPT

logger = logging.getLogger("mirofish.ner_extractor")

__all__ = [
    "NEREntity",
    "NERRelation",
    "NERExtractionResult",
    "NERExtractor",
    "KnowledgeMiner",  # noqa: F822 — provided via __getattr__
]


def __getattr__(name: str):
    if name == "KnowledgeMiner":
        from nima_core.cognition.knowledge_miner import KnowledgeMiner
        return KnowledgeMiner
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@dataclass
class NEREntity:
    name: str
    entity_type: str
    attributes: Dict[str, Any] = field(default_factory=dict)


@dataclass
class NERRelation:
    source: str
    target: str
    relation_type: str
    fact: str = ""


@dataclass
class NERExtractionResult:
    entities: list[NEREntity] = field(default_factory=list)
    relations: list[NERRelation] = field(default_factory=list)


class NERExtractor:
    """Extract entities and relations from text using local LLM."""

    def __init__(
        self,
        llm_client: Optional[Any] = None,
        max_retries: int = 2,
        max_entities: int = 10,
        min_confidence: float = 0.7,
    ):
        if llm_client is not None:
            self.llm = llm_client
        else:
            self.llm = import_module("nima_core.llm_adapter").NIMALLMAdapter()
        self.max_retries = max_retries
        self.max_entities = max_entities
        self.min_confidence = min_confidence

    def extract(
        self,
        text: str,
        ontology: Dict[str, Any],
        model: Optional[str] = None,
        max_entities: Optional[int] = None,
        min_confidence: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Extract entities and relations from text, guided by ontology.

        Returns:
            Dict with 'entities' and 'relations' lists, each item carrying
            a 'confidence' key. Items below min_confidence are excluded.
        """
        if not text or not text.strip():
            return {"entities": [], "relations": []}

        cap = max_entities if max_entities is not None else self.max_entities
        threshold = min_confidence if min_confidence is not None else self.min_confidence

        ontology_desc = self._format_ontology(ontology)
        system_msg = SYSTEM_PROMPT.format(
            ontology_description=ontology_desc,
            max_entities=cap,
        )
        user_msg = USER_PROMPT.format(text=text.strip())

        messages = [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ]

        # 8192 fits reasoning-class cloud models (cogito-2.1:671b-cloud,
        # deepseek-v4-flash:cloud) that emit a reasoning preamble before
        # the entity JSON. The previous 2048 cap silently truncated
        # reasoning-model responses mid-JSON and failed validation. Non-
        # reasoning models that return concise JSON spend nowhere near
        # the cap, so the bump costs nothing for them.
        max_tokens = 8192

        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                result = self.llm.chat_json(
                    messages=messages,
                    temperature=0.1,
                    max_tokens=max_tokens,
                    model=model,
                )
                return self._validate_and_clean(result, ontology, cap, threshold)

            except ValueError as e:
                last_error = e
                logger.warning(
                    f"NER extraction failed (attempt {attempt + 1}): invalid JSON — {e}"
                )
            except Exception as e:
                last_error = e
                logger.error(f"NER extraction error: {e}")
                if attempt >= self.max_retries:
                    break

        logger.error(
            f"NER extraction failed after {self.max_retries + 1} attempts: {last_error}"
        )
        return {"entities": [], "relations": []}

    # Backward-compatible alias — same behaviour as extract() now that
    # confidence is always requested.
    def extract_with_confidence(
        self,
        text: str,
        ontology: Dict[str, Any],
        model: Optional[str] = None,
        min_confidence: float = 0.0,
        max_entities: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self.extract(
            text,
            ontology,
            model=model,
            max_entities=max_entities,
            min_confidence=min_confidence,
        )

    @lru_cache(maxsize=4)
    def _format_ontology_cached(self, ontology_key: str, ontology_repr: str) -> str:
        """Cache formatted ontology string — ontologies rarely change mid-run."""
        import json
        ontology = json.loads(ontology_repr)
        return self._format_ontology_impl(ontology)

    def _format_ontology(self, ontology: Dict[str, Any]) -> str:
        """Format ontology dict into readable text for the LLM prompt (cached)."""
        import json
        # Use json.dumps as stable cache key — sorts keys so order never varies
        try:
            key = json.dumps(ontology, sort_keys=True)
            return self._format_ontology_cached(key, key)
        except Exception:
            return self._format_ontology_impl(ontology)

    def _format_ontology_impl(self, ontology: Dict[str, Any]) -> str:
        parts = []

        entity_types = ontology.get("entity_types", [])
        if entity_types:
            parts.append("Entity Types:")
            for et in entity_types:
                if isinstance(et, dict):
                    name = et.get("name", str(et))
                    desc = et.get("description", "")
                    attrs = et.get("attributes", [])
                    line = f"  - {name}"
                    if desc:
                        line += f": {desc}"
                    if attrs:
                        attr_names = [
                            a.get("name", str(a)) if isinstance(a, dict) else str(a)
                            for a in attrs
                        ]
                        line += f" (attributes: {', '.join(attr_names)})"
                    parts.append(line)
                else:
                    parts.append(f"  - {et}")

        relation_types = ontology.get("relation_types", ontology.get("edge_types", []))
        if relation_types:
            parts.append("\nRelation Types:")
            for rt in relation_types:
                if isinstance(rt, dict):
                    name = rt.get("name", str(rt))
                    desc = rt.get("description", "")
                    source_targets = rt.get("source_targets", [])
                    line = f"  - {name}"
                    if desc:
                        line += f": {desc}"
                    if source_targets:
                        st_strs = [
                            f"{st.get('source', '?')} → {st.get('target', '?')}"
                            for st in source_targets
                        ]
                        line += f" ({', '.join(st_strs)})"
                    parts.append(line)
                else:
                    parts.append(f"  - {rt}")

        if not parts:
            parts.append(
                "No specific ontology defined. Extract all entities and relations you find."
            )

        return "\n".join(parts)

    def _validate_and_clean(
        self,
        result: Dict[str, Any],
        ontology: Dict[str, Any],
        max_entities: int = 10,
        min_confidence: float = 0.0,
    ) -> Dict[str, Any]:
        """Validate, normalize, filter by confidence, and cap entity count."""
        entities = result.get("entities", [])
        relations = result.get("relations", [])

        valid_entity_types = set()
        canonical_entity_types: dict = {}
        for et in ontology.get("entity_types", []):
            if isinstance(et, dict):
                name = et.get("name", "").strip()
            else:
                name = str(et).strip()
            valid_entity_types.add(name)
            canonical_entity_types[name.lower()] = name

        valid_relation_types = set()
        for rt in ontology.get("relation_types", ontology.get("edge_types", [])):
            if isinstance(rt, dict):
                valid_relation_types.add(rt.get("name", "").strip())
            else:
                valid_relation_types.add(str(rt).strip())

        # Clean and filter entities
        cleaned_entities = []
        seen_names = set()
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            name = str(entity.get("name", "")).strip()
            etype = str(entity.get("type", "Entity")).strip()
            confidence = float(entity.get("confidence", 1.0))
            if not name:
                continue
            if confidence < min_confidence:
                continue

            name_lower = name.lower()
            if name_lower in seen_names:
                continue
            seen_names.add(name_lower)

            canonical_etype = canonical_entity_types.get(etype.lower())
            if canonical_etype:
                etype = canonical_etype
            elif valid_entity_types and etype not in valid_entity_types:
                logger.warning(
                    "Unknown entity type %r for %r — remapping to 'Concept'", etype, name
                )
                etype = "Concept"

            cleaned_entities.append(
                {
                    "name": name_lower,
                    "type": etype,
                    "attributes": entity.get("attributes", {}),
                    "confidence": confidence,
                }
            )

        # Sort by confidence descending
        cleaned_entities.sort(key=lambda e: e["confidence"], reverse=True)

        # Build name set for relation validation
        entity_names_lower = {e["name"] for e in cleaned_entities}

        # Clean relations
        cleaned_relations = []
        for relation in relations:
            if not isinstance(relation, dict):
                continue
            source = str(relation.get("source", "")).strip()
            target = str(relation.get("target", "")).strip()
            rtype = str(relation.get("type", "RELATED_TO")).strip().upper().replace(" ", "_")
            fact = str(relation.get("fact", "")).strip()
            confidence = float(relation.get("confidence", 1.0))

            if not source or not target:
                continue
            if confidence < min_confidence:
                continue

            source_lower = source.lower()
            target_lower = target.lower()

            # Add missing entities only if they were not dropped by confidence filter
            if source_lower not in entity_names_lower:
                cleaned_entities.append(
                    {"name": source_lower, "type": "Entity", "attributes": {}, "confidence": confidence}
                )
                entity_names_lower.add(source_lower)

            if target_lower not in entity_names_lower:
                cleaned_entities.append(
                    {"name": target_lower, "type": "Entity", "attributes": {}, "confidence": confidence}
                )
                entity_names_lower.add(target_lower)

            if valid_relation_types and rtype not in valid_relation_types:
                logger.warning(
                    "Unknown relation type %r between %r and %r — remapping to 'RELATED_TO'",
                    rtype, source_lower, target_lower,
                )
                rtype = "RELATED_TO"

            cleaned_relations.append(
                {
                    "source": source_lower,
                    "target": target_lower,
                    "type": rtype,
                    "fact": fact or f"{source_lower} {rtype} {target_lower}",
                    "confidence": confidence,
                }
            )

        # Wire Issue 26: apply entity cap AFTER relation-derived entities are added
        # — previously the cap was applied before relations, allowing relation
        # entities to bypass the limit entirely.
        if len(cleaned_entities) > max_entities:
            logger.debug(
                "Capping entities from %d to %d (max_entities=%d)",
                len(cleaned_entities), max_entities, max_entities,
            )
            cleaned_entities = cleaned_entities[:max_entities]

        return {
            "entities": cleaned_entities,
            "relations": cleaned_relations,
        }
