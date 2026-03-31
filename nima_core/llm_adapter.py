from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from nima_core.llm_client import llm_complete

__all__ = ["NIMALLMAdapter"]


_SYSTEM_PROMPT = """You are a Named Entity Recognition and Relation Extraction system.
Given a text and an ontology (entity types + relation types), extract all entities and relations.

ONTOLOGY:
{ontology_description}

RULES:
1. Only extract entity types and relation types defined in the ontology.
2. Normalize entity names: strip whitespace, use canonical form (e.g., "Jack Ma" not "ma jack").
3. Each entity must have: name, type (from ontology), and optional attributes.
4. Each relation must have: source entity name, target entity name, type (from ontology), and a fact sentence describing the relationship.
5. If no entities or relations are found, return empty lists.
6. Be precise — only extract what is explicitly stated or strongly implied in the text.

Return ONLY valid JSON in this exact format:
{{
  "entities": [
    {{"name": "...", "type": "...", "attributes": {{"key": "value"}}}}
  ],
  "relations": [
    {{"source": "...", "target": "...", "type": "...", "fact": "..."}}
  ]
}}"""

_FALLBACK_ONTOLOGY_DESCRIPTION = (
    "No specific ontology defined. Extract all entities and relations you find."
)


class NIMALLMAdapter:
    def chat_json(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> Dict[str, Any]:
        _ = temperature

        prompt = self._serialize_messages(messages)
        if not prompt:
            raise ValueError("No prompt content provided")

        response = llm_complete(
            prompt=prompt,
            max_tokens=max_tokens,
            system=self._build_system_prompt(messages),
        )
        if not response:
            raise ValueError("Empty response from LLM")

        cleaned_response = response.strip()
        cleaned_response = re.sub(
            r"^```(?:json)?\s*\n?", "", cleaned_response, flags=re.IGNORECASE
        )
        cleaned_response = re.sub(r"\n?```\s*$", "", cleaned_response)
        cleaned_response = cleaned_response.strip()

        try:
            parsed = json.loads(cleaned_response)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Invalid JSON format from LLM: {cleaned_response}"
            ) from exc

        if not isinstance(parsed, dict):
            raise ValueError(
                f"Expected JSON object from LLM, got {type(parsed).__name__}"
            )

        return parsed

    def _build_system_prompt(self, messages: List[Dict[str, str]]) -> str:
        system_parts = []
        for message in messages:
            if str(message.get("role", "")).strip().lower() != "system":
                continue
            content = str(message.get("content", "")).strip()
            if content:
                system_parts.append(content)

        base_prompt = (
            "\n\n".join(system_parts)
            if system_parts
            else _SYSTEM_PROMPT.format(
                ontology_description=_FALLBACK_ONTOLOGY_DESCRIPTION
            )
        )

        return (
            base_prompt
            + "\n\nReturn ONLY valid JSON. Do not include markdown fences, commentary, or extra text."
        )

    def _serialize_messages(self, messages: List[Dict[str, str]]) -> str:
        parts = []
        for message in messages:
            role = str(message.get("role", "user")).strip().lower() or "user"
            content = str(message.get("content", "")).strip()
            if not content:
                continue
            parts.append(f"{role.upper()}:\n{content}")
        return "\n\n".join(parts).strip()
