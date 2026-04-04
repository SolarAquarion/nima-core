#!/usr/bin/env python3
"""Tests for Precognition Stage Modules

Tests for the refactored precognition package:
- context_generator.py
- circuit_breaker.py
- engine.py (core logic)
"""

from __future__ import annotations

import pytest
from unittest.mock import Mock, patch
from typing import Any, Dict, List

from nima_core.precognition.context_generator import ContextGenerator
from nima_core.precognition.circuit_breaker import CircuitBreaker, CircuitState


class TestContextGenerator:
    """Tests for ContextGenerator - prompt formatting logic."""

    def test_format_precognition_basic(self):
        """Test basic precognition formatting."""
        gen = ContextGenerator()
        precog = {"what": "Test pattern", "confidence": 0.85}

        result = gen.format_precognition(precog)

        assert "Test pattern" in result
        assert "85%" in result

    def test_format_precognition_with_who(self):
        """Test formatting with 'who' field."""
        gen = ContextGenerator()
        precog = {"what": "Meeting scheduled", "confidence": 0.9, "who": "David"}

        result = gen.format_precognition(precog)

        assert "Meeting scheduled" in result
        assert "likely involves David" in result

    def test_generate_context_empty(self):
        """Test empty precognitions return empty string."""
        gen = ContextGenerator()
        result = gen.generate_context([])

        assert result == ""

    def test_generate_context_with_data(self):
        """Test context generation with precognitions."""
        gen = ContextGenerator()
        precogs = [
            {"what": "Pattern 1", "confidence": 0.8},
            {"what": "Pattern 2", "confidence": 0.7},
        ]

        result = gen.generate_context(precogs)

        assert "PRECOGNITIVE CONTEXT" in result
        assert "Pattern 1" in result
        assert "Pattern 2" in result

    def test_inject_no_precognitions(self):
        """Test inject returns original task when no precogs."""
        gen = ContextGenerator()
        task = "Write a summary"

        result = gen.inject(task, [])

        assert result == task

    def test_inject_with_precognitions(self):
        """Test inject adds context."""
        gen = ContextGenerator()
        task = "Write a summary"
        precogs = [{"what": "Similar task done yesterday", "confidence": 0.85}]

        result = gen.inject(task, precogs)

        assert "PRECOGNITIVE CONTEXT" in result
        assert "Similar task done yesterday" in result
        assert task in result

    def test_inject_top_k_limit(self):
        """Test inject respects top_k limit."""
        gen = ContextGenerator()
        task = "Task"
        precogs = [
            {"what": f"Pattern {i}", "confidence": 0.9 - i * 0.1} for i in range(10)
        ]

        result = gen.inject(task, precogs, top_k=3)

        # Should only include top 3
        lines = result.split("\n")
        bullet_lines = [l for l in lines if l.startswith("•")]
        assert len(bullet_lines) == 3

    def test_inject_with_fallback(self):
        """Test fallback when precognitions is None."""
        gen = ContextGenerator()
        task = "Original task"

        result = gen.inject_with_fallback(task, None, fallback_message="No context")

        assert result == task


class TestCircuitBreaker:
    """Tests for CircuitBreaker - graceful degradation."""

    def test_initial_state_closed(self):
        """Test circuit starts in CLOSED state."""
        cb = CircuitBreaker("test")

        assert cb.state == CircuitState.CLOSED
        assert cb.is_available()

    def test_success_keeps_closed(self):
        """Test successful calls keep circuit closed."""
        cb = CircuitBreaker("test")

        def success_func():
            return "success"

        result = cb.call(success_func)

        assert result == "success"
        assert cb.state == CircuitState.CLOSED
        assert cb.failure_count == 0

    def test_failure_opens_circuit(self):
        """Test failures open circuit after threshold."""
        cb = CircuitBreaker("test", failure_threshold=3)

        def failing_func():
            raise ValueError("DB Error")

        # First 2 failures - circuit still closed
        cb.call(failing_func)
        cb.call(failing_func)
        assert cb.state == CircuitState.CLOSED

        # 3rd failure - circuit opens
        cb.call(failing_func)
        assert cb.state == CircuitState.OPEN
        assert not cb.is_available()

    def test_open_circuit_fast_fail(self):
        """Test calls fail fast when circuit is OPEN."""
        cb = CircuitBreaker("test")
        cb.state = CircuitState.OPEN
        cb.last_failure_time = 0  # Force past recovery time

        def should_not_run():
            raise AssertionError("Should not be called")

        result = cb.call(should_not_run)
        assert result is None

    def test_half_open_test_on_recovery_timeout(self):
        """Test circuit goes to HALF_OPEN after recovery timeout."""
        cb = CircuitBreaker("test", recovery_timeout=0.1)
        cb.state = CircuitState.OPEN
        cb.last_failure_time = 0  # Past timeout

        # Should attempt reset
        assert cb.is_available()
        assert cb.state == CircuitState.HALF_OPEN

    def test_success_in_half_open_closes_circuit(self):
        """Test success in HALF_OPEN closes circuit."""
        cb = CircuitBreaker("test")
        cb.state = CircuitState.HALF_OPEN
        cb.failure_count = 5

        result = cb.call(lambda: "success")

        assert cb.state == CircuitState.CLOSED
        assert cb.failure_count == 0

    def test_failure_in_half_open_reopens_circuit(self):
        """Test failure in HALF_OPEN reopens circuit."""
        cb = CircuitBreaker("test")
        cb.state = CircuitState.HALF_OPEN

        def failing_func():
            raise ValueError("Error")

        cb.call(failing_func)

        assert cb.state == CircuitState.OPEN


class TestPrecognitionEngine:
    """Tests for NimaPrecognition engine."""

    @pytest.fixture
    def precog(self, tmp_path):
        """Create NimaPrecognition instance with temp DB."""
        from nima_core.precognition import NimaPrecognition

        db_path = tmp_path / "test_nima.db"
        precog_db = tmp_path / "test_precog.db"

        return NimaPrecognition(
            db_path=str(db_path),
            precog_db_path=str(precog_db),
            min_memory_count=1,
        )

    def test_lazy_initialization(self, tmp_path):
        """Test DB connection is lazy."""
        from nima_core.precognition import NimaPrecognition

        precog = NimaPrecognition(db_path=str(tmp_path / "test.db"))
        # Should not fail - components not yet initialized
        assert precog._storage is None
        assert precog._miner is None
        assert precog._predictor is None

    def test_context_manager(self, precog):
        """Test context manager properly closes storage connection."""
        with precog as pc:
            # Access storage to initialize it
            _ = pc.storage

        # After exit, storage connection should be None
        assert precog._storage is None

    def test_assess_readiness_no_db(self, precog):
        """Test readiness check handles missing DB."""
        report = precog.assess_readiness()

        assert "ready" in report
        assert "memory_count" in report
        # Should gracefully handle missing/empty DB

    def test_run_mining_cycle_not_ready(self, precog):
        """Test mining cycle when not ready."""
        result = precog.run_mining_cycle()

        assert result["status"] == "no_signal"
        assert "reason" in result

    def test_inject_no_precogs(self, precog):
        """Test inject when no precognitions available."""
        task = "Write a summary"
        result = precog.inject(task)

        assert result == task  # Returns original task

    def test_cleanup_expired(self, precog):
        """Test cleanup of expired precognitions."""
        count = precog.cleanup_expired()

        assert isinstance(count, int)
        assert count >= 0


class TestPrecognitionIntegration:
    """Integration tests for precognition pipeline."""

    def test_end_to_end_mine_and_inject(self, tmp_path):
        """Test full pipeline: mine → store → inject."""
        from nima_core.precognition import mine, inject

        # Run mining (may not find patterns, but should not crash)
        result = mine(
            db_path=str(tmp_path / "nima.db"),
            precog_db_path=str(tmp_path / "precog.db"),
        )

        assert "status" in result

        # Try to inject (may return unchanged if no precogs)
        enriched = inject("Write a summary", precog_db_path=str(tmp_path / "precog.db"))

        assert isinstance(enriched, str)

    def test_mine_canonical_entry_point(self, tmp_path):
        """Test mine() as canonical entry point."""
        from nima_core.precognition import mine

        result = mine(
            db_path=str(tmp_path / "nima.db"),
            precog_db_path=str(tmp_path / "precog.db"),
            min_memory_count=0,  # Force readiness
        )

        assert isinstance(result, dict)
        assert "status" in result
        assert "patterns" in result or "reason" in result


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
