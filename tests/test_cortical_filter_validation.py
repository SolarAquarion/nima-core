#!/usr/bin/env python3
"""
Cortical Pre-Filter Validation Test
====================================
Simpler validation that tests the core functionality:

1. Brain region detection from queries
2. Spatial SQL query generation
3. Thalamic routing end-to-end
4. Memory filtering by spatial metadata

Author: NIMA 2.0 — Cortical Filter Implementation
Date: 2026-04-11
"""

import logging
import tempfile
from pathlib import Path
from typing import Dict, List

import pytest

from nima_core.cognition.cortical_filter import (
    CorticalFilterEngine,
    HippocampalQueryBuilder,
    thalamic_route,
)
from nima_core.storage.unified_db import get_unified_conn

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# Test 1: Brain Region Detection
# --------------------------------------------------------------------------


def test_frontal_lobe_detection():
    """Frontal lobe (wing) detects project/person context."""
    engine = CorticalFilterEngine()

    # Personal context
    assert engine.detect_frontal_lobe("David is working on nima-core") == "person_David Dorta"
    assert engine.detect_frontal_lobe("Nova fixed the deployment bug") == "person_nova"
    assert engine.detect_frontal_lobe("OpenClaw plugin updated") == "openclaw"

    # No match
    assert engine.detect_frontal_lobe("What is the weather?") is None


def test_temporal_region_detection():
    """Temporal region (room) detects semantic topics."""
    engine = CorticalFilterEngine()

    # Auth topic
    assert engine.detect_temporal_region("Auth migration is done") == "admin"
    assert engine.detect_temporal_region("Use Clerk for authentication") == "admin"

    # Deployment topic
    assert engine.detect_temporal_region("Deploying to production") == "admin"
    assert engine.detect_temporal_region("Docker image updated") == "admin"

    # Testing topic
    assert engine.detect_temporal_region("Running pytest tests") == "test"

    # Multiple keywords → most frequent wins
    assert engine.detect_temporal_region(
        "Testing the deployment with Docker and pytest"
    ) == "test"  # 'test' appears twice (testing, pytest)


def test_parietal_hall_detection():
    """Parietal hall (cortex/memory type) detects memory category."""
    engine = CorticalFilterEngine()

    # Facts
    assert engine.detect_parietal_hall("David decided to use Clerk") == "hall_facts"
    assert engine.detect_parietal_hall("We configured the system") == "hall_facts"

    # Events
    assert engine.detect_parietal_hall("Debugged the deployment issue") == "hall_events"
    assert engine.detect_parietal_hall("Fixed the session bug") == "hall_events"

    # Discoveries
    assert engine.detect_parietal_hall("We discovered a pattern here") == "hall_discoveries"
    assert engine.detect_parietal_hall("I learned something important") == "hall_discoveries"

    # Preferences
    assert engine.detect_parietal_hall("I prefer Clerk over Auth0") == "hall_preferences"
    assert engine.detect_parietal_hall("I don't like this approach") == "hall_preferences"

    # Advice
    assert engine.detect_parietal_hall("Recommendation: use Clerk") == "hall_advice"
    assert engine.detect_parietal_hall("What's the best practice here?") == "hall_advice"


def test_all_regions_combined():
    """Detect all three brain regions from a single query."""
    engine = CorticalFilterEngine()

    regions = engine.detect_all_regions(
        "What decision did David make about the auth migration?"
    )

    assert regions["wing"] == "person_David Dorta"
    assert regions["room"] == "admin"
    assert regions["hall"] == "hall_facts"


# --------------------------------------------------------------------------
# Test 2: Hippocampal Query Builder
# --------------------------------------------------------------------------


def test_spatial_query_single_filter():
    """Build SQL with a single wing filter."""
    builder = HippocampalQueryBuilder()

    sql, params = builder.build_spatial_query(wing="david")

    assert sql is not None, "SQL should not be None"
    assert "is_ghost = 0" in sql
    assert "lobe = ?" in sql
    assert params == ["david"]


def test_spatial_query_multiple_filters():
    """Build SQL with wing + room + hall."""
    builder = HippocampalQueryBuilder()

    sql, params = builder.build_spatial_query(
        wing="nova", room="deployment", hall="hall_facts"
    )

    assert sql is not None
    assert "lobe = ?" in sql
    assert "region = ?" in sql
    assert "cortex = ?" in sql
    assert "nova" in params
    assert "deployment" in params
    assert "hall_facts" in params


def test_spatial_query_no_filters():
    """Build SQL returns None when no filters provided."""
    builder = HippocampalQueryBuilder()

    sql, params = builder.build_spatial_query()

    assert sql is None
    assert params == []


def test_full_select_query():
    """Build complete SELECT query with ORDER BY and LIMIT."""
    builder = HippocampalQueryBuilder()

    sql, params = builder.build_full_select(
        wing="david", hall="hall_facts", order_by="timestamp DESC", limit=10
    )

    assert "SELECT id FROM memory_nodes" in sql
    assert "is_ghost = 0" in sql
    assert "lobe = ?" in sql
    assert "cortex = ?" in sql
    assert "ORDER BY timestamp DESC" in sql
    assert "LIMIT 10" in sql
    assert params == ["david", "hall_facts"]


# --------------------------------------------------------------------------
# Test 3: Thalamic Routing (End-to-End)
# --------------------------------------------------------------------------


def test_thalamic_route_with_filters():
    """Thalamic routing detects brain regions and builds SQL."""
    sql, params = thalamic_route(
        "What decision did David make about the auth migration?"
    )

    assert sql is not None, "Expected SQL from thalamic route"
    assert len(params) > 0, "Expected params from thalamic route"
    assert "person_David Dorta" in params
    assert "admin" in params or "hall_facts" in params


def test_thalamic_route_no_filters():
    """Thalamic routing returns None for queries with no brain region matches."""
    sql, params = thalamic_route("What is the weather today?")

    # Weather query has no project/person/topic keywords — no spatial filter
    assert sql is None, "Weather query should have no spatial filter"
    assert params == [], "Weather query should have no params"


# --------------------------------------------------------------------------
# Test 4: Memory Filtering Integration
# --------------------------------------------------------------------------


def create_test_database(db_path: Path) -> Dict[str, List[int]]:
    """Create a test database with spatial metadata."""
    conn = get_unified_conn(db_path)

    # Create schema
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

    # Insert synthetic memories
    test_memories = [
        # David + auth-migration + hall_facts
        {
            "text": "David decided to use Clerk for authentication",
            "lobe": "person_David Dorta",
            "region": "admin",
            "cortex": "hall_facts",
        },
        {
            "text": "Authentication migration completed on Monday",
            "lobe": "person_David Dorta",
            "region": "admin",
            "cortex": "hall_facts",
        },
        # Nova + deployment + hall_events
        {
            "text": "Nova deployed the updated pipeline",
            "lobe": "person_nova",
            "region": "admin",
            "cortex": "hall_events",
        },
        {
            "text": "Deployment fixed the timeout issue",
            "lobe": "person_nova",
            "region": "admin",
            "cortex": "hall_events",
        },
        # OpenClaw + plugin-dev + hall_facts
        {
            "text": "OpenClaw plugin handles message routing",
            "lobe": "openclaw",
            "region": "plugin-dev",
            "cortex": "hall_facts",
        },
    ]

    ground_truth: Dict[str, List[int]] = {}

    for mem in test_memories:
        cursor = conn.execute(
            """INSERT INTO memory_nodes (text, lobe, region, cortex, layer, timestamp, is_ghost)
               VALUES (?, ?, ?, ?, 'input', strftime('%s', 'now'), 0)""",
            (mem["text"], mem["lobe"], mem["region"], mem["cortex"]),
        )
        mem_id = cursor.lastrowid

        # Track ground truth by wing/room/hall
        key = f'{mem["lobe"]}/{mem["region"]}/{mem["cortex"]}'
        if key not in ground_truth:
            ground_truth[key] = []
        ground_truth[key].append(mem_id)

    conn.commit()
    conn.close()

    return ground_truth


def test_spatial_filtering():
    """Test that cortical filter correctly restricts retrieval candidates."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = Path(tmp.name)

    try:
        # Create test DB
        ground_truth = create_test_database(db_path)

        # Test 1: Get all memories for david/auth-migration/hall_facts
        key = "person_David Dorta/admin/hall_facts"
        expected_ids = set(ground_truth[key])

        # Use cortical filter to build SQL
        builder = HippocampalQueryBuilder()
        sql, params = builder.build_spatial_query(
            wing="person_David Dorta", room="admin", hall="hall_facts"
        )

        conn = get_unified_conn(db_path)
        try:
            query = f"SELECT id FROM memory_nodes WHERE {sql}"
            rows = conn.execute(query, params).fetchall()
            filtered_ids = {row[0] for row in rows}
        finally:
            conn.close()

        assert filtered_ids == expected_ids, (
            f"Expected {expected_ids}, got {filtered_ids}"
        )
        assert len(filtered_ids) == 2, f"Expected 2 memories, got {len(filtered_ids)}"

        logger.info(
            "✓ Cortex filter correctly restricted to %d memories (expected: %d)",
            len(filtered_ids),
            len(expected_ids),
        )

        # Test 2: Filter should exclude memories from other wings
        all_ids = set()
        for ids in ground_truth.values():
            all_ids.update(ids)

        non_david_ids = all_ids - filtered_ids
        assert len(non_david_ids) > 0, "Should have non-David memories for comparison"

        # Verify filter excluded non-David memories
        assert filtered_ids.isdisjoint(non_david_ids), (
            f"Filter should exclude non-David memories, but got overlap: "
            f"{filtered_ids & non_david_ids}"
        )

        logger.info("✓ Cortex filter correctly excluded %d non-matching memories", len(non_david_ids))

    finally:
        db_path.unlink(missing_ok=True)


def test_cortical_retriever_integration():
    """Test that RRFRetriever integrates cortical filter."""
    from nima_core.cognition.rrf_retriever import RRFRetriever

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        db_path = Path(tmp.name)

    try:
        # Create test DB
        ground_truth = create_test_database(db_path)

        # Create retriever
        retriever = RRFRetriever(graph_db=db_path)

        # Test 1: Verify retriever has cortical filter components
        assert hasattr(retriever, "_cortical_filter")
        assert hasattr(retriever, "_hippocampal_builder")

        # Test 2: Thalamic route should work with a test query
        query = "What did David decide about authentication?"
        spatial_ids = retriever._thalamic_route(query)

        # Should detect david/auth-migration region
        assert spatial_ids is not None, "Expected spatial IDs from thalamic route"

        # Should match the ground truth
        expected_key = "person_David Dorta/admin/hall_facts"
        if expected_key in ground_truth:
            expected_ids = set(ground_truth[expected_key])
            assert set(spatial_ids) == expected_ids, (
                f"Expected {expected_ids}, got {spatial_ids}"
            )

        logger.info("✓ RRFRetriever successfully integrated with cortical filter")

    finally:
        db_path.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Summary
# --------------------------------------------------------------------------


def test_overall_cortical_filter_functionality():
    """Integration test validating the complete cortical filter pipeline."""
    print("\n" + "=" * 70)
    print("CORTICAL PRE-FILTER VALIDATION SUMMARY")
    print("=" * 70)

    # Test 1: Detection
    engine = CorticalFilterEngine()
    regions = engine.detect_all_regions(
        "What decision did David make about auth migration?"
    )
    print(f"1. Brain Region Detection:")
    print(f"   Query: 'What decision did David make about auth migration?'")
    print(f"   Wing:  {regions['wing']}")
    print(f"   Room:  {regions['room']}")
    print(f"   Hall:  {regions['hall']}")
    passed = any(regions.values())
    print(f"   {'✓ PASS' if passed else '✗ FAIL'}")
    print()

    # Test 2: Query Building
    builder = HippocampalQueryBuilder()
    sql, params = builder.build_spatial_query(
        wing="person_David Dorta", room="admin", hall="hall_facts"
    )
    print(f"2. Hippocampal Query Builder:")
    print(f"   SQL: {sql}")
    print(f"   Params: {params}")
    passed = bool(sql and len(params) == 3)
    print(f"   {'✓ PASS' if passed else '✗ FAIL'}")
    print()

    # Test 3: Thalamic Routing
    sql, params = thalamic_route("Deployment issue fixed by Nova")
    print(f"3. Thalamic Routing:")
    print(f"   Query: 'Deployment issue fixed by Nova'")
    print(f"   SQL: {sql}")
    print(f"   Params: {params}")
    passed = bool(sql)
    print(f"   {'✓ PASS' if passed else '✗ FAIL'}")
    print()

    print("=" * 70)
    print("All cortical filter components validated!")
    print("=" * 70)

    # Explicit assertions so pytest can detect real failures
    regions = engine.detect_all_regions("auth migration decision")
    assert any(regions.values()), "At least one brain region should be detected"

    builder = HippocampalQueryBuilder()
    sql, params = builder.build_spatial_query(wing="person_David Dorta", room="admin", hall="hall_facts")
    assert sql and len(params) == 3, f"Expected valid SQL with 3 params, got {sql}, {params}"

    sql, params = thalamic_route("Deployment issue fixed by Nova")
    assert sql is not None, "Thalamic route should detect Nova/wing from this query"


if __name__ == "__main__":
    print("Running Cortical Pre-Filter Validation Tests...")
    print("=" * 70)

    # Run individual tests
    test_frontal_lobe_detection()
    print("✗ test_frontal_lobe_detection passed")

    test_temporal_region_detection()
    print("✗ test_temporal_region_detection passed")

    test_parietal_hall_detection()
    print("✗ test_parietal_hall_detection passed")

    test_all_regions_combined()
    print("✗ test_all_regions_combined passed")

    test_spatial_query_single_filter()
    print("✗ test_spatial_query_single_filter passed")

    test_spatial_query_multiple_filters()
    print("✗ test_spatial_query_multiple_filters passed")

    test_spatial_query_no_filters()
    print("✗ test_spatial_query_no_filters passed")

    test_full_select_query()
    print("✗ test_full_select_query passed")

    test_thalamic_route_with_filters()
    print("✗ test_thalamic_route_with_filters passed")

    test_thalamic_route_no_filters()
    print("✗ test_thalamic_route_no_filters passed")

    test_spatial_filtering()
    print("✗ test_spatial_filtering passed")

    test_cortical_retriever_integration()
    print("✗ test_cortical_retriever_integration passed")

    test_overall_cortical_filter_functionality()

    print("\n✅ All tests complete!")
