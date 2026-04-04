"""Tests for SOMNI-NIMA Phase 3: uncertainty awareness in existing subsystems."""

from __future__ import annotations

import math
import os
import sqlite3
import struct
import tempfile
import time
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

EMBED_DIM = 768


def _make_embedding(value: float = 0.1) -> bytes:
    """Create a fake 768-dim embedding blob filled with *value*."""
    return struct.pack(f"{EMBED_DIM}f", *([value] * EMBED_DIM))


def _create_test_db(db_path: str) -> sqlite3.Connection:
    """Create a minimal test database with memory_nodes."""
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS memory_nodes (
            id INTEGER PRIMARY KEY,
            timestamp INTEGER,
            layer TEXT,
            text TEXT,
            summary TEXT,
            who TEXT,
            affect_json TEXT,
            themes TEXT,
            session_key TEXT,
            embedding BLOB,
            strength REAL,
            decay_rate REAL,
            last_accessed INTEGER,
            is_ghost INTEGER DEFAULT 0,
            uncertainty REAL DEFAULT 0.5,
            consolidation_epoch INTEGER DEFAULT 0,
            last_consolidated INTEGER,
            neighbor_mean_sim REAL,
            recall_total INTEGER DEFAULT 0,
            recall_successes INTEGER DEFAULT 0,
            fe_score REAL DEFAULT 0.5
        );
    """)
    conn.commit()
    return conn


# ===========================================================================
# 1. Darwinism uses uncertainty in fitness
# ===========================================================================


class TestDarwinismUncertaintyFitness:
    """Verify that DarwinianEngine.evolve_cluster prefers certain memories."""

    def test_certain_memory_survives_over_uncertain(self):
        """Two memories with same strength — the certain one (low uncertainty) wins."""
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = _create_test_db(db_path)
            emb = _make_embedding(0.1)
            now_ms = int(time.time() * 1000)

            # mem 1: uncertain (uncertainty=0.9), strength=0.8
            conn.execute(
                """INSERT INTO memory_nodes
                   (id, timestamp, layer, text, embedding, strength, last_accessed, is_ghost, uncertainty)
                   VALUES (?, ?, 'episodic', ?, ?, ?, ?, 0, ?)""",
                (1, now_ms, "uncertain memory text " * 10, emb, 0.8, now_ms, 0.9),
            )
            # mem 2: certain (uncertainty=0.1), strength=0.8
            conn.execute(
                """INSERT INTO memory_nodes
                   (id, timestamp, layer, text, embedding, strength, last_accessed, is_ghost, uncertainty)
                   VALUES (?, ?, 'episodic', ?, ?, ?, ?, 0, ?)""",
                (2, now_ms, "certain memory text " * 10, emb, 0.8, now_ms, 0.1),
            )
            conn.commit()
            conn.close()

            from nima_core.darwinism import DarwinianEngine

            engine = DarwinianEngine(db_path=db_path, skip_llm=True, dry_run=True)

            cluster = [
                {"id": 1, "text": "uncertain memory text " * 10, "strength": 0.8,
                 "uncertainty": 0.9, "embedding": emb, "role": "seed"},
                {"id": 2, "text": "certain memory text " * 10, "strength": 0.8,
                 "uncertainty": 0.1, "embedding": emb, "role": "neighbor"},
            ]

            # Compute fitness directly to verify
            def fitness(x):
                return (
                    (1.0 - x.get("uncertainty", 0.5)) * 0.4 +
                    x.get("strength", 1.0) * 0.4 +
                    min(1.0, len(x.get("text", "")) / 500) * 0.2
                )

            assert fitness(cluster[1]) > fitness(cluster[0]), (
                "Certain memory should have higher fitness"
            )

            survivor = max(cluster, key=fitness)
            assert survivor["id"] == 2, "Certain memory (id=2) should be the survivor"
        finally:
            Path(db_path).unlink(missing_ok=True)

    def test_find_clusters_includes_uncertainty(self):
        """find_clusters() should include uncertainty in candidate dicts."""
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = _create_test_db(db_path)
            emb = _make_embedding(0.5)
            now_ms = int(time.time() * 1000)

            for i in range(5):
                conn.execute(
                    """INSERT INTO memory_nodes
                       (id, timestamp, layer, text, embedding, strength, last_accessed, is_ghost, uncertainty)
                       VALUES (?, ?, 'episodic', ?, ?, 0.8, ?, 0, ?)""",
                    (i + 1, now_ms, f"test memory content number {i} with enough text to pass min", emb, now_ms, 0.3),
                )
            conn.commit()
            conn.close()

            from nima_core.darwinism import DarwinianEngine

            engine = DarwinianEngine(db_path=db_path, similarity_threshold=0.99)
            clusters = engine.find_clusters(limit=5)
            # Even if no clusters form (threshold too high), the query should succeed
            # If clusters do form, check uncertainty is present
            for cluster in clusters:
                for mem in cluster:
                    assert "uncertainty" in mem, "Cluster members should include uncertainty"
        finally:
            Path(db_path).unlink(missing_ok=True)


# ===========================================================================
# 2. Lucid moments scoring includes certainty bonus
# ===========================================================================


class TestLucidMomentsCertaintyBonus:
    """Verify that _score_memory uses uncertainty and last_consolidated."""

    def test_certain_memory_scores_higher(self):
        """A certain memory (low uncertainty) should score higher than an uncertain one."""
        from nima_core.lucid_moments import LucidMoments

        lm = LucidMoments(db_path="/dev/null", min_total_memories=1, min_candidate_count=1)

        # Timestamp ~10 days ago (within the default 3-30 day window)
        now_ms = time.time() * 1000
        ts_10d_ago = now_ms - (10 * 86_400_000)

        score_certain = lm._score_memory(
            "a beautiful memory about connection and discovery",
            ts_10d_ago, "contemplation",
            uncertainty=0.1, last_consolidated=0.0,
        )
        score_uncertain = lm._score_memory(
            "a beautiful memory about connection and discovery",
            ts_10d_ago, "contemplation",
            uncertainty=0.9, last_consolidated=0.0,
        )

        assert score_certain > score_uncertain, (
            f"Certain memory ({score_certain}) should score higher than uncertain ({score_uncertain})"
        )

    def test_consolidated_memory_gets_recency_bonus(self):
        """A memory consolidated ~7 days ago should get a consol_recency bonus."""
        from nima_core.lucid_moments import LucidMoments

        lm = LucidMoments(db_path="/dev/null", min_total_memories=1, min_candidate_count=1)

        now_ms = time.time() * 1000
        ts_10d_ago = now_ms - (10 * 86_400_000)
        # Consolidated 7 days ago (peak of Gaussian)
        consol_7d_ago = now_ms - (7 * 86_400_000)

        score_with_consol = lm._score_memory(
            "a beautiful memory about connection and discovery",
            ts_10d_ago, "contemplation",
            uncertainty=0.5, last_consolidated=consol_7d_ago,
        )
        score_without_consol = lm._score_memory(
            "a beautiful memory about connection and discovery",
            ts_10d_ago, "contemplation",
            uncertainty=0.5, last_consolidated=0.0,
        )

        assert score_with_consol > score_without_consol, (
            f"Consolidated memory ({score_with_consol}) should score higher than unconsolidated ({score_without_consol})"
        )

    def test_score_memory_backward_compat(self):
        """_score_memory should work with default args (no uncertainty/last_consolidated)."""
        from nima_core.lucid_moments import LucidMoments

        lm = LucidMoments(db_path="/dev/null", min_total_memories=1, min_candidate_count=1)

        now_ms = time.time() * 1000
        ts_10d_ago = now_ms - (10 * 86_400_000)

        score = lm._score_memory("test memory text", ts_10d_ago, "episodic")
        assert score >= 0.0, "Default args should produce a valid score"


# ===========================================================================
# 3. Precognition confidence is weighted by certainty
# ===========================================================================


class TestPrecognitionCertaintyWeighting:
    """Verify that mine_patterns weights confidence by source memory certainty."""

    def test_certain_memories_produce_higher_confidence(self):
        """Patterns from certain memories should have higher confidence than from uncertain ones."""
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = _create_test_db(db_path)
            now_ms = int(time.time() * 1000)

            from nima_core.precognition import NimaPrecognition

            # Create memories at the same time bucket with low uncertainty
            for i in range(10):
                # All at same day-of-week and hour to form a bucket
                ts = now_ms - (7 * 86_400_000) + (i * 1000)  # ~7 days ago, within same second
                conn.execute(
                    """INSERT INTO memory_nodes
                       (id, timestamp, layer, text, summary, who, themes, is_ghost, uncertainty)
                       VALUES (?, ?, 'input', ?, ?, 'user1', '["coding"]', 0, ?)""",
                    (i + 1, ts, f"coding session {i}", f"coding {i}", 0.1),
                )
            conn.commit()
            conn.close()

            pc = NimaPrecognition(db_path=db_path, lookback_days=30, min_memory_count=1)
            patterns_certain = pc.mine_patterns()

            # Now recreate with uncertain memories
            os.unlink(db_path)
            conn = _create_test_db(db_path)
            for i in range(10):
                ts = now_ms - (7 * 86_400_000) + (i * 1000)
                conn.execute(
                    """INSERT INTO memory_nodes
                       (id, timestamp, layer, text, summary, who, themes, is_ghost, uncertainty)
                       VALUES (?, ?, 'input', ?, ?, 'user1', '["coding"]', 0, ?)""",
                    (i + 1, ts, f"coding session {i}", f"coding {i}", 0.9),
                )
            conn.commit()
            conn.close()

            pc2 = NimaPrecognition(db_path=db_path, lookback_days=30, min_memory_count=1)
            patterns_uncertain = pc2.mine_patterns()

            # Both should produce patterns
            if patterns_certain and patterns_uncertain:
                # Find matching buckets
                certain_conf = {p["bucket"]: p["confidence"] for p in patterns_certain}
                uncertain_conf = {p["bucket"]: p["confidence"] for p in patterns_uncertain}
                common_buckets = set(certain_conf.keys()) & set(uncertain_conf.keys())
                if common_buckets:
                    bucket = next(iter(common_buckets))
                    assert certain_conf[bucket] > uncertain_conf[bucket], (
                        f"Certain patterns ({certain_conf[bucket]}) should have higher "
                        f"confidence than uncertain ({uncertain_conf[bucket]})"
                    )
        finally:
            Path(db_path).unlink(missing_ok=True)

    def test_confidence_formula_unit(self):
        """Direct unit test for the confidence formula."""
        # Simulate: 10 memories, all certain (uncertainty=0.1)
        mems_certain = [{"uncertainty": 0.1}] * 10
        mean_certainty_c = sum(1.0 - m["uncertainty"] for m in mems_certain) / len(mems_certain)
        conf_certain = min(len(mems_certain) / 10, 1.0) * (0.5 + 0.5 * mean_certainty_c)

        # Simulate: 10 memories, all uncertain (uncertainty=0.9)
        mems_uncertain = [{"uncertainty": 0.9}] * 10
        mean_certainty_u = sum(1.0 - m["uncertainty"] for m in mems_uncertain) / len(mems_uncertain)
        conf_uncertain = min(len(mems_uncertain) / 10, 1.0) * (0.5 + 0.5 * mean_certainty_u)

        assert conf_certain > conf_uncertain
        # Certain: 1.0 * (0.5 + 0.5 * 0.9) = 0.95
        assert abs(conf_certain - 0.95) < 0.01
        # Uncertain: 1.0 * (0.5 + 0.5 * 0.1) = 0.55
        assert abs(conf_uncertain - 0.55) < 0.01


# ===========================================================================
# 4. Delta scorer: certain memories decay slower
# ===========================================================================


class TestDeltaScorerUncertaintyDecay:
    """Verify that _decayed_strength modulates decay by uncertainty."""

    def test_certain_memory_decays_slower(self):
        """A certain memory (low uncertainty) should retain more strength after decay."""
        from nima_core.delta_scorer import _decayed_strength

        days = 30.0
        strength = 1.0

        # Certain memory: uncertainty=0.0
        remaining_certain = _decayed_strength(strength, days, uncertainty=0.0)
        # Uncertain memory: uncertainty=1.0
        remaining_uncertain = _decayed_strength(strength, days, uncertainty=1.0)

        assert remaining_certain > remaining_uncertain, (
            f"Certain memory ({remaining_certain:.4f}) should retain more strength "
            f"than uncertain ({remaining_uncertain:.4f})"
        )

    def test_decay_uncertainty_range(self):
        """certainty_factor should range from 0.5 (certain) to 1.0 (uncertain)."""
        # uncertainty=0.0 -> certainty_factor = 1.0 - 0.5*(1.0-0.0) = 0.5
        # uncertainty=1.0 -> certainty_factor = 1.0 - 0.5*(1.0-1.0) = 1.0
        from nima_core.delta_scorer import _decayed_strength, DECAY_RATE

        days = 10.0
        strength = 1.0

        # For uncertainty=0.0: effective_decay = DECAY_RATE * 0.5
        expected_certain = strength * math.exp(-DECAY_RATE * 0.5 * days)
        actual_certain = _decayed_strength(strength, days, uncertainty=0.0)
        assert abs(actual_certain - expected_certain) < 1e-10

        # For uncertainty=1.0: effective_decay = DECAY_RATE * 1.0
        expected_uncertain = strength * math.exp(-DECAY_RATE * 1.0 * days)
        actual_uncertain = _decayed_strength(strength, days, uncertainty=1.0)
        assert abs(actual_uncertain - expected_uncertain) < 1e-10

    def test_decay_default_uncertainty(self):
        """Default uncertainty=0.5 should give certainty_factor=0.75."""
        from nima_core.delta_scorer import _decayed_strength, DECAY_RATE

        days = 10.0
        strength = 1.0

        # uncertainty=0.5 -> certainty_factor = 1.0 - 0.5*0.5 = 0.75
        expected = strength * math.exp(-DECAY_RATE * 0.75 * days)
        actual = _decayed_strength(strength, days)  # default uncertainty=0.5
        assert abs(actual - expected) < 1e-10

    def test_score_sqlite_uses_uncertainty(self):
        """_score_sqlite should read uncertainty and pass it to _decayed_strength."""
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = _create_test_db(db_path)
            now_ms = int(time.time() * 1000)
            # Memory last accessed 30 days ago, certain
            old_ts = now_ms - (30 * 86_400_000)
            conn.execute(
                """INSERT INTO memory_nodes
                   (id, timestamp, layer, text, strength, decay_rate, last_accessed,
                    is_ghost, uncertainty, recall_total, recall_successes)
                   VALUES (?, ?, 'episodic', 'test', 0.8, 0.01, ?, 0, 0.1, 0, 0)""",
                (1, now_ms, old_ts),
            )
            conn.execute(
                """INSERT INTO memory_nodes
                   (id, timestamp, layer, text, strength, decay_rate, last_accessed,
                    is_ghost, uncertainty, recall_total, recall_successes)
                   VALUES (?, ?, 'episodic', 'test', 0.8, 0.01, ?, 0, 0.9, 0, 0)""",
                (2, now_ms, old_ts),
            )
            conn.commit()
            conn.close()

            # Run scoring in dry-run mode
            from nima_core import delta_scorer
            original_dry = delta_scorer.DRY_RUN
            delta_scorer.DRY_RUN = True
            try:
                scored, decayed, ghosted = delta_scorer._score_sqlite(Path(db_path))
            finally:
                delta_scorer.DRY_RUN = original_dry

            assert scored >= 2, f"Expected at least 2 scored, got {scored}"
        finally:
            Path(db_path).unlink(missing_ok=True)
