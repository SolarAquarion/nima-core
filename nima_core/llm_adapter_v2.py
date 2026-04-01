#!/usr/bin/env python3
"""LLM Adapter V2 — Robust LLM client with retry, fallback, and validation.

Key improvements over V1:
- Explicit contract with Pydantic models
- Retry with exponential backoff
- Circuit breaker pattern
- Fallback chain (primary → fallback → empty)
- Partial completion handling
- Schema validation
- Provider-specific configurations

Usage:
    from nima_core.llm_adapter_v2 import LLMClient, ExtractionResult

    client = LLMClient()
    result = client.extract_entities(text, ontology)

    if result.is_success:
        process(result.entities, result.relations)
    elif result.is_partial:
        # Handle partial data
        process_partial(result.entities)
    else:
        # Handle failure gracefully
        logger.warning(f"Extraction failed: {result.error}")
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, TypeVar, Union

from pydantic import BaseModel, Field, ValidationError

from nima_core.llm_client import (
    llm_complete,
    llm_complete_with_fallback,
    get_llm_config,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class ResultStatus(Enum):
    """Extraction result status."""

    SUCCESS = "success"
    PARTIAL = "partial"  # Some data extracted but incomplete
    FAILURE = "failure"
    TIMEOUT = "timeout"
    CIRCUIT_OPEN = "circuit_open"


class LLMError(Exception):
    """Base exception for LLM adapter errors."""

    pass


class SchemaValidationError(LLMError):
    """Raised when LLM output doesn't match expected schema."""

    pass


class TimeoutError(LLMError):
    """Raised when LLM call times out."""

    pass


class CircuitOpenError(LLMError):
    """Raised when circuit breaker is open."""

    pass


class Entity(BaseModel):
    """Entity extraction result."""

    name: str = Field(..., min_length=1, description="Entity name")
    type: str = Field(..., min_length=1, description="Entity type from ontology")
    attributes: Dict[str, Any] = Field(
        default_factory=dict, description="Optional attributes"
    )


class Relation(BaseModel):
    """Relation extraction result."""

    source: str = Field(..., min_length=1, description="Source entity name")
    target: str = Field(..., min_length=1, description="Target entity name")
    type: str = Field(..., min_length=1, description="Relation type from ontology")
    fact: str = Field(default="", description="Fact sentence describing relationship")


class ExtractionResult:
    """Result of entity/relation extraction."""

    def __init__(
        self,
        status: ResultStatus,
        entities: List[Entity] = None,
        relations: List[Relation] = None,
        error: Optional[str] = None,
        raw_response: Optional[str] = None,
        attempts: int = 0,
        latency_ms: float = 0.0,
    ):
        self.status = status
        self.entities = entities or []
        self.relations = relations or []
        self.error = error
        self.raw_response = raw_response
        self.attempts = attempts
        self.latency_ms = latency_ms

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
            "entities": [e.model_dump() for e in self.entities],
            "relations": [r.model_dump() for r in self.relations],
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
    system_prompt_template: str = """You are a Named Entity Recognition and Relation Extraction system.
Given a text and an ontology, extract all entities and relations.

ONTOLOGY:
{ontology_description}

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


class CircuitBreaker:
    """Simple circuit breaker for LLM calls."""

    def __init__(self, config: CircuitBreakerConfig):
        self.config = config
        self.failures = 0
        self.last_failure_time: Optional[float] = None
        self.state = "closed"  # closed, open, half_open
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
        self.circuit = CircuitBreaker(circuit_config or CircuitBreakerConfig())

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
        """Calculate retry delay with exponential backoff and jitter."""
        delay = min(
            self.retry_config.base_delay
            * (self.retry_config.exponential_base**attempt),
            self.retry_config.max_delay,
        )
        if self.retry_config.jitter:
            import random

            delay *= 0.5 + random.random()
        return delay

    def _execute_with_retry(
        self, func: Callable[[], Optional[str]], description: str = "LLM call"
    ) -> tuple[Optional[str], int, float]:
        """Execute function with retry logic."""
        start_time = time.time()
        last_error = None

        for attempt in range(self.retry_config.max_attempts):
            try:
                result = func()
                if result:
                    latency = (time.time() - start_time) * 1000
                    return result, attempt + 1, latency
            except Exception as e:
                last_error = e
                logger.warning(f"{description} failed (attempt {attempt + 1}): {e}")

                if attempt < self.retry_config.max_attempts - 1:
                    delay = self._calculate_delay(attempt)
                    time.sleep(delay)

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

    def _build_system_prompt(self, ontology: Optional[Dict] = None) -> str:
        """Build system prompt with ontology."""
        if ontology:
            ontology_desc = json.dumps(ontology, indent=2)
        else:
            ontology_desc = "Extract all entities and relations you find."

        return self.primary_config.system_prompt_template.format(
            ontology_description=ontology_desc
        )

    def _clean_json_response(self, response: str) -> str:
        """Clean JSON response by removing markdown fences."""
        cleaned = response.strip()
        cleaned = re.sub(r"^```(?:json)?\s*\n?", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\n?```\s*$", "", cleaned)
        return cleaned.strip()

    def _extract_partial_json(self, response: str) -> Optional[Dict]:
        """Try to extract valid JSON from partial/incomplete response."""
        # Try to find JSON object boundaries
        try:
            # Look for the outermost braces
            start = response.find("{")
            end = response.rfind("}")
            if start != -1 and end != -1 and end > start:
                return json.loads(response[start : end + 1])
        except json.JSONDecodeError:
            pass

        # Try line-by-line recovery for entities
        try:
            entities = []
            for line in response.split("\n"):
                if '"name"' in line and '"type"' in line:
                    # Try to extract entity from malformed line
                    match = re.search(
                        r'"name"\s*:\s*"([^"]+)".*?"type"\s*:\s*"([^"]+)"', line
                    )
                    if match:
                        entities.append(
                            {
                                "name": match.group(1),
                                "type": match.group(2),
                                "attributes": {},
                            }
                        )
            if entities:
                return {"entities": entities, "relations": []}
        except Exception:
            pass

        return None

    def _parse_and_validate(self, response: str) -> ExtractionResult:
        """Parse and validate LLM response."""
        cleaned = self._clean_json_response(response)

        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            # Try partial extraction
            data = self._extract_partial_json(cleaned)
            if data is None:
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

        # Validate entities
        for entity_data in data.get("entities", []):
            try:
                entities.append(Entity(**entity_data))
            except ValidationError as e:
                errors.append(f"Invalid entity: {e}")

        # Validate relations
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
        self,
        text: str,
        ontology: Optional[Dict] = None,
    ) -> ExtractionResult:
        """
        Extract entities and relations from text.

        Args:
            text: Input text to analyze
            ontology: Optional ontology defining entity/relation types

        Returns:
            ExtractionResult with entities, relations, and status
        """
        if not self.circuit.can_execute():
            return ExtractionResult(
                status=ResultStatus.CIRCUIT_OPEN,
                error="Circuit breaker is open - LLM temporarily unavailable",
            )

        system_prompt = self._build_system_prompt(ontology)

        # Try primary config
        def try_primary():
            return self._call_llm(text, system_prompt, self.primary_config)

        response, attempts, latency = self._execute_with_retry(
            try_primary, "Primary LLM extraction"
        )

        # Try fallback if primary failed
        if response is None and self.fallback_config:

            def try_fallback():
                return self._call_llm(text, system_prompt, self.fallback_config)

            response, fallback_attempts, fallback_latency = self._execute_with_retry(
                try_fallback, "Fallback LLM extraction"
            )
            attempts += fallback_attempts
            latency += fallback_latency

        # Try generic fallback
        if response is None:
            response = llm_complete_with_fallback(text, system=system_prompt)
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

        # Parse and validate
        result = self._parse_and_validate(response)
        result.attempts = attempts
        result.latency_ms = latency

        # Update circuit breaker
        if result.is_success or result.is_partial:
            self.circuit.record_success()
        else:
            self.circuit.record_failure()

        return result

    def chat_json(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> Dict[str, Any]:
        """
        Backwards-compatible chat_json interface.

        Maintains compatibility with old NIMALLMAdapter.chat_json() signature.
        """
        # Serialize messages
        parts = []
        system_content = ""
        for message in messages:
            role = str(message.get("role", "user")).strip().lower()
            content = str(message.get("content", "")).strip()
            if not content:
                continue
            if role == "system":
                system_content = content
            else:
                parts.append(f"{role.upper()}: {content}")

        prompt = "\n\n".join(parts)

        result = self.extract_entities(prompt, None)

        if result.is_success or result.is_partial:
            return {
                "entities": [e.model_dump() for e in result.entities],
                "relations": [r.model_dump() for r in result.relations],
            }

        raise ValueError(f"LLM extraction failed: {result.error}")


# Backwards compatibility
NIMALLMAdapter = LLMClient
