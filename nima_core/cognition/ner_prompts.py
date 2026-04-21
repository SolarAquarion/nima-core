"""NER Prompts — shared prompt templates for entity and relation extraction."""

# Unified system prompt — always includes confidence scoring.
# {max_entities} is filled in by NERExtractor based on caller config.
SYSTEM_PROMPT = """Extract named entities and relations from the text below using only the types defined in the ontology.

ONTOLOGY:
{ontology_description}

RULES:
1. Use only entity/relation types from the ontology. Remap unknowns to Concept / RELATED_TO.
2. Normalize names: strip whitespace, use canonical lowercase form ("jack ma" not "ma jack").
3. Assign confidence (0.0-1.0) to every item:
   0.9-1.0 = explicitly stated and unambiguous
   0.7-0.89 = strongly implied
   0.5-0.69 = inferred with some uncertainty
   <0.5 = skip — do not include
4. Return at most {max_entities} entities, highest-confidence first.
5. Return empty lists if nothing qualifies.

Return ONLY valid JSON — no prose, no markdown:
{{"entities":[{{"name":"...","type":"...","confidence":0.95}}],"relations":[{{"source":"...","target":"...","type":"...","confidence":0.9,"fact":"..."}}]}}"""

USER_PROMPT = """Text:
{text}"""

# Legacy alias kept for any code that imports it by name.
SYSTEM_PROMPT_WITH_CONFIDENCE = SYSTEM_PROMPT

__all__ = [
    "SYSTEM_PROMPT",
    "USER_PROMPT",
    "SYSTEM_PROMPT_WITH_CONFIDENCE",
]
