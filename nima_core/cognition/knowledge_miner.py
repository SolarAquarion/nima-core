"""
NER/RE Extractor — entity and relation extraction via local LLM

Replaces Zep Cloud's built-in NER/RE pipeline.
Uses LLMClient.chat_json() with a structured prompt to extract
entities and relations from text chunks, guided by the graph's ontology.
"""

import logging
import re
from importlib import import_module
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Set

logger = logging.getLogger("mirofish.ner_extractor")

__all__ = [
    "KnowledgeEntity",
    "KnowledgeRelation",
    "KnowledgeExtractionResult",
    "KnowledgeMiner",
]


@dataclass
class KnowledgeEntity:
    name: str
    entity_type: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0


@dataclass
class KnowledgeRelation:
    source: str
    target: str
    relation_type: str
    fact: str = ""


@dataclass
class KnowledgeExtractionResult:
    entities: list[KnowledgeEntity] = field(default_factory=list)
    relations: list[KnowledgeRelation] = field(default_factory=list)


# System prompt template for NER/RE extraction
_SYSTEM_PROMPT = """You are a Named Entity Recognition and Relation Extraction system.
Given a text and an ontology (entity types + relation types), extract all entities and relations.

STANDARD NER TYPES:
- Person: Individual humans (first/last name, handles like @username)
- Organization: Companies, teams, open source projects, institutions
- Location: Cities, countries, venues, virtual spaces (e.g., GitHub, Slack)

DOMAIN TYPES (NIMA-specific):
- Agent: AI agents or bots (NIMA, Nova, Celeste, sub-agents, hive members)
- Project: Named initiatives, codebases, products
- Concept: Abstract technical or philosophical ideas
- Emotion: Affective states (excitement, frustration, pride, etc.)
- Event: Discrete occurrences (conversations, deployments, meetings)

RELATION TYPES:
- KNOWS: Personal/social relationship between people or agents
- WORKS_ON: Active involvement in a project
- PART_OF: Hierarchical membership
- DISCUSSES: Conversation directed at a concept or project
- TRIGGERED: Event caused an emotional state
- EXPERIENCED: Person/agent participated in an event
- COLLABORATED_WITH: Two agents/people worked together
- AFFILIATED_WITH: Person belongs to an organization
- LOCATED_AT: Person/Organization is located in a location
- MEMBER_OF: Person is a member of an organization
- RELATED_TO: Generic conceptual association

RULES:
1. Extract BOTH standard NER types (Person, Organization, Location) AND domain types
2. Normalize entity names: strip whitespace, lowercase for storage
3. Extract Person entities as they appear (preserve original casing for display)
4. Include confidence score (0.0-1.0) for each entity - use lower confidence for uncertain extractions
5. If all confidence scores are 1.0, set all to 1.0 (means no scoring was provided)
6. Each entity must have: name, type, optional attributes, confidence
7. Each relation must have: source entity name, target entity name, type, fact sentence
8. Only extract what is explicitly stated or strongly implied in the text
9. Entity must appear verbatim in source text - do NOT hallucinate

Return ONLY valid JSON in this exact format:
{{
  "entities": [
    {{"name": "...", "type": "...", "attributes": {{"key": "value"}}, "confidence": 0.95}}
  ],
  "relations": [
    {{"source": "...", "target": "...", "type": "...", "fact": "..."}}
  ]
}}"""

_USER_PROMPT = """Extract entities and relations from the following text:

{text}"""


class KnowledgeMiner:
    """Extract entities and relations from text using local LLM."""

    def __init__(self, llm_client: Optional[Any] = None, max_retries: int = 2):
        if llm_client is not None:
            self.llm = llm_client
        else:  # pragma: no cover - adapter provided in parallel task
            self.llm = import_module("nima_core.llm_adapter").NIMALLMAdapter()
        self.max_retries = max_retries

    def extract(
        self,
        text: str,
        ontology: Dict[str, Any],
        source: Optional[str] = None,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Extract entities and relations from text, guided by ontology.

        Args:
            text: Input text chunk
            ontology: Dict with 'entity_types' and 'relation_types' from graph
            source: Optional source label (e.g. "user", "agent:david") — stored in extraction metadata
            timestamp: Optional ISO timestamp — stored in extraction metadata

        Returns:
            Dict with 'entities' and 'relations' lists, plus metadata:
            {
                "entities": [{"name": str, "type": str, "attributes": dict}],
                "relations": [{"source": str, "target": str, "type": str, "fact": str}],
                "filtered_count": int,  # entities removed by anti-hallucination check
                "source": str,  # provenance preserved
                "timestamp": str,  # provenance preserved
            }
        """
        if not text or not text.strip():
            return {
                "entities": [],
                "relations": [],
                "filtered_count": 0,
                "source": source,
                "timestamp": timestamp,
            }

        # Format ontology into the prompt (append to system prompt)
        formatted_ontology = self._format_ontology(ontology)
        system_msg = _SYSTEM_PROMPT + "\n\n" + formatted_ontology
        user_msg = _USER_PROMPT.format(text=text.strip())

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
                )
                return self._validate_and_clean(
                    result,
                    ontology,
                    source_text=text.strip(),
                    source=source,
                    timestamp=timestamp,
                )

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
        return {
            "entities": [],
            "relations": [],
            "filtered_count": 0,
            "source": source,
            "timestamp": timestamp,
        }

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

    def _extract_surface_forms(self, text: str) -> Set[str]:
        """Extract capitalized noun phrases and names from source text.

        This builds a surface-form dictionary for anti-hallucination validation.
        Only entities whose canonical name appears verbatim in source text will be allowed.

        Args:
            text: Source text to extract surface forms from

        Returns:
            Set of lowercase surface forms found in the text
        """
        if not text:
            return set()

        text_lower = text.lower()
        surface_forms: Set[str] = set()

        # Extract capitalized words (potential names, organizations, locations)
        # Match: "David", "NIMA", "San Francisco", "GitHub", etc.
        capitalized_pattern = r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b"
        for match in re.finditer(capitalized_pattern, text):
            surface_forms.add(match.group(0).lower())

        # Also extract all-lowercase words that appear in the text
        # (handles cases where LLM might lowercase for storage)
        word_pattern = r"\b[a-z]{2,}\b"
        for match in re.finditer(word_pattern, text_lower):
            surface_forms.add(match.group(0))

        return surface_forms

    def _validate_person_name_in_source(
        self, name: str, source_surface_forms: Set[str]
    ) -> bool:
        """Validate that at least one name component (first or last) appears in source text.

        Args:
            name: Full person name
            source_surface_forms: Set of surface forms extracted from source

        Returns:
            True if at least one name component appears in source
        """
        name_parts = name.strip().split()
        if not name_parts:
            return False

        # Check first name
        first_name = name_parts[0].lower()
        if first_name in source_surface_forms:
            return True

        # Check last name (if exists)
        if len(name_parts) > 1:
            last_name = name_parts[-1].lower()
            if last_name in source_surface_forms:
                return True

        return False

    def _validate_and_clean(
        self,
        result: Dict[str, Any],
        ontology: Dict[str, Any],
        source_text: str = "",
        source: Optional[str] = None,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Validate and normalize LLM output, with anti-hallucination filtering and metadata preservation."""
        entities = result.get("entities", [])
        relations = result.get("relations", [])

        source_surface_forms: Set[str] = set()
        if source_text:
            source_surface_forms = self._extract_surface_forms(source_text)

        source_lower = source_text.lower() if source_text else ""

        # Get valid type names from ontology
        valid_entity_types = set()
        for et in ontology.get("entity_types", []):
            if isinstance(et, dict):
                valid_entity_types.add(et.get("name", "").strip())
            else:
                valid_entity_types.add(str(et).strip())

        valid_relation_types = set()
        for rt in ontology.get("relation_types", ontology.get("edge_types", [])):
            if isinstance(rt, dict):
                valid_relation_types.add(rt.get("name", "").strip())
            else:
                valid_relation_types.add(str(rt).strip())

        # Clean entities
        cleaned_entities = []
        seen_names = set()
        all_confidence_one = True
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            name = str(entity.get("name", "")).strip()
            etype = str(entity.get("type", "Entity")).strip()
            if not name:
                continue

            # Get confidence score (guard against non-numeric values)
            try:
                confidence = float(entity.get("confidence", 1.0))
            except (TypeError, ValueError):
                confidence = 1.0
            confidence = max(0.0, min(1.0, confidence))
            if confidence < 1.0:
                all_confidence_one = False

            # Skip hallucinated entities - must appear in source text
            # Only for NER types (Person, Organization, Location)
            if source_lower and etype in ("Person", "Organization", "Location"):
                name_for_check = name.lower().strip()
                # Handle possessives (David's -> david)
                name_for_check = name_for_check.replace("'s", "").replace("'", "")

                if name_for_check and name_for_check not in source_lower:
                    logger.info(
                        f"Filtered hallucinated entity: {name} ({etype}) not in source text"
                    )
                    continue

                # For Person entities, validate that at least one name component appears
                if etype == "Person" and source_surface_forms:
                    if not self._validate_person_name_in_source(
                        name, source_surface_forms
                    ):
                        logger.info(
                            f"Filtered hallucinated Person: {name} - no name component in source"
                        )
                        continue

            # Deduplicate by normalized name
            name_lower = name.lower()
            if name_lower in seen_names:
                continue
            seen_names.add(name_lower)

            # If ontology has types, warn but keep entities with unknown types
            if valid_entity_types and etype not in valid_entity_types:
                logger.debug(
                    f"Entity '{name}' has type '{etype}' not in ontology, keeping anyway"
                )

            # If all confidences are 1.0, treat as "no scoring provided"
            if all_confidence_one:
                confidence = 1.0

            cleaned_entities.append(
                {
                    "name": name,
                    "type": etype,
                    "attributes": entity.get("attributes", {}),
                    "confidence": confidence,
                }
            )

        # Clean relations
        cleaned_relations = []
        entity_names_lower = {e["name"].lower() for e in cleaned_entities}
        for relation in relations:
            if not isinstance(relation, dict):
                continue
            relation_source = str(relation.get("source", "")).strip()
            target = str(relation.get("target", "")).strip()
            rtype = str(relation.get("type", "RELATED_TO")).strip()
            fact = str(relation.get("fact", "")).strip()

            if not relation_source or not target:
                continue

            # Ensure source and target entities exist
            # (they might not if LLM hallucinated a relation without the entity)
            if relation_source.lower() not in entity_names_lower:
                cleaned_entities.append(
                    {
                        "name": relation_source,
                        "type": "Entity",
                        "attributes": {},
                    }
                )
                entity_names_lower.add(relation_source.lower())

            if target.lower() not in entity_names_lower:
                cleaned_entities.append(
                    {
                        "name": target,
                        "type": "Entity",
                        "attributes": {},
                    }
                )
                entity_names_lower.add(target.lower())

            cleaned_relations.append(
                {
                    "source": relation_source,
                    "target": target,
                    "type": rtype,
                    "fact": fact or f"{relation_source} {rtype} {target}",
                }
            )

        filtered_count = len(entities) - len(cleaned_entities)

        return {
            "entities": cleaned_entities,
            "relations": cleaned_relations,
            "filtered_count": filtered_count,
            "source": source,
            "timestamp": timestamp,
        }
