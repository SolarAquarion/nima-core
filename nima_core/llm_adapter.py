#!/usr/bin/env python3
"""LLM Adapter — Robust LLM client with retry, fallback, and validation.

This module provides a production-ready LLM adapter with:
- Retry with exponential backoff
- Circuit breaker pattern for fault tolerance
- Fallback chain (primary -> fallback -> empty)
- Schema validation with Pydantic models
- Partial completion handling
- Provider-specific configurations

Usage:
    from nima_core.llm_adapter import NIMALLMAdapter

    adapter = NIMALLMAdapter()
    result = adapter.chat_json(messages)

    # Or use the new extract_entities method:
    from nima_core.llm_adapter import LLMClient
    client = LLMClient()
    extraction = client.extract_entities(text, ontology)
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, TypeVar

from pydantic import BaseModel, Field, ValidationError

from nima_core.llm_client import (
    llm_complete,
    llm_complete_with_fallback,
    get_llm_config,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

__all__ = [
    "NIMALLMAdapter",
    "LLMClient",
    "Entity",
    "Relation",
    "ExtractionResult",
    "ResultStatus",
]


class ResultStatus(Enum):
    """Extraction result status."""

    SUCCESS = "success"
    PARTIAL = "partial"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    CIRCUIT_OPEN = "circuit_open"


class LLMError(Exception):
    """Base exception for LLM adapter errors."""

    pass


class Entity(BaseModel):
    """Entity extraction result."""

    name: str = Field(..., min_length=1)
    type: str = Field(..., min_length=1)
    attributes: Dict[str, Any] = Field(default_factory=dict)


class Relation(BaseModel):
    """Relation extraction result."""

    source: str = Field(..., min_length=1)
    target: str = Field(..., min_length=1)
    type: str = Field(..., min_length=1)
    fact: str = Field(default="")


@dataclass
class ExtractionResult:
    """Result of entity/relation extraction."""

    status: ResultStatus
    entities: Optional[List[Entity]] = None
    relations: Optional[List[Relation]] = None
    error: Optional[str] = None
    raw_response: Optional[str] = None
    attempts: int = 0
    latency_ms: float = 0.0

    def __post_init__(self):
        if self.entities is None:
            self.entities = []
        if self.relations is None:
            self.relations = []

    @property
    def is_success(self) -> bool:
        return self.status == ResultStatus.SUCCESS

    @property
    def is_partial(self) -> bool:
        return self.status == ResultStatus.PARTIAL

    @property
    def is_failure(self) -> bool:
        return self.status in (
            ResultStatus.FAILURE,
            ResultStatus.TIMEOUT,
            ResultStatus.CIRCUIT_OPEN,
        )

    @property
    def has_data(self) -> bool:
        return bool(self.entities or self.relations)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "entities": [e.model_dump() for e in self.entities]
            if self.entities
            else [],
            "relations": [r.model_dump() for r in self.relations]
            if self.relations
            else [],
            "error": self.error,
            "attempts": self.attempts,
            "latency_ms": self.latency_ms,
        }


@dataclass
class RetryConfig:
    """Retry configuration."""

    max_attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 10.0
    exponential_base: float = 2.0
    jitter: bool = True


@dataclass
class CircuitBreakerConfig:
    """Circuit breaker configuration."""

    failure_threshold: int = 5
    recovery_timeout: float = 60.0
    half_open_max_calls: int = 3


@dataclass
class ProviderConfig:
    """Provider-specific configuration."""

    name: str
    model: str
    temperature: float = 0.1
    max_tokens: int = 4096
    timeout: int = 30
    system_prompt_template: str = field(default_factory=lambda: _DEFAULT_SYSTEM_PROMPT)


_DEFAULT_SYSTEM_PROMPT = """You are a helpful AI assistant. Extract entities and relations from the text according to the ontology."""


class _CircuitBreaker:
    """Simple circuit breaker for LLM calls."""

    def __init__(self, config: CircuitBreakerConfig):
        self.config = config
        self.failures = 0
        self.last_failure_time: Optional[float] = None
        self.state = "closed"
        self.half_open_calls = 0

    def can_execute(self) -> bool:
        if self.state == "closed":
            return True
        if self.state == "open":
            if (
                time.time() - (self.last_failure_time or 0)
                >= self.config.recovery_timeout
            ):
                self.state = "half_open"
                self.half_open_calls = 0
                return True
            return False
        if self.state == "half_open":
            return self.half_open_calls < self.config.half_open_max_calls
        return True

    def record_success(self):
        if self.state == "half_open":
            self.half_open_calls += 1
            if self.half_open_calls >= self.config.half_open_max_calls:
                self.state = "closed"
                self.failures = 0
        else:
            self.failures = max(0, self.failures - 1)

    def record_failure(self):
        self.failures += 1
        self.last_failure_time = time.time()
        if self.failures >= self.config.failure_threshold:
            self.state = "open"


class LLMClient:
    """Robust LLM client with retry, fallback, and validation."""

    def __init__(
        self,
        primary_config: Optional[ProviderConfig] = None,
        fallback_config: Optional[ProviderConfig] = None,
        retry_config: Optional[RetryConfig] = None,
        circuit_config: Optional[CircuitBreakerConfig] = None,
    ):
        self.primary_config = primary_config or self._default_config()
        self.fallback_config = fallback_config
        self.retry_config = retry_config or RetryConfig()
        self.circuit = _CircuitBreaker(circuit_config or CircuitBreakerConfig())

    def _default_config(self) -> ProviderConfig:
        """Get default provider configuration from environment."""
        config = get_llm_config()
        if config:
            return ProviderConfig(
                name=config.get("provider", "openai"),
                model=config.get("model", "gpt-4"),
            )
        return ProviderConfig(name="openai", model="gpt-4")

    def _calculate_delay(self, attempt: int) -> float:
        """Calculate retry delay with exponential backoff."""
        return min(
            self.retry_config.base_delay
            * (self.retry_config.exponential_base**attempt),
            self.retry_config.max_delay,
        )

    def _execute_with_retry(
        self, func: Callable[[], Optional[str]], description: str = "LLM call"
    ) -> tuple[Optional[str], int, float]:
        """Execute function with retry logic."""
        start_time = time.time()

        for attempt in range(self.retry_config.max_attempts):
            try:
                result = func()
                if result:
                    latency = (time.time() - start_time) * 1000
                    return result, attempt + 1, latency
            except Exception as e:
                logger.warning(f"{description} failed (attempt {attempt + 1}): {e}")
                if attempt < self.retry_config.max_attempts - 1:
                    time.sleep(self._calculate_delay(attempt))

        latency = (time.time() - start_time) * 1000
        return None, self.retry_config.max_attempts, latency

    def _call_llm(
        self, prompt: str, system: str, config: ProviderConfig
    ) -> Optional[str]:
        """Make LLM call with specific config."""
        return llm_complete(
            prompt=prompt,
            model=config.model,
            max_tokens=config.max_tokens,
            timeout=config.timeout,
            system=system,
        )

    def _clean_response(self, response: str) -> str:
        """Clean JSON response by removing wrappers and recovering the JSON body.

        Handles markdown fences, <think> blocks, and preamble text.
        """
        cleaned = response.strip()
        # Strip <think> blocks (MiniMax M2.7)
        cleaned = re.sub(r'<think>.*?</think>', '', cleaned, flags=re.DOTALL | re.IGNORECASE)
        # Strip markdown code fences

        # 1. Strip markdown fences FIRST
        cleaned = re.sub(r"^```(?:json)?\s*\n?", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\n?```\s*$", "", cleaned)

        # 2. Try parsing as-is
        try:
            json.loads(cleaned)
            return cleaned.strip()
        except Exception:
            pass

        # 3. Only on parse failure: replace bare undefined tokens (not inside quotes)
        cleaned = re.sub(r'(?<!["\w])undefined(?!["\w])', 'null', cleaned)

        # 4. Re-try after replacement
        try:
            json.loads(cleaned)
            return cleaned.strip()
        except Exception:
            pass

        # 5. Truncation recovery: if JSON starts with { or [ but is missing
        # closing delimiters, attempt to append common suffixes (small models
        # often hit token limits mid-object).
        if cleaned.startswith("{") and cleaned.count("{") > cleaned.count("}"):
            for suffix in ["}]}", "}]", "}"]:
                try:
                    json.loads(cleaned + suffix)
                    cleaned = cleaned + suffix
                    break
                except (json.JSONDecodeError, ValueError):
                    continue
        elif cleaned.startswith("[") and cleaned.count("[") > cleaned.count("]"):
            for suffix in ["]}", "]"]:
                try:
                    json.loads(cleaned + suffix)
                    cleaned = cleaned + suffix
                    break
                except (json.JSONDecodeError, ValueError):
                    continue

        # If truncation recovery produced valid JSON, return immediately
        # so step 6 doesn't slice a valid array into an object.
        try:
            json.loads(cleaned)
            return cleaned.strip()
        except Exception:
            pass

        # 6. If provider prepended preamble text before JSON, recover the first
        # top-level JSON by slicing from the first '{' to the last '}'.
        first = cleaned.find("{")
        last = cleaned.rfind("}")
        if first != -1 and last != -1 and last > first:
            candidate = cleaned[first:last + 1].strip()
            if candidate:
                cleaned = candidate

        return cleaned.strip()

    def _parse_and_validate(self, response: str) -> ExtractionResult:
        """Parse and validate LLM response."""
        cleaned = self._clean_response(response)

        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            return ExtractionResult(
                status=ResultStatus.FAILURE,
                error=f"Invalid JSON: {cleaned[:200]}",
                raw_response=response,
            )

        if not isinstance(data, dict):
            return ExtractionResult(
                status=ResultStatus.FAILURE,
                error=f"Expected dict, got {type(data).__name__}",
                raw_response=response,
            )

        entities = []
        relations = []
        errors = []

        for entity_data in data.get("entities", []):
            try:
                entities.append(Entity(**entity_data))
            except ValidationError as e:
                errors.append(f"Invalid entity: {e}")

        for relation_data in data.get("relations", []):
            try:
                relations.append(Relation(**relation_data))
            except ValidationError as e:
                errors.append(f"Invalid relation: {e}")

        if errors and not (entities or relations):
            return ExtractionResult(
                status=ResultStatus.FAILURE,
                error="; ".join(errors),
                raw_response=response,
            )

        status = ResultStatus.PARTIAL if errors else ResultStatus.SUCCESS

        return ExtractionResult(
            status=status,
            entities=entities,
            relations=relations,
            error="; ".join(errors) if errors else None,
            raw_response=response,
        )

    def extract_entities(
        self, text: str, ontology: Optional[Dict] = None
    ) -> ExtractionResult:
        """Extract entities and relations from text."""
        if not self.circuit.can_execute():
            return ExtractionResult(
                status=ResultStatus.CIRCUIT_OPEN,
                error="Circuit breaker is open - LLM temporarily unavailable",
            )

        system = self._build_system_prompt(ontology)

        response, attempts, latency = self._execute_with_retry(
            lambda: self._call_llm(text, system, self.primary_config),
            "Primary LLM extraction",
        )

        if response is None and self.fallback_config:
            fallback_config = self.fallback_config
            response, fallback_attempts, fallback_latency = self._execute_with_retry(
                lambda: self._call_llm(text, system, fallback_config),
                "Fallback LLM extraction",
            )
            attempts += fallback_attempts
            latency += fallback_latency

        if response is None:
            response = llm_complete_with_fallback(text, system=system)
            if response:
                attempts += 1

        if response is None:
            self.circuit.record_failure()
            return ExtractionResult(
                status=ResultStatus.FAILURE,
                error="All LLM attempts failed",
                attempts=attempts,
                latency_ms=latency,
            )

        result = self._parse_and_validate(response)
        result.attempts = attempts
        result.latency_ms = latency

        if result.is_success or result.is_partial:
            self.circuit.record_success()
        else:
            self.circuit.record_failure()

        return result

    def _build_system_prompt(self, ontology: Optional[Dict] = None) -> str:
        """Build system prompt with ontology."""
        if ontology:
            ontology_desc = json.dumps(ontology, indent=2)
        else:
            ontology_desc = "Extract all entities and relations you find."

        return f"""You are a Named Entity Recognition and Relation Extraction system.

ONTOLOGY:
{ontology_desc}

RULES:
1. Only extract entity types and relation types defined in the ontology.
2. Normalize entity names: strip whitespace, use canonical form.
3. Each entity must have: name, type, and optional attributes.
4. Each relation must have: source, target, type, and fact sentence.
5. If no entities or relations found, return empty lists.

Return ONLY valid JSON:
{{
  "entities": [{{"name": "...", "type": "...", "attributes": {{}}}}],
  "relations": [{{"source": "...", "target": "...", "type": "...", "fact": "..."}}]
}}"""

    def chat_json(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 4096,  # restored from 2048 — 2048 risks truncating JSON and causing parse failures on larger ontologies
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Pass messages to the LLM as a proper chat completion and return parsed JSON.

        Separates system and non-system messages so the NER ontology prompt is sent
        as the actual system role, not buried in user content.  Previously the method
        collapsed all messages into one string and routed through extract_entities(ontology=None),
        which meant the ontology was ignored and the model used a generic system prompt.

        Args:
            messages: List of message dicts with 'role' and 'content'
            temperature: Sampling temperature (informational; llm_complete uses provider default)
            max_tokens: Maximum tokens to generate
            model: Optional model override
        """
        from nima_core.llm_client import llm_complete

        system_parts: List[str] = []
        user_parts: List[str] = []
        for message in messages:
            role = str(message.get("role", "user")).strip().lower()
            content = str(message.get("content", "")).strip()
            if not content:
                continue
            if role == "system":
                system_parts.append(content)
            else:
                user_parts.append(content)

        system_content = "\n\n".join(system_parts) if system_parts else None
        user_content = "\n\n".join(user_parts) if user_parts else ""

        response, _attempts, _latency = self._execute_with_retry(
            lambda: llm_complete(
                prompt=user_content,
                model=model,
                max_tokens=max_tokens,
                timeout=90,
                system=system_content,
            ),
            "chat_json LLM call",
        )

        if response is None:
            raise ValueError("LLM returned no response")

        result = self._parse_and_validate(response)

        if result.is_success or result.is_partial:
            return {
                "entities": [e.model_dump() for e in result.entities]
                if result.entities
                else [],
                "relations": [r.model_dump() for r in result.relations]
                if result.relations
                else [],
            }

        raise ValueError(f"LLM extraction failed: {result.error}")

    def _extract_with_model(self, prompt: str, model: str) -> ExtractionResult:
        """Extract using a specific model directly."""
        try:
            from nima_core.llm_client import llm_complete
            
            response = llm_complete(
                prompt=prompt,
                model=model,
                max_tokens=4096,
                timeout=60,
                system="You are a named entity extraction system. Extract entities and relations from text. Output only valid JSON.",
            )
            if response:
                result = self._parse_and_validate(response)
                return result
            return ExtractionResult(status=ResultStatus.FAILURE, error="No response from model")
        except Exception as e:
            logger.debug(f"Model-specific extraction failed: {e}")
            return ExtractionResult(status=ResultStatus.FAILURE, error=str(e))


# Backwards compatibility - NIMALLMAdapter is the main entry point
NIMALLMAdapter = LLMClient
