"""Tests for SOMNI-NIMA Phase 1 deliverables: config, uncertainty scorer, migration v9."""

from __future__ import annotations

import json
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


def _make_embedding_vec(values: list[float]) -> bytes:
    """Create embedding blob from an explicit float list (must be 768-long)."""
    assert len(values) == EMBED_DIM
    return struct.pack(f"{EMBED_DIM}f", *values)


def _create_test_db(db_path: str) -> sqlite3.Connection:
    """Create a minimal test database with memory_nodes + hebbian_edges."""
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
            session_key TEXT,
            embedding BLOB,
            strength REAL,
            last_accessed INTEGER,
            is_ghost INTEGER DEFAULT 0,
            uncertainty REAL DEFAULT 0.5,
            consolidation_epoch INTEGER DEFAULT 0,
            last_consolidated INTEGER,
            neighbor_mean_sim REAL
        );

        CREATE TABLE IF NOT EXISTS hebbian_edges (
            node_a         INTEGER NOT NULL,
            node_b         INTEGER NOT NULL,
            weight         REAL    NOT NULL DEFAULT 0.0,
            co_activations INTEGER NOT NULL DEFAULT 0,
            last_updated   TEXT,
            PRIMARY KEY (node_a, node_b)
        );
    """)
    conn.commit()
    return conn


def _insert_memory(
    conn: sqlite3.Connection,
    mem_id: int,
    embedding: bytes | None = None,
    timestamp: int | None = None,
    strength: float = 0.5,
    last_accessed: int | None = None,
    affect_json: str | None = None,
    is_ghost: int = 0,
    neighbor_mean_sim: float | None = None,
    uncertainty: float = 0.5,
) -> None:
    """Insert a single memory node."""
    now_ms = int(time.time() * 1000)
    conn.execute(
        """INSERT INTO memory_nodes
           (id, timestamp, layer, text, embedding, strength,
            last_accessed, affect_json, is_ghost, neighbor_mean_sim, uncertainty)
           VALUES (?, ?, 'episodic', ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            mem_id,
            timestamp or now_ms,
            f"memory_{mem_id}",
            embedding or _make_embedding(),
            strength,
            last_accessed,
            affect_json,
            is_ghost,
            neighbor_mean_sim,
            uncertainty,
        ),
    )
    conn.commit()


# ===========================================================================
# 1. Config params exist
# ===========================================================================


def test_somni_config_params_exist():
    """All 15 SOMNI config params must be importable with sane defaults."""
    from nima_core import config

    expected_attrs = [
        "SOMNI_ENABLED",
        "SOMNI_CONSOLIDATION_PERCENTILE",
        "SOMNI_SLEEP_LEARNING_RATE",
        "SOMNI_DREAM_RATIO",
        "SOMNI_NOISE_STD",
        "SOMNI_SLEEP_EPOCHS",
        "SOMNI_K_NEIGHBORS",
        "SOMNI_MAX_DREAM_MEMORIES",
        "SOMNI_MIN_CLUSTER_SIZE",
        "SOMNI_VOLATILITY_WINDOW_HOURS",
        "SOMNI_W_ISOLATION",
        "SOMNI_W_RECALL",
        "SOMNI_W_HEBBIAN",
        "SOMNI_W_VOLATILITY",
        "SOMNI_W_DRIFT",
    ]
    for attr in expected_attrs:
        assert hasattr(config, attr), f"Missing config param: {attr}"

    # Weights must sum to ~1.0
    total = (
        config.SOMNI_W_ISOLATION
        + config.SOMNI_W_RECALL
        + config.SOMNI_W_HEBBIAN
        + config.SOMNI_W_VOLATILITY
        + config.SOMNI_W_DRIFT
    )
    assert abs(total - 1.0) < 0.01, f"Weights sum to {total}, expected ~1.0"


# ===========================================================================
# 2. UncertaintyScorer importable
# ===========================================================================


def test_uncertainty_scorer_importable():
    """UncertaintyScorer must be importable from dream.uncertainty_scorer."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    assert UncertaintyScorer is not None


# ===========================================================================
# 3. Scorer instantiation with temp DB
# ===========================================================================


def test_scorer_instantiation(tmp_path):
    """UncertaintyScorer should instantiate with a temp database path."""
    db = tmp_path / "test.db"
    conn = _create_test_db(str(db))
    conn.close()

    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    scorer = UncertaintyScorer(db_path=str(db))
    assert scorer is not None
    assert scorer.db_path == str(db)


# ===========================================================================
# 4. score_isolation returns [0, 1]
# ===========================================================================


def test_score_isolation_identical_neighbors(tmp_path):
    """A memory identical to all neighbors should have low isolation (~0)."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "iso.db"
    conn = _create_test_db(str(db))

    # All embeddings are the same vector -> cosine sim = 1.0
    emb = _make_embedding(0.5)
    all_embeddings = {i: list(struct.unpack(f"{EMBED_DIM}f", emb)) for i in range(15)}
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db), k_neighbors=10)
    score = scorer.score_isolation(1, emb, all_embeddings)
    assert 0.0 <= score <= 1.0
    # Identical embeddings -> mean sim ~1.0 -> isolation ~0.0
    assert score < 0.1, f"Expected low isolation for identical vectors, got {score}"


def test_score_isolation_orthogonal_neighbors(tmp_path):
    """A memory orthogonal to all neighbors should have high isolation (~1)."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "iso2.db"
    conn = _create_test_db(str(db))
    conn.close()

    # Target: embedding along first dimension
    target_vec = [0.0] * EMBED_DIM
    target_vec[0] = 1.0
    target_emb = _make_embedding_vec(target_vec)

    # Neighbors: embeddings along other dimensions (orthogonal)
    all_embeddings: dict[int, list[float]] = {}
    all_embeddings[0] = target_vec  # the node itself
    for i in range(1, 15):
        v = [0.0] * EMBED_DIM
        v[i] = 1.0
        all_embeddings[i] = v

    scorer = UncertaintyScorer(db_path=str(db), k_neighbors=10)
    score = scorer.score_isolation(0, target_emb, all_embeddings)
    assert 0.0 <= score <= 1.0
    # Orthogonal -> cosine sim ~0.0 -> isolation ~1.0
    assert score > 0.9, f"Expected high isolation for orthogonal vectors, got {score}"


# ===========================================================================
# 5. score_recall returns [0, 1]
# ===========================================================================


def test_score_recall_recent_memory(tmp_path):
    """A recently stored memory should have lower recall uncertainty."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "recall.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    now_ms = int(time.time() * 1000)

    # Recently created, recently accessed, strong
    score = scorer.score_recall(
        last_accessed=now_ms,
        timestamp_ms=now_ms,
        strength=0.9,
    )
    assert 0.0 <= score <= 1.0
    assert score < 0.5, f"Recent strong memory should have low recall uncertainty, got {score}"


def test_score_recall_old_never_accessed(tmp_path):
    """An old memory never accessed should return 0.8."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "recall2.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    # 30 days ago, never accessed
    old_ts = int(time.time() * 1000) - 30 * 86_400_000
    score = scorer.score_recall(
        last_accessed=None,
        timestamp_ms=old_ts,
        strength=0.0,
    )
    assert score == pytest.approx(0.8, abs=0.01)


# ===========================================================================
# 6. score_hebbian returns [0, 1]
# ===========================================================================


def test_score_hebbian_strong_edges(tmp_path):
    """A node with strong Hebbian edges should have low uncertainty."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "hebb.db"
    conn = _create_test_db(str(db))

    # Insert strong edges: total weight = 3.0 (> 2.0 threshold)
    conn.execute(
        "INSERT INTO hebbian_edges (node_a, node_b, weight) VALUES (1, 2, 1.5)"
    )
    conn.execute(
        "INSERT INTO hebbian_edges (node_a, node_b, weight) VALUES (1, 3, 1.5)"
    )
    conn.commit()

    scorer = UncertaintyScorer(db_path=str(db))
    score = scorer.score_hebbian(1, conn)
    conn.close()

    assert 0.0 <= score <= 1.0
    # total_weight=3.0, min(1.0, 3.0/2.0)=1.0, 1.0-1.0=0.0
    assert score == pytest.approx(0.0, abs=0.01)


def test_score_hebbian_no_edges(tmp_path):
    """A node with no Hebbian edges should have max uncertainty (1.0)."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "hebb2.db"
    conn = _create_test_db(str(db))

    scorer = UncertaintyScorer(db_path=str(db))
    score = scorer.score_hebbian(999, conn)
    conn.close()

    assert score == pytest.approx(1.0, abs=0.01)


# ===========================================================================
# 7. score_volatility returns [0, 1]
# ===========================================================================


def _make_affect_json(**overrides) -> str:
    """Create a Panksepp affect JSON string."""
    defaults = {
        "SEEKING": 0.3, "RAGE": 0.1, "FEAR": 0.1,
        "LUST": 0.0, "CARE": 0.3, "PANIC": 0.1, "PLAY": 0.2,
    }
    defaults.update(overrides)
    return json.dumps(defaults)


def test_score_volatility_calm_window(tmp_path):
    """Memories in a calm (uniform) affect window should have low volatility."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "vol.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    now_ms = int(time.time() * 1000)

    # All memories have nearly identical affect
    calm_affect = _make_affect_json()
    memories = [
        {"id": i, "timestamp": now_ms + i * 1000, "affect_json": calm_affect}
        for i in range(5)
    ]

    score = scorer._score_volatility_batch(0, now_ms, memories)
    assert 0.0 <= score <= 1.0
    # Identical affects -> L1 distance = 0 -> volatility = 0
    assert score < 0.1, f"Expected low volatility for calm window, got {score}"


def test_score_volatility_volatile_window(tmp_path):
    """Memories in a volatile affect window should have high volatility."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "vol2.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    now_ms = int(time.time() * 1000)

    # Wildly different affect states
    affects = [
        _make_affect_json(SEEKING=1.0, RAGE=0.0, FEAR=0.0, PANIC=0.0),
        _make_affect_json(SEEKING=0.0, RAGE=1.0, FEAR=0.0, PANIC=0.0),
        _make_affect_json(SEEKING=0.0, RAGE=0.0, FEAR=1.0, PANIC=0.0),
        _make_affect_json(SEEKING=0.0, RAGE=0.0, FEAR=0.0, PANIC=1.0),
    ]
    memories = [
        {"id": i + 1, "timestamp": now_ms + i * 1000, "affect_json": affects[i]}
        for i in range(4)
    ]

    score = scorer._score_volatility_batch(0, now_ms, memories)
    assert 0.0 <= score <= 1.0
    assert score > 0.5, f"Expected high volatility for diverse affects, got {score}"


# ===========================================================================
# 8. score_drift returns [0, 1]
# ===========================================================================


def test_score_drift_no_baseline(tmp_path):
    """No stored mean sim should return 0.3 default."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "drift.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    assert scorer.score_drift(0.5, None) == pytest.approx(0.3, abs=0.01)
    assert scorer.score_drift(0.5, 0.0) == pytest.approx(0.3, abs=0.01)


def test_score_drift_same_value(tmp_path):
    """Same current and stored mean sim should return 0.0 (no drift)."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "drift2.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    assert scorer.score_drift(0.7, 0.7) == pytest.approx(0.0, abs=0.01)


def test_score_drift_proportional(tmp_path):
    """Different current and stored values should produce proportional drift."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "drift3.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    # |0.8 - 0.5| = 0.3
    score = scorer.score_drift(0.8, 0.5)
    assert 0.0 <= score <= 1.0
    assert score == pytest.approx(0.3, abs=0.01)

    # |0.2 - 0.9| = 0.7
    score2 = scorer.score_drift(0.2, 0.9)
    assert score2 == pytest.approx(0.7, abs=0.01)


# ===========================================================================
# 9. select_for_consolidation returns correct percentile
# ===========================================================================


def test_select_for_consolidation(tmp_path):
    """Top percentile by uncertainty should be selected."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "select.db"
    conn = _create_test_db(str(db))
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    scores = [{"id": i, "uncertainty": i / 10.0} for i in range(10)]
    selected = scorer.select_for_consolidation(scores, percentile=0.30)

    assert len(selected) == 3  # top 30% of 10
    assert 9 in selected  # highest uncertainty
    assert 8 in selected
    assert 7 in selected


def test_select_for_consolidation_empty():
    """Empty scores should return empty list."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    scorer = UncertaintyScorer.__new__(UncertaintyScorer)
    assert scorer.select_for_consolidation([], percentile=0.30) == []


# ===========================================================================
# 10. Composite score is weighted correctly
# ===========================================================================


def test_composite_score_weighted(tmp_path):
    """Composite uncertainty must match the weighted formula from config."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer, _clamp01
    from nima_core import config

    db = tmp_path / "composite.db"
    conn = _create_test_db(str(db))

    # Insert enough memories with known embeddings for a full score_all pass
    now_ms = int(time.time() * 1000)
    emb = _make_embedding(0.5)
    for i in range(1, 16):
        _insert_memory(
            conn,
            mem_id=i,
            embedding=emb,
            timestamp=now_ms - i * 60_000,
            strength=0.5,
            last_accessed=now_ms - i * 120_000,
            affect_json=_make_affect_json(),
            neighbor_mean_sim=0.5,
        )
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db), k_neighbors=5)
    results = scorer.score_all(limit=20)

    assert len(results) > 0, "score_all should return results"

    for r in results:
        expected = _clamp01(
            config.SOMNI_W_ISOLATION * r["isolation"]
            + config.SOMNI_W_RECALL * r["recall"]
            + config.SOMNI_W_HEBBIAN * r["hebbian"]
            + config.SOMNI_W_VOLATILITY * r["volatility"]
            + config.SOMNI_W_DRIFT * r["drift"]
        )
        assert r["uncertainty"] == pytest.approx(expected, abs=1e-6), (
            f"Memory {r['id']}: uncertainty {r['uncertainty']} != expected {expected}"
        )


# ===========================================================================
# 11. Migration v9 adds correct columns
# ===========================================================================


def test_migration_v9_adds_uncertainty_columns(tmp_path):
    """Migration v9 should add SOMNI columns to memory_nodes."""
    db = tmp_path / "mig9.db"
    conn = sqlite3.connect(str(db))

    # Create a bare memory_nodes table WITHOUT uncertainty columns
    conn.execute("""
        CREATE TABLE memory_nodes (
            id INTEGER PRIMARY KEY,
            timestamp INTEGER,
            layer TEXT,
            text TEXT,
            embedding BLOB,
            strength REAL,
            last_accessed INTEGER,
            is_ghost INTEGER DEFAULT 0,
            affect_json TEXT
        )
    """)
    # Also need hebbian_edges for migration 8 (prerequisite)
    conn.execute("""
        CREATE TABLE hebbian_edges (
            node_a         INTEGER NOT NULL,
            node_b         INTEGER NOT NULL,
            weight         REAL    NOT NULL DEFAULT 0.0,
            co_activations INTEGER NOT NULL DEFAULT 0,
            last_updated   TEXT,
            PRIMARY KEY (node_a, node_b)
        )
    """)
    conn.commit()
    conn.close()

    from nima_core.storage.migration_manager import MigrationManager, get_default_migrations

    mm = MigrationManager(str(db))
    mm.initialize()

    # Register only the SOMNI uncertainty migration (v11)
    migrations = get_default_migrations()
    v11 = [m for m in migrations if m.version == 11][0]
    mm.register_migration(
        version=v11.version,
        name=v11.name,
        description=v11.description,
        sql=v11.sql,
    )
    applied = mm.run_migrations()

    assert len(applied) == 1, f"Expected 1 migration applied, got {len(applied)}"

    # Verify columns exist
    conn = sqlite3.connect(str(db))
    cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(memory_nodes)").fetchall()
    }
    conn.close()

    for col in ("uncertainty", "consolidation_epoch", "last_consolidated", "neighbor_mean_sim"):
        assert col in cols, f"Missing column after migration v9: {col}"


def test_migration_v9_sql_structure():
    """SOMNI uncertainty migration SQL should reference the expected columns and indexes."""
    from nima_core.storage.migration_manager import get_default_migrations

    migrations = get_default_migrations()
    v11 = [m for m in migrations if m.version == 11]
    assert len(v11) == 1, "Migration v11 (SOMNI uncertainty) not found"

    sql = v11[0].sql
    assert "uncertainty" in sql
    assert "consolidation_epoch" in sql
    assert "last_consolidated" in sql
    assert "neighbor_mean_sim" in sql
    assert "idx_memory_nodes_uncertainty" in sql
    assert "idx_memory_nodes_consolidation_epoch" in sql


# ===========================================================================
# 12. Schema includes new SOMNI tables
# ===========================================================================


def test_schema_includes_somni_tables():
    """unified_db._create_schema should create somni_consolidation_runs and dream_memories."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.unified_db import get_unified_conn

        conn = get_unified_conn(db_path=tmp_path)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        conn.close()

        assert "somni_consolidation_runs" in tables, "Missing table: somni_consolidation_runs"
        assert "dream_memories" in tables, "Missing table: dream_memories"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_somni_consolidation_runs_columns():
    """somni_consolidation_runs should have expected columns."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.unified_db import get_unified_conn

        conn = get_unified_conn(db_path=tmp_path)
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(somni_consolidation_runs)").fetchall()
        }
        conn.close()

        expected = {
            "id", "session_id", "phase", "started_at", "ended_at",
            "memories_scored", "memories_selected", "memories_reactivated",
            "memories_integrated", "memories_stabilized", "uncertainty_threshold",
            "dream_memories_generated", "hebbian_edges_strengthened", "bot_name",
        }
        for col in expected:
            assert col in cols, f"Missing column in somni_consolidation_runs: {col}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_dream_memories_columns():
    """dream_memories should have expected columns."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.unified_db import get_unified_conn

        conn = get_unified_conn(db_path=tmp_path)
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(dream_memories)").fetchall()
        }
        conn.close()

        expected = {
            "id", "source_cluster", "text", "embedding",
            "uncertainty", "layer", "created_at",
            "consolidation_session", "strength",
        }
        for col in expected:
            assert col in cols, f"Missing column in dream_memories: {col}"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


# ===========================================================================
# Extra: persist_scores round-trip
# ===========================================================================


def test_persist_scores_roundtrip(tmp_path):
    """persist_scores should write uncertainty back to memory_nodes."""
    from nima_core.dream.uncertainty_scorer import UncertaintyScorer

    db = tmp_path / "persist.db"
    conn = _create_test_db(str(db))
    _insert_memory(conn, 1, uncertainty=0.5)
    _insert_memory(conn, 2, uncertainty=0.5)
    conn.close()

    scorer = UncertaintyScorer(db_path=str(db))
    scores = [
        {"id": 1, "uncertainty": 0.9, "_neighbor_mean_sim": 0.3},
        {"id": 2, "uncertainty": 0.1, "_neighbor_mean_sim": 0.8},
    ]
    count = scorer.persist_scores(scores)
    assert count == 2

    conn = sqlite3.connect(str(db))
    rows = conn.execute(
        "SELECT id, uncertainty, neighbor_mean_sim FROM memory_nodes ORDER BY id"
    ).fetchall()
    conn.close()

    assert rows[0] == (1, 0.9, 0.3)
    assert rows[1] == (2, 0.1, 0.8)
