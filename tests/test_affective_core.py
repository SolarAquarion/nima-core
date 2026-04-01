"""Comprehensive tests for Next-Generation Affective Core.

Tests all 5 components:
1. Database schema (affective tables)
2. Memory capture (automatic affect tagging)
3. Affective retrieval API
4. Hebbian learning
5. Federation integration

Author: NIMA Core Team
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from nima_core.cognition.emotion_detection import detect_affect_from_text
from nima_core.cognition.hebbian_tuner import (
    HebbianTuner,
    LearningRateConfig,
    ProductionLearningRateProvider,
    get_tuned_learning_rate,
)
from nima_core.storage.unified_db import (
    _db_path,
    get_unified_conn,
    get_entity_affective_profile,
    get_memory_affective_tag,
    get_optimal_response_pattern,
    record_response_pattern,
    retrieve_affectively_resonant_memories,
    store_memory_affective_tag,
    update_entity_affective_profile,
)


@pytest.fixture
def temp_db():
    """Create a temporary database for testing."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = get_unified_conn(db_path=tmp_path)
    yield conn, tmp_path
    conn.close()
    Path(tmp_path).unlink(missing_ok=True)


@pytest.fixture
def sample_affect_vector():
    """Return a sample Panksepp 7D affect vector."""
    return [0.7, 0.1, 0.0, 0.0, 0.6, 0.0, 0.3]  # SEEKING=0.7, RAGE=0.1, etc.


# =============================================================================
# TEST COMPONENT 1: Database Schema
# =============================================================================


class TestAffectiveSchema:
    """Tests for affective database schema."""

    def test_memory_affective_tags_table_exists(self, temp_db):
        conn, _ = temp_db
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "memory_affective_tags" in tables

    def test_entity_affective_profiles_table_exists(self, temp_db):
        conn, _ = temp_db
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "entity_affective_profiles" in tables

    def test_response_patterns_table_exists(self, temp_db):
        conn, _ = temp_db
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "response_patterns" in tables

    def test_affective_indexes_exist(self, temp_db):
        conn, _ = temp_db
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        expected = [
            "idx_mem_affect_dominant",
            "idx_mem_affect_intensity",
            "idx_mem_affect_valence",
            "idx_entity_affect_updated",
            "idx_response_patterns_key",
            "idx_response_patterns_topic",
        ]
        for idx in expected:
            assert idx in indexes, f"Missing index: {idx}"


# =============================================================================
# TEST COMPONENT 2: Memory Capture (Automatic Affect Tagging)
# =============================================================================


class TestMemoryAffectTagging:
    """Tests for automatic affect tagging on memory capture."""

    def test_store_memory_affective_tag(self, temp_db, sample_affect_vector):
        conn, _ = temp_db

        # Insert a memory node first
        conn.execute(
            "INSERT INTO memory_nodes (id, text, layer, who) VALUES (1, 'test memory', 'episodic', 'user')"
        )
        conn.commit()

        # Store affective tag
        store_memory_affective_tag(conn, 1, sample_affect_vector, valence="positive")
        conn.commit()

        # Verify tag was stored
        tag = get_memory_affective_tag(conn, 1)
        assert tag is not None
        assert tag["memory_id"] == 1
        assert tag["dominant_affect"] == "SEEKING"  # Highest value in vector
        assert tag["intensity"] == 0.7
        assert tag["valence"] == "positive"
        assert len(tag["affect_vector"]) == 7

    def test_detect_affect_from_text(self):
        # Test positive/playful text
        affects = detect_affect_from_text("I'm so happy and excited about this!")
        assert "PLAY" in affects or "SEEKING" in affects
        assert affects["PLAY"] > 0 or affects["SEEKING"] > 0

        # Test angry text
        affects = detect_affect_from_text("I'm furious about this stupid bug!")
        assert "RAGE" in affects
        assert affects["RAGE"] > 0

        # Test caring text
        affects = detect_affect_from_text("Thank you so much for helping me")
        assert "CARE" in affects
        assert affects["CARE"] > 0

    def test_dominant_affect_detection(self, temp_db):
        conn, _ = temp_db

        # Insert memory
        conn.execute(
            "INSERT INTO memory_nodes (id, text, layer, who) VALUES (2, 'test', 'episodic', 'user')"
        )
        conn.commit()

        # Store with RAGE-dominant vector
        rage_vector = [0.1, 0.8, 0.2, 0.0, 0.0, 0.0, 0.0]  # RAGE=0.8
        store_memory_affective_tag(conn, 2, rage_vector, valence="negative")
        conn.commit()

        tag = get_memory_affective_tag(conn, 2)
        assert tag["dominant_affect"] == "RAGE"
        assert tag["intensity"] == 0.8
        assert tag["valence"] == "negative"

    def test_valence_determination(self, temp_db):
        conn, _ = temp_db

        conn.execute(
            "INSERT INTO memory_nodes (id, text, layer, who) VALUES (3, 'test', 'episodic', 'user')"
        )
        conn.commit()

        # Positive vector (high PLAY, CARE, SEEKING)
        positive_vector = [0.6, 0.0, 0.0, 0.0, 0.8, 0.0, 0.7]
        store_memory_affective_tag(conn, 3, positive_vector, valence="positive")
        conn.commit()

        tag = get_memory_affective_tag(conn, 3)
        assert tag["valence"] == "positive"


# =============================================================================
# TEST COMPONENT 3: Affective Retrieval API
# =============================================================================


class TestAffectiveRetrieval:
    """Tests for emotion-aware memory retrieval."""

    def test_retrieve_affectively_resonant_memories(self, temp_db):
        conn, _ = temp_db

        # Insert memories with affective tags
        for i, (text, vector) in enumerate(
            [
                ("happy memory", [0.5, 0.0, 0.0, 0.0, 0.3, 0.0, 0.8]),  # PLAY dominant
                ("angry memory", [0.2, 0.9, 0.0, 0.0, 0.0, 0.0, 0.0]),  # RAGE dominant
                (
                    "curious memory",
                    [0.9, 0.0, 0.1, 0.0, 0.2, 0.0, 0.3],
                ),  # SEEKING dominant
            ],
            start=10,
        ):
            conn.execute(
                f"INSERT INTO memory_nodes (id, text, layer, who, timestamp) VALUES ({i}, '{text}', 'episodic', 'user', {int(datetime.now().timestamp() * 1000)})"
            )
            store_memory_affective_tag(conn, i, vector, valence="neutral")

        conn.commit()

        # Query with SEEKING-dominant target
        target = [0.9, 0.0, 0.0, 0.0, 0.0, 0.0, 0.1]
        results = retrieve_affectively_resonant_memories(conn, target, top_k=3)

        assert len(results) > 0
        # SEEKING-dominant memory should be most similar
        assert results[0]["text"] == "curious memory"

    def test_retrieval_valence_filter(self, temp_db):
        conn, _ = temp_db

        # Insert memories with different valences
        for i, valence in enumerate(["positive", "negative", "neutral"]):
            mid = 20 + i
            conn.execute(
                f"INSERT INTO memory_nodes (id, text, layer, who) VALUES ({mid}, 'memory {i}', 'episodic', 'user')"
            )
            store_memory_affective_tag(
                conn, mid, [0.5, 0.0, 0.0, 0.0, 0.5, 0.0, 0.5], valence=valence
            )

        conn.commit()

        # Query with positive valence filter
        results = retrieve_affectively_resonant_memories(
            conn,
            [0.5, 0.0, 0.0, 0.0, 0.5, 0.0, 0.5],
            top_k=10,
            valence_filter="positive",
        )

        assert len(results) == 1
        assert results[0]["text"] == "memory 0"

    def test_retrieval_affect_match_score(self, temp_db):
        conn, _ = temp_db

        # Insert memory
        conn.execute(
            "INSERT INTO memory_nodes (id, text, layer, who) VALUES (30, 'test', 'episodic', 'user')"
        )
        store_memory_affective_tag(
            conn, 30, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], valence="neutral"
        )
        conn.commit()

        # Query with exact match
        results = retrieve_affectively_resonant_memories(
            conn, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], top_k=1
        )

        assert len(results) == 1
        assert results[0]["affect_match_score"] > 0.99  # Near-perfect match


# =============================================================================
# TEST COMPONENT 4: Hebbian Learning
# =============================================================================


class TestHebbianLearning:
    """Tests for Hebbian pattern learning."""

    def test_record_response_pattern(self, temp_db):
        conn, _ = temp_db

        # Record a pattern
        record_response_pattern(
            conn,
            user_affect_sig="SEEKING-0.8",
            response_affect_sig="CARE-0.6",
            context_topic="bugs",
            outcome="positive",
            engagement_score=0.8,
        )
        conn.commit()

        # Verify pattern was stored
        row = conn.execute(
            "SELECT * FROM response_patterns WHERE pattern_key = ?",
            ("SEEKING-0.8-to-CARE-0.6-bugs",),
        ).fetchone()

        assert row is not None
        assert row[2] == "SEEKING-0.8"  # user_affect_sig
        assert row[3] == "CARE-0.6"  # response_affect_sig
        assert row[4] == "bugs"  # context_topic
        assert row[5] == 1  # occurrence_count
        assert row[6] == 1  # positive_count
        assert row[7] == 0.8  # total_engagement

    def test_record_multiple_outcomes(self, temp_db):
        conn, _ = temp_db

        # Record same pattern multiple times
        for outcome in ["positive", "positive", "negative", "positive"]:
            record_response_pattern(
                conn,
                user_affect_sig="RAGE-0.7",
                response_affect_sig="CARE-0.5",
                context_topic="support",
                outcome=outcome,
                engagement_score=0.6,
            )

        conn.commit()

        # Verify counts
        pattern = get_optimal_response_pattern(conn, "RAGE-0.7", "support")
        assert pattern is not None
        assert pattern["occurrence_count"] == 4
        assert pattern["success_rate"] == 0.75  # 3 positive / 4 total

    def test_get_optimal_response_pattern(self, temp_db):
        conn, _ = temp_db

        # Record multiple response patterns for same user state
        patterns = [
            ("CARE-0.6", "positive", 0.8),
            ("CARE-0.6", "positive", 0.9),
            ("PLAY-0.5", "positive", 0.7),
            ("PLAY-0.5", "negative", 0.3),
            ("SEEKING-0.7", "positive", 0.5),
        ]

        for response_sig, outcome, engagement in patterns:
            record_response_pattern(
                conn,
                user_affect_sig="PANIC-0.8",
                response_affect_sig=response_sig,
                context_topic="comfort",
                outcome=outcome,
                engagement_score=engagement,
            )

        conn.commit()

        # Get optimal pattern
        optimal = get_optimal_response_pattern(conn, "PANIC-0.8", "comfort")

        assert optimal is not None
        # CARE-0.6 should win (2 positive, high engagement)
        assert optimal["response_affect_sig"] == "CARE-0.6"
        assert optimal["success_rate"] == 1.0  # All positive

    def test_update_entity_affective_profile_new(self, temp_db):
        conn, _ = temp_db

        # Insert entity first
        conn.execute(
            "INSERT INTO entities (id, name, type) VALUES (1, 'TestUser', 'Person')"
        )
        conn.commit()

        # Update profile for new entity
        update_entity_affective_profile(
            conn,
            entity_id=1,
            interaction_affect=[0.6, 0.1, 0.0, 0.0, 0.7, 0.0, 0.3],
            outcome="positive",
        )
        conn.commit()

        # Verify profile was created
        profile = get_entity_affective_profile(conn, 1)
        assert profile is not None
        assert profile["entity_id"] == 1
        assert profile["total_interactions"] == 1
        assert profile["positive_ratio"] == 1.0

    def test_update_entity_profile_moving_average(self, temp_db):
        conn, _ = temp_db

        # Insert entity
        conn.execute(
            "INSERT INTO entities (id, name, type) VALUES (2, 'TestUser2', 'Person')"
        )
        conn.commit()

        # First interaction
        update_entity_affective_profile(
            conn, 2, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], "positive"
        )
        conn.commit()

        profile1 = get_entity_affective_profile(conn, 2)
        sig1 = profile1["affect_signature"]

        # Second interaction with different affect
        update_entity_affective_profile(
            conn, 2, [0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0], "positive"
        )
        conn.commit()

        profile2 = get_entity_affective_profile(conn, 2)
        sig2 = profile2["affect_signature"]

        # Signature should be blended
        assert profile2["total_interactions"] == 2
        assert sig2[0] < 1.0  # SEEKING decreased
        assert sig2[4] > 0.0  # CARE increased


# =============================================================================
# TEST COMPONENT 5: Hebbian Tuner
# =============================================================================


class TestHebbianTuner:
    """Tests for adaptive learning rate tuning."""

    def test_tuner_initialization(self):
        config = LearningRateConfig(base_rate=0.1, min_rate=0.01, max_rate=0.5)
        tuner = HebbianTuner(config)

        assert tuner.config.base_rate == 0.1
        assert tuner.config.min_rate == 0.01
        assert tuner.config.max_rate == 0.5

    def test_calculate_rate_new_pattern(self, temp_db):
        conn, _ = temp_db
        tuner = HebbianTuner()

        # New pattern should get exploration boost
        rate = tuner.calculate_rate(
            "NEW-PATTERN",
            outcome="positive",
            context_similarity=1.0,
            conn=conn,
        )

        # Should be at or above base rate for new patterns
        assert rate >= tuner.config.base_rate

    def test_calculate_rate_negative_outcome_boost(self, temp_db):
        conn, _ = temp_db
        tuner = HebbianTuner()

        # Negative outcomes should learn faster
        rate_negative = tuner.calculate_rate(
            "TEST-PATTERN",
            outcome="negative",
            context_similarity=1.0,
            conn=conn,
        )

        rate_positive = tuner.calculate_rate(
            "TEST-PATTERN",
            outcome="positive",
            context_similarity=1.0,
            conn=conn,
        )

        # Negative should be higher (learns faster from mistakes)
        assert rate_negative > rate_positive

    def test_maturity_factor(self):
        tuner = HebbianTuner()

        # New patterns get boost
        new_factor = tuner._calculate_maturity_factor(2)
        assert new_factor > 1.0

        # Mature patterns get reduced
        mature_factor = tuner._calculate_maturity_factor(50)
        assert mature_factor < 1.0

        # Very mature patterns
        very_mature_factor = tuner._calculate_maturity_factor(100)
        assert very_mature_factor <= 0.6

    def test_recency_factor(self):
        tuner = HebbianTuner()

        # Recent patterns
        recent_factor = tuner._calculate_recency_factor(0)
        assert recent_factor == 1.0

        # Old patterns get boost
        old_factor = tuner._calculate_recency_factor(30)
        assert old_factor > 1.0

    def test_volatility_factor(self):
        tuner = HebbianTuner()

        # Low variance
        stable_factor = tuner._calculate_volatility_factor(0.1)
        assert stable_factor == 1.0

        # High variance (near 0.5 success rate)
        volatile_factor = tuner._calculate_volatility_factor(0.3)
        assert volatile_factor < 1.0

    def test_production_provider_cache(self):
        provider = ProductionLearningRateProvider(cache_size=100)

        # First call - cache miss
        rate1 = provider.get_rate("TEST", "positive", 1.0)
        stats1 = provider.get_stats()
        assert stats1["cache_misses"] == 1
        assert stats1["cache_hits"] == 0

        # Second call - cache hit
        rate2 = provider.get_rate("TEST", "positive", 1.0)
        stats2 = provider.get_stats()
        assert stats2["cache_hits"] == 1

        # Rates should be same
        assert rate1 == rate2

    def test_production_provider_invalidation(self):
        provider = ProductionLearningRateProvider()

        # Populate cache
        provider.get_rate("TEST", "positive", 1.0)
        assert provider.get_stats()["cache_size"] == 1

        # Invalidate
        provider.invalidate_cache()
        assert provider.get_stats()["cache_size"] == 0

    def test_get_tuned_learning_rate_convenience(self):
        # Test convenience function
        rate = get_tuned_learning_rate("TEST-PATTERN", "neutral", 0.5)

        # Should return valid rate within bounds
        assert 0.01 <= rate <= 0.5


# =============================================================================
# TEST COMPONENT 6: End-to-End Integration
# =============================================================================


class TestAffectiveIntegration:
    """End-to-end integration tests."""

    def test_full_affective_workflow(self, temp_db):
        conn, _ = temp_db

        # 1. Insert memory and tag with affect
        conn.execute(
            "INSERT INTO memory_nodes (id, text, layer, who) VALUES (100, 'I love this feature!', 'input', 'user')"
        )
        affects = detect_affect_from_text("I love this feature!")
        vector = [
            affects.get(a, 0.0)
            for a in ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
        ]
        store_memory_affective_tag(conn, 100, vector, valence="positive")

        # 2. Create entity profile
        conn.execute(
            "INSERT INTO entities (id, name, type) VALUES (100, 'User1', 'Person')"
        )
        update_entity_affective_profile(conn, 100, vector, "positive")

        # 3. Record response pattern
        record_response_pattern(
            conn,
            user_affect_sig="CARE-0.7",
            response_affect_sig="CARE-0.6",
            context_topic="feedback",
            outcome="positive",
            engagement_score=0.9,
        )

        conn.commit()

        # 4. Retrieve affectively resonant memories
        target = [0.0, 0.0, 0.0, 0.0, 0.8, 0.0, 0.0]  # CARE-dominant
        memories = retrieve_affectively_resonant_memories(conn, target, top_k=5)

        assert len(memories) > 0
        assert memories[0]["id"] == 100

        # 5. Get optimal response
        optimal = get_optimal_response_pattern(conn, "CARE-0.7", "feedback")
        assert optimal is not None
        assert optimal["response_affect_sig"] == "CARE-0.6"

        # 6. Check entity profile
        profile = get_entity_affective_profile(conn, 100)
        assert profile["total_interactions"] == 1
        assert profile["positive_ratio"] == 1.0

    def test_concurrent_pattern_updates(self, temp_db):
        conn, _ = temp_db

        # Simulate concurrent updates to same pattern
        for i in range(10):
            record_response_pattern(
                conn,
                user_affect_sig="SEEKING-0.8",
                response_affect_sig="SEEKING-0.7",
                context_topic="exploration",
                outcome="positive" if i % 2 == 0 else "neutral",
                engagement_score=0.7,
            )

        conn.commit()

        pattern = get_optimal_response_pattern(conn, "SEEKING-0.8", "exploration")
        assert pattern["occurrence_count"] == 10
        assert pattern["success_rate"] == 0.5  # 5 positive / 10 total

    def test_entity_profile_accumulation(self, temp_db):
        conn, _ = temp_db

        # Insert entity
        conn.execute(
            "INSERT INTO entities (id, name, type) VALUES (200, 'AccumUser', 'Person')"
        )
        conn.commit()

        # Simulate multiple interactions
        interactions = [
            ([0.8, 0.0, 0.0, 0.0, 0.2, 0.0, 0.3], "positive"),
            ([0.7, 0.1, 0.0, 0.0, 0.3, 0.0, 0.4], "positive"),
            ([0.1, 0.7, 0.2, 0.0, 0.0, 0.0, 0.0], "negative"),  # Angry interaction
            ([0.6, 0.0, 0.0, 0.0, 0.4, 0.0, 0.5], "positive"),
        ]

        for affect, outcome in interactions:
            update_entity_affective_profile(conn, 200, affect, outcome)

        conn.commit()

        profile = get_entity_affective_profile(conn, 200)
        assert profile["total_interactions"] == 4
        assert profile["positive_ratio"] == 0.75  # 3 positive / 4 total

        # Check that signature reflects the mix
        sig = profile["affect_signature"]
        # Should have SEEKING from mostly positive interactions
        assert sig[0] > 0.3  # SEEKING


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
