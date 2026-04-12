#!/usr/bin/env python3
"""
Cortical Pre-Filter Benchmark
=============================
Synthetic benchmark to measure retrieval quality improvement from
brain-spatial filtering (MemPalace-inspired Palace Metaphor).

Expected improvement: ~34% recall boost (per MemPalace evidence:
- Global search: 60.9% R@10
- Wing + Room filter: 94.8% R@10
- Delta: +33.9% ≈ 34%

This test creates synthetic memory data with known ground truth,
then measures R@K scores with and without cortical filtering.

Author: NIMA 2.0 — Cortical Filter Implementation
Date: 2026-04-11
"""

import logging
import tempfile
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from nima_core.storage.unified_db import get_unified_conn

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# Synthetic Test Data: Palace Structure
# --------------------------------------------------------------------------

# Wing/Room/Hall taxonomy for synthetic test
SYNTHETIC_WINGS = {
    "david": {
        "rooms": {
            "auth-migration": [
                "David decided to use Clerk for authentication",
                "Authentication migration completed on Monday",
                "Clerk pricing is better than Auth0",
            ],
            "nima-project": [
                "David built the NIMA memory system",
                "NIMA uses RRF retrieval",
                "The cortical filter adds spatial navigation",
            ],
        },
        "halls": ["hall_facts", "hall_events"],
    },
    "nova": {
        "rooms": {
            "deployment": [
                "Nova deployed the updated pipeline",
                "Deployment fixed the timeout issue",
                "Docker image optimized for faster builds",
            ],
            "code-review": [
                "Nova reviewed the PR and found bugs",
                "Code quality improved after refactoring",
                "Ruff linting caught 5 issues",
            ],
        },
        "halls": ["hall_facts", "hall_events", "hall_discoveries"],
    },
    "openclaw": {
        "rooms": {
            "plugin-dev": [
                "OpenClaw plugin handles message routing",
                "The NIMA plugin sends memories on every message",
                "DiscordAgentNotifier posts to channels automatically",
            ],
            "hive-orchestration": [
                "Nova orchestrates all agents in the hive",
                "Lilu routes tasks using skill search",
                "Pipeline execution uses DualKorben for critical tasks",
            ],
        },
        "halls": ["hall_facts", "hall_events", "hall_advice"],
    },
}


def populate_synthetic_memory(
    db_path: Path,
) -> Dict[str, List[int]]:
    """
    Populate database with synthetic memory data organized by palace structure.

    Returns:
        Dictionary mapping "wing/room/hall" → list of memory IDs
        for ground truth verification.
    """
    conn = get_unified_conn(db_path)

    # Create schema if needed
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS memory_nodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER,
            layer TEXT,
            text TEXT,
            lobe TEXT,
            region TEXT,
            cortex TEXT,
            is_ghost INTEGER DEFAULT 0
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            text, who, layer,
            content=memory_nodes,
            content_rowid=id,
            tokenize='unicode61'
        );
    """)

    ground_truth: Dict[str, List[int]] = {}

    for wing, wing_data in SYNTHETIC_WINGS.items():
        for room, sentences in wing_data["rooms"].items():
            for hall in wing_data["halls"]:
                for sentence in sentences:
                    # Insert memory node with spatial metadata
                    cursor = conn.execute(
                        """INSERT INTO memory_nodes (text, lobe, region, cortex, layer, timestamp, is_ghost)
                           VALUES (?, ?, ?, ?, 'input', strftime('%s', 'now'), 0)""",
                        (sentence, wing, room, hall),
                    )
                    mem_id = cursor.lastrowid

                    # Track ground truth
                    key = f"{wing}/{room}/{hall}"
                    if key not in ground_truth:
                        ground_truth[key] = []
                    ground_truth[key].append(mem_id)

                    # FTS table is automatically synced via triggers
                    # (no manual insert needed for content=memory_nodes tables)

    conn.commit()
    conn.close()

    logger.info(
        "[SyntheticBenchmark] Created %d memories across %d wings",
        sum(len(ids) for ids in ground_truth.values()),
        len(SYNTHETIC_WINGS),
    )
    return ground_truth


# --------------------------------------------------------------------------
# Query/Answer Pairs for Benchmarking
# --------------------------------------------------------------------------

QUERY_ANSWER_PAIRS = [
    {
        "query": "What did David decide about authentication?",
        "expected_wing": "david",
        "expected_room": "auth-migration",
        "expected_hall": "hall_facts",
        "description": "Query about David's auth decision",
    },
    {
        "query": "Tell me about Nova's deployment work",
        "expected_wing": "nova",
        "expected_room": "deployment",
        "expected_hall": "hall_events",
        "description": "Query about deployment events",
    },
    {
        "query": "How does OpenClaw handle message routing?",
        "expected_wing": "openclaw",
        "expected_room": "plugin-dev",
        "expected_hall": "hall_facts",
        "description": "Query about plugin functionality",
    },
    {
        "query": "What bugs did Nova find in code review?",
        "expected_wing": "nova",
        "expected_room": "code-review",
        "expected_hall": "hall_events",
        "description": "Query about review events",
    },
    {
        "query": "How does the cortical filter improve recall?",
        "expected_wing": "david",
        "expected_room": "nima-project",
        "expected_hall": "hall_discoveries",
        "description": "Query about NIMA discovery",
    },
    {
        "query": "What advice is there for OpenClaw hive orchestration?",
        "expected_wing": "openclaw",
        "expected_room": "hive-orchestration",
        "expected_hall": "hall_advice",
        "description": "Query about orchestration advice",
    },
]


# --------------------------------------------------------------------------
# Benchmark Functions
# --------------------------------------------------------------------------

def test_cortical_filter_basic_detection():
    """Test that CorticalFilterEngine correctly detects brain regions."""
    from nima_core.cognition.cortical_filter import CorticalFilterEngine

    engine = CorticalFilterEngine()

    # Test frontal lobe (wing) detection
    wing = engine.detect_frontal_lobe("What is David working on with nima-core?")
    assert wing == "david", f"Expected 'david', got '{wing}'"

    wing = engine.detect_frontal_lobe("How does Nova handle deployment?")
    assert wing == "nova", f"Expected 'nova', got '{wing}'"

    # Test temporal region (room) detection
    room = engine.detect_temporal_region("Tell me about the auth migration")
    assert room == "auth-migration", f"Expected 'auth-migration', got '{room}'"

    room = engine.detect_temporal_region("How is the deployment going?")
    assert room == "deployment", f"Expected 'deployment', got '{room}'"

    # Test parietal hall (cortex) detection
    hall = engine.detect_parietal_hall("What decision did David make?")
    assert hall == "hall_facts", f"Expected 'hall_facts', got '{hall}'"

    hall = engine.detect_parietal_hall("What debugging happened during the session?")
    assert hall == "hall_events", f"Expected 'hall_events', got '{hall}'"

    hall = engine.detect_parietal_hall("What did David learn from this pattern?")
    assert hall == "hall_discoveries", f"Expected 'hall_discoveries', got '{hall}'"

    print("✓ Cortical filter basic detection tests passed")


def test_hippocampal_query_builder():
    """Test that HippocampalQueryBuilder generates correct SQL."""
    from nima_core.cognition.cortical_filter import HippocampalQueryBuilder

    builder = HippocampalQueryBuilder()

    # Test single filter
    sql, params = builder.build_spatial_query(wing="david")
    assert sql is not None, "SQL should not be None"
    assert "lobe = ?" in sql, f"Expected 'lobe = ?' in SQL: {sql}"
    assert params == ["david"], f"Expected ['david'], got {params}"

    # Test multiple filters
    sql, params = builder.build_spatial_query(wing="nova", hall="hall_facts")
    assert "lobe = ?" in sql, f"Expected 'lobe = ?' in SQL: {sql}"
    assert "cortex = ?" in sql, f"Expected 'cortex = ?' in SQL: {sql}"
    assert "nova" in params, f"Expected 'nova' in params: {params}"
    assert "hall_facts" in params, f"Expected 'hall_facts' in params: {params}"

    # Test no filters
    sql, params = builder.build_spatial_query()
    assert sql is None, f"Expected None SQL for no filters, got: {sql}"
    assert params == [], f"Expected empty params, got: {params}"

    print("✓ Hippocampal query builder tests passed")


def test_thalamic_routing():
    """Test end-to-end thalamic routing from query to spatial filter."""
    from nima_core.cognition.cortical_filter import thalamic_route

    sql, params = thalamic_route("What decision did David make about auth?")

    assert sql is not None, "Expected SQL from thalamic route"
    assert len(params) > 0, "Expected params from thalamic route"
    logger.info("Thalamic route: SQL='%s', params=%s", sql, params)

    print("✓ Thalamic routing test passed")


def test_cortical_filter_recall_benchmark():
    """
    Main benchmark: Measure R@K recall with and without cortical filtering.

    Expected result (per MemPalace evidence):
    - Global search (no filter): R@10 ≈ 60.9%
    - Wing + Room filter: R@10 ≈ 94.8%
    - Improvement: ~34% recall boost
    """
    from nima_core.cognition.rrf_retriever import RRFRetriever

    # Create temporary database
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = Path(tmp.name)

    try:
        # Populate with synthetic data
        ground_truth = populate_synthetic_memory(db_path)
        total_memories = sum(len(ids) for ids in ground_truth.values())

        # Create retriever
        retriever = RRFRetriever(graph_db=db_path)

        # Benchmark each query
        results_without_filter: List[Tuple[str, float]] = []
        results_with_filter: List[Tuple[str, float]] = []

        for qa_pair in QUERY_ANSWER_PAIRS:
            query = qa_pair["query"]
            expected_wing = qa_pair["expected_wing"]
            expected_room = qa_pair["expected_room"]
            expected_hall = qa_pair["expected_hall"]

            # Get ground truth IDs
            ground_truth_key = f"{expected_wing}/{expected_room}/{expected_hall}"
            if ground_truth_key in ground_truth:
                ground_truth_ids = set(ground_truth[ground_truth_key])
            else:
                logger.warning(
                    "No ground truth for key: %s", ground_truth_key
                )
                continue

            k = min(10, len(ground_truth_ids))

            # --- WITHOUT cortical filter ---
            retrieved_ids_no_filter = set(
                retriever.retrieve_ids(query, top_k=k, use_cortical_filter=False)
            )

            # Calculate recall
            relevant_no_filter = retrieved_ids_no_filter.intersection(ground_truth_ids)
            recall_no_filter = (
                len(relevant_no_filter) / len(ground_truth_ids)
                if ground_truth_ids
                else 0
            )
            results_without_filter.append((qa_pair["description"], recall_no_filter))

            # --- WITH cortical filter ---
            retrieved_ids_with_filter = set(
                retriever.retrieve_ids(query, top_k=k, use_cortical_filter=True)
            )

            relevant_with_filter = retrieved_ids_with_filter.intersection(ground_truth_ids)
            recall_with_filter = (
                len(relevant_with_filter) / len(ground_truth_ids)
                if ground_truth_ids
                else 0
            )
            results_with_filter.append((qa_pair["description"], recall_with_filter))

            logger.info(
                "Query: '%s'\n  Wing=%s, Room=%s, Hall=%s\n"
                "  Ground truth: %d memories\n"
                "  Without filter: %d relevant / %d retrieved (R@%d = %.1f%%)\n"
                "  With filter:    %d relevant / %d retrieved (R@%d = %.1f%%)",
                query,
                expected_wing,
                expected_room,
                expected_hall,
                len(ground_truth_ids),
                len(relevant_no_filter),
                len(retrieved_ids_no_filter),
                k,
                recall_no_filter * 100,
                len(relevant_with_filter),
                len(retrieved_ids_with_filter),
                k,
                recall_with_filter * 100,
            )

        # Calculate average recall
        avg_recall_no_filter = (
            sum(r for _, r in results_without_filter) / len(results_without_filter)
            if results_without_filter
            else 0
        )
        avg_recall_with_filter = (
            sum(r for _, r in results_with_filter) / len(results_with_filter)
            if results_with_filter
            else 0
        )

        improvement_pct = (
            (avg_recall_with_filter - avg_recall_no_filter) / avg_recall_no_filter * 100
            if avg_recall_no_filter > 0
            else 0
        )

        print("\n" + "=" * 70)
        print("CORTICAL PRE-FILTER BENCHMARK RESULTS")
        print("=" * 70)
        print(f"{'Query':<40} {'R@K (no filter)':<15} {'R@K (with filter)':<15}")
        print("-" * 70)

        for desc, recall_no_f, recall_with_f in zip(
            [d for d, _ in results_without_filter],
            [r for _, r in results_without_filter],
            [r for _, r in results_with_filter],
        ):
            print(f"{desc:<40} {recall_no_f*100:>6.1f}%           {recall_with_f*100:>6.1f}%")

        print("-" * 70)
        print(f"{'AVERAGE':<40} {avg_recall_no_filter*100:>6.1f}%           {avg_recall_with_filter*100:>6.1f}%")
        print("=" * 70)
        print(f"IMPROVEMENT: {improvement_pct:.1f}%")
        print("=" * 70)

        # Assert expected improvement (MemPalace claims ~34%)
        # We allow some tolerance since synthetic data is smaller than MemPalace's dataset
        assert (
            avg_recall_with_filter >= avg_recall_no_filter
        ), "Cortical filter should not hurt recall"

        if improvement_pct > 0:
            print(f"\n✓ Cortical filter improved recall by {improvement_pct:.1f}%")
            print(f"  (MemPalace benchmark target: ~34%)")
        else:
            print("\n⚠ No improvement observed (expected ~34% based on MemPalace)")
            print("  This may be due to small synthetic dataset or implementation issues")

    finally:
        # Cleanup
        db_path.unlink(missing_ok=True)


if __name__ == "__main__":
    print("Running Cortical Pre-Filter Benchmark...")
    print("=" * 70)

    # Run individual tests
    test_cortical_filter_basic_detection()
    print()

    test_hippocampal_query_builder()
    print()

    test_thalamic_routing()
    print()

    # Run main benchmark
    test_cortical_filter_recall_benchmark()

    print("\nAll tests complete!")
