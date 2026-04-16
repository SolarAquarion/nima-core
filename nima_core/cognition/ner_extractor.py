"""
NER/RE Extractor — entity and relation extraction via local LLM

Replaces Zep Cloud's built-in NER/RE pipeline.
Uses LLMClient.chat_json() with a structured prompt to extract
entities and relations from text chunks, guided by the graph's ontology.
"""

import logging
from importlib import import_module
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from nima_core.cognition.ner_prompts import SYSTEM_PROMPT, SYSTEM_PROMPT_WITH_CONFIDENCE, USER_PROMPT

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

    def __init__(self, llm_client: Optional[Any] = None, max_retries: int = 2):
        if llm_client is not None:
            self.llm = llm_client
        else:
            self.llm = import_module("nima_core.llm_adapter").NIMALLMAdapter()
        self.max_retries = max_retries

    def extract(self, text: str, ontology: Dict[str, Any], model: Optional[str] = None) -> Dict[str, Any]:
        """
        Extract entities and relations from text, guided by ontology.

        Args:
            text: Input text chunk
            ontology: Dict with 'entity_types' and 'relation_types' from graph
            model: Optional model override (e.g., 'kimi/kimi-code' for faster inference)

        Returns:
            Dict with 'entities' and 'relations' lists:
            {
                "entities": [{"name": str, "type": str, "attributes": dict}],
                "relations": [{"source": str, "target": str, "type": str, "fact": str}]
            }
        """
        if not text or not text.strip():
            return {"entities": [], "relations": []}

        ontology_desc = self._format_ontology(ontology)
        system_msg = SYSTEM_PROMPT.format(ontology_description=ontology_desc)
        user_msg = USER_PROMPT.format(text=text.strip())


        messages = [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ]

        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                result = self.llm.chat_json(
                    messages=messages,
                    temperature=0.1,
                    max_tokens=4096,
                    model=model,
                )
                return self._validate_and_clean(result, ontology)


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

    def extract_with_confidence(
        self,
        text: str,
        ontology: Dict[str, Any],
        model: Optional[str] = None,
        min_confidence: float = 0.0,
    ) -> Dict[str, Any]:
        """Extract entities and relations with per-item confidence scores.

        Uses SYSTEM_PROMPT_WITH_CONFIDENCE so the LLM emits a confidence
        field (0.0–1.0) on every entity and relation.  Items below
        *min_confidence* are dropped before returning.

        Args:
            text: Input text chunk.
            ontology: Dict with 'entity_types' and 'relation_types'.
            model: Optional model override.
            min_confidence: Drop items whose confidence < this threshold.

        Returns:
            Same shape as extract() but each item carries a 'confidence' key.
        """
        if not text or not text.strip():
            return {"entities": [], "relations": []}

        ontology_desc = self._format_ontology(ontology)
        system_msg = SYSTEM_PROMPT_WITH_CONFIDENCE.format(ontology_description=ontology_desc)
        user_msg = USER_PROMPT.format(text=text.strip())

        messages = [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_msg},
        ]

        last_error = None
        for attempt in range(self.max_retries + 1):
            try:
                result = self.llm.chat_json(
                    messages=messages,
                    temperature=0.1,
                    max_tokens=4096,
                    model=model,
                )
                cleaned = self._validate_and_clean(result, ontology)

                if min_confidence > 0.0:
                    cleaned["entities"] = [
                        e for e in cleaned["entities"]
                        if float(e.get("confidence", 1.0)) >= min_confidence
                    ]
                    cleaned["relations"] = [
                        r for r in cleaned["relations"]
                        if float(r.get("confidence", 1.0)) >= min_confidence
                    ]

                return cleaned

            except ValueError as e:
                last_error = e
                logger.warning(
                    "extract_with_confidence failed (attempt %d): invalid JSON — %s",
                    attempt + 1, e,
                )
            except Exception as e:
                last_error = e
                logger.error("extract_with_confidence error: %s", e)
                if attempt >= self.max_retries:
                    break

        logger.error(
            "extract_with_confidence failed after %d attempts: %s",
            self.max_retries + 1, last_error,
        )
        return {"entities": [], "relations": []}

    def _format_ontology(self, ontology: Dict[str, Any]) -> str:
        """Format ontology dict into readable text for the LLM prompt."""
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
        self, result: Dict[str, Any], ontology: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Validate and normalize LLM output."""
        entities = result.get("entities", [])
        relations = result.get("relations", [])

        # Get valid type names from ontology (with lowercase→canonical map for case-insensitive lookup)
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

        # Clean entities
        # Ground truth uses LOWERCASE entity names, so we lowercase
        cleaned_entities = []
        seen_names = set()
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            name = str(entity.get("name", "")).strip()
            etype = str(entity.get("type", "Entity")).strip()
            if not name:
                continue

            # Deduplicate by lowercase name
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
                    "name": name_lower,  # LOWERCASE to match ground truth
                    "type": etype,
                    "attributes": entity.get("attributes", {}),
                    "confidence": entity.get("confidence", 1.0),
                }
            )

        # Clean relations
        # Uppercase relation types, lowercase entity references
        cleaned_relations = []
        entity_names_lower = {e["name"].lower() for e in cleaned_entities}
        for relation in relations:
            if not isinstance(relation, dict):
                continue
            source = str(relation.get("source", "")).strip()
            target = str(relation.get("target", "")).strip()
            rtype = str(relation.get("type", "RELATED_TO")).strip().upper().replace(" ", "_")
            fact = str(relation.get("fact", "")).strip()

            if not source or not target:
                continue

            source_lower = source.lower()
            target_lower = target.lower()

            # Add missing entities
            if source_lower not in entity_names_lower:
                cleaned_entities.append(
                    {"name": source_lower, "type": "Entity", "attributes": {}}
                )
                entity_names_lower.add(source_lower)

            if target_lower not in entity_names_lower:
                cleaned_entities.append(
                    {"name": target_lower, "type": "Entity", "attributes": {}}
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
                    "type": rtype,  # UPPERCASE
                    "fact": fact or f"{source_lower} {rtype} {target_lower}",
                    "confidence": relation.get("confidence", 1.0),
                }
            )

        return {
            "entities": cleaned_entities,
            "relations": cleaned_relations,
        }
