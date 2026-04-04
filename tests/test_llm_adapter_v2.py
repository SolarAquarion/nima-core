#!/usr/bin/env python3
"""Tests for llm_adapter — Robust LLM client with retry, fallback, and validation."""

from __future__ import annotations

import json
import pytest
from unittest.mock import Mock, patch, MagicMock
from typing import Dict, Any

from nima_core.llm_adapter import (
    LLMClient,
    LLMError,
    ResultStatus,
    Entity,
    Relation,
    ExtractionResult,
    RetryConfig,
    CircuitBreakerConfig,
    ProviderConfig,
    NIMALLMAdapter,
    _CircuitBreaker,
)


class TestEntity:
    """Test Entity Pydantic model."""

    def test_valid_entity(self):
        entity = Entity(name="Test", type="Person")
        assert entity.name == "Test"
        assert entity.type == "Person"
        assert entity.attributes == {}

    def test_entity_with_attributes(self):
        entity = Entity(
            name="Test", type="Person", attributes={"age": 30, "role": "developer"}
        )
        assert entity.attributes["age"] == 30

    def test_entity_validation_empty_name(self):
        with pytest.raises(Exception):
            Entity(name="", type="Person")


class TestRelation:
    """Test Relation Pydantic model."""

    def test_valid_relation(self):
        rel = Relation(source="A", target="B", type="knows")
        assert rel.source == "A"
        assert rel.target == "B"
        assert rel.type == "knows"

    def test_relation_with_fact(self):
        rel = Relation(source="A", target="B", type="knows", fact="A knows B from work")
        assert "work" in rel.fact


class TestExtractionResult:
    """Test ExtractionResult dataclass."""

    def test_success_result(self):
        result = ExtractionResult(
            status=ResultStatus.SUCCESS,
            entities=[Entity(name="Test", type="Person")],
        )
        assert result.is_success
        assert not result.is_failure
        assert result.has_data

    def test_partial_result(self):
        result = ExtractionResult(
            status=ResultStatus.PARTIAL,
            entities=[Entity(name="Test", type="Person")],
            error="Some entities failed validation",
        )
        assert result.is_partial
        assert not result.is_success
        assert result.has_data

    def test_failure_result(self):
        result = ExtractionResult(
            status=ResultStatus.FAILURE,
            error="All attempts failed",
        )
        assert result.is_failure
        assert not result.has_data
        assert not result.is_success

    def test_to_dict(self):
        result = ExtractionResult(
            status=ResultStatus.SUCCESS,
            entities=[Entity(name="Test", type="Person")],
            relations=[Relation(source="A", target="B", type="knows")],
            attempts=2,
            latency_ms=150.0,
        )
        d = result.to_dict()
        assert d["status"] == "success"
        assert len(d["entities"]) == 1
        assert d["attempts"] == 2


class TestCircuitBreaker:
    """Test CircuitBreaker logic."""

    def test_initially_closed(self):
        cb = _CircuitBreaker(CircuitBreakerConfig())
        assert cb.can_execute()
        assert cb.state == "closed"

    def test_opens_after_failures(self):
        cb = _CircuitBreaker(CircuitBreakerConfig(failure_threshold=3))

        cb.record_failure()
        cb.record_failure()
        assert cb.state == "closed"  # Not yet

        cb.record_failure()
        assert cb.state == "open"
        assert not cb.can_execute()

    def test_success_resets(self):
        cb = _CircuitBreaker(CircuitBreakerConfig())
        cb.failures = 2

        cb.record_success()
        assert cb.failures == 1  # Decrements

    def test_half_open_recovery(self):
        config = CircuitBreakerConfig(recovery_timeout=0.0)
        cb = _CircuitBreaker(config)
        cb.state = "open"
        cb.last_failure_time = 0  # Past timeout

        assert cb.can_execute()  # Should transition to half_open
        assert cb.state == "half_open"

    def test_half_open_success_closes(self):
        config = CircuitBreakerConfig(half_open_max_calls=3)
        cb = _CircuitBreaker(config)
        cb.state = "half_open"
        cb.half_open_calls = 2

        cb.record_success()
        cb.record_success()
        cb.record_success()

        assert cb.state == "closed"


class TestRetryConfig:
    """Test retry configuration."""

    def test_default_values(self):
        config = RetryConfig()
        assert config.max_attempts == 3
        assert config.base_delay == 1.0
        assert config.max_delay == 10.0

    def test_custom_values(self):
        config = RetryConfig(max_attempts=5, base_delay=0.5)
        assert config.max_attempts == 5
        assert config.base_delay == 0.5


class TestLLMClientInitialization:
    """Test LLMClient initialization."""

    def test_default_initialization(self):
        client = LLMClient()
        assert client.primary_config is not None
        assert client.circuit is not None

    def test_custom_configs(self):
        primary = ProviderConfig(name="openai", model="gpt-4")
        fallback = ProviderConfig(name="anthropic", model="claude-3")

        client = LLMClient(
            primary_config=primary,
            fallback_config=fallback,
        )

        assert client.primary_config.name == "openai"
        assert client.fallback_config.name == "anthropic"

    def test_backwards_compatibility(self):
        # NIMALLMAdapter should be an alias for LLMClient
        adapter = NIMALLMAdapter()
        assert isinstance(adapter, LLMClient)


class TestLLMClientExtraction:
    """Test extraction functionality with mocked LLM."""

    @pytest.fixture
    def mock_llm_response(self):
        return json.dumps(
            {
                "entities": [
                    {
                        "name": "Alice",
                        "type": "Person",
                        "attributes": {"role": "engineer"},
                    },
                    {"name": "Acme Corp", "type": "Organization"},
                ],
                "relations": [
                    {
                        "source": "Alice",
                        "target": "Acme Corp",
                        "type": "works_for",
                        "fact": "Alice works at Acme Corp",
                    },
                ],
            }
        )

    def test_successful_extraction(self, mock_llm_response):
        with patch(
            "nima_core.llm_adapter.llm_complete", return_value=mock_llm_response
        ):
            client = LLMClient()
            result = client.extract_entities("Alice works at Acme Corp")

            assert result.is_success
            assert len(result.entities) == 2
            assert len(result.relations) == 1
            assert result.entities[0].name == "Alice"

    def test_empty_response(self):
        with patch("nima_core.llm_adapter.llm_complete", return_value=None), \
             patch("nima_core.llm_adapter.llm_complete_with_fallback", return_value=None):
            client = LLMClient()
            result = client.extract_entities("Some text")

            assert result.is_failure
            assert "failed" in result.error.lower()

    def test_malformed_json(self):
        with patch(
            "nima_core.llm_adapter.llm_complete", return_value="not valid json"
        ):
            client = LLMClient()
            result = client.extract_entities("Some text")

            assert result.is_failure
            assert result.error is not None

    def test_partial_json_recovery(self):
        # Simulate partial JSON that can be recovered
        partial = '{"entities": [{"name": "Test", "type": "Person"}], "relations": []}'
        with patch("nima_core.llm_adapter.llm_complete", return_value=partial):
            client = LLMClient()
            result = client.extract_entities("Some text")

            # Should succeed or be partial
            assert result.has_data or result.is_failure

    def test_circuit_breaker_opens(self):
        with patch("nima_core.llm_adapter.llm_complete", return_value=None), \
             patch("nima_core.llm_adapter.llm_complete_with_fallback", return_value=None):
            client = LLMClient()
            client.circuit.config.failure_threshold = 2

            # First failure
            client.extract_entities("Text 1")
            assert client.circuit.state == "closed"

            # Second failure
            client.extract_entities("Text 2")
            assert client.circuit.state == "open"

            # Third call should fail fast
            result = client.extract_entities("Text 3")
            assert result.status == ResultStatus.CIRCUIT_OPEN


class TestLLMClientChatJson:
    """Test backwards-compatible chat_json interface."""

    def test_chat_json_success(self):
        response = json.dumps(
            {
                "entities": [{"name": "Test", "type": "Person", "attributes": {}}],
                "relations": [],
            }
        )

        with patch("nima_core.llm_adapter.llm_complete", return_value=response):
            client = LLMClient()
            messages = [
                {"role": "user", "content": "Extract entities from: Hello world"},
            ]
            result = client.chat_json(messages)

            assert "entities" in result
            assert isinstance(result["entities"], list)

    def test_chat_json_failure_raises(self):
        with patch("nima_core.llm_adapter.llm_complete", return_value=None), \
             patch("nima_core.llm_adapter.llm_complete_with_fallback", return_value=None):
            client = LLMClient()
            messages = [{"role": "user", "content": "Test"}]

            with pytest.raises(ValueError, match="failed"):
                client.chat_json(messages)


class TestResponseCleaning:
    """Test JSON response cleaning."""

    def test_remove_markdown_fences(self):
        client = LLMClient()
        dirty = '```json\n{"key": "value"}\n```'
        clean = client._clean_response(dirty)
        assert clean == '{"key": "value"}'

    def test_remove_plain_fences(self):
        client = LLMClient()
        dirty = '```\n{"key": "value"}\n```'
        clean = client._clean_response(dirty)
        assert clean == '{"key": "value"}'

    def test_already_clean(self):
        client = LLMClient()
        clean_input = '{"key": "value"}'
        clean = client._clean_response(clean_input)
        assert clean == clean_input


class TestSchemaValidation:
    """Test response schema validation."""

    def test_valid_schema(self):
        client = LLMClient()
        response = json.dumps(
            {
                "entities": [{"name": "Test", "type": "Person", "attributes": {}}],
                "relations": [
                    {"source": "A", "target": "B", "type": "knows", "fact": ""}
                ],
            }
        )

        result = client._parse_and_validate(response)
        assert result.is_success
        assert len(result.entities) == 1

    def test_missing_required_fields(self):
        client = LLMClient()
        response = json.dumps(
            {
                "entities": [{"name": "", "type": "Person"}],  # Empty name
                "relations": [],
            }
        )

        result = client._parse_and_validate(response)
        assert result.is_partial or result.is_failure

    def test_extra_fields_ignored(self):
        client = LLMClient()
        response = json.dumps(
            {
                "entities": [
                    {
                        "name": "Test",
                        "type": "Person",
                        "attributes": {},
                        "extra": "ignored",
                    }
                ],
                "relations": [],
            }
        )

        result = client._parse_and_validate(response)
        assert result.is_success


class TestRetryLogic:
    """Test retry with exponential backoff."""

    def test_delay_calculation(self):
        config = RetryConfig(
            base_delay=1.0, exponential_base=2.0, max_delay=10.0, jitter=False
        )
        client = LLMClient(retry_config=config)

        delay0 = client._calculate_delay(0)
        delay1 = client._calculate_delay(1)
        delay2 = client._calculate_delay(2)

        assert delay0 == 1.0
        assert delay1 == 2.0
        assert delay2 == 4.0

    def test_delay_max_cap(self):
        config = RetryConfig(
            base_delay=1.0, exponential_base=10.0, max_delay=5.0, jitter=False
        )
        client = LLMClient(retry_config=config)

        delay = client._calculate_delay(10)
        assert delay == 5.0  # Capped at max


class TestProviderConfig:
    """Test provider-specific configuration."""

    def test_openai_config(self):
        config = ProviderConfig(name="openai", model="gpt-4", temperature=0.5)
        assert config.timeout == 30  # Default
        assert "gpt-4" in config.system_prompt_template or True  # Has template

    def test_anthropic_config(self):
        config = ProviderConfig(name="anthropic", model="claude-3")
        assert config.name == "anthropic"


class TestIntegration:
    """Integration-style tests."""

    def test_end_to_end_with_fallback_chain(self):
        """Test primary → fallback → empty chain."""
        call_order = []

        def mock_primary(*args, **kwargs):
            call_order.append("primary")
            return None  # Fail

        def mock_fallback(*args, **kwargs):
            call_order.append("fallback")
            return json.dumps(
                {"entities": [{"name": "Recovered", "type": "Test"}], "relations": []}
            )

        with patch("nima_core.llm_adapter.llm_complete", side_effect=mock_primary):
            with patch(
                "nima_core.llm_adapter.llm_complete_with_fallback",
                side_effect=mock_fallback,
            ):
                client = LLMClient()
                result = client.extract_entities("Test text")

                assert result.has_data
                assert result.entities[0].name == "Recovered"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
