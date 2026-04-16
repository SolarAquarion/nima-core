#!/usr/bin/env python3
"""
Integration test for DreamConsolidator.consolidate(memories=[...]).

Validates:
  - consolidate() accepts a list of memory dicts directly
  - Returns non-zero patterns and insights on sufficient input
  - Result dict contains the 'dream_vector' key
  - Handles empty list gracefully
"""

import pytest


# ── Fixtures ──────────────────────────────────────────────────────────────────

SAMPLE_MEMORIES = [
    {
        "id": f"m{i}",
        "text": f"Memory {i}: worked on code architecture and system design for the project.",
        "summary": f"Technical memory {i}",
        "who": "user",
        "timestamp": "2024-01-01T10:00:00",
        "importance": 0.7,
        "dominant_emotion": "curious" if i % 2 == 0 else "focused",
        "embedding": None,
    }
    for i in range(6)
] + [
    {
        "id": f"p{i}",
        "text": f"Personal memory {i}: spent time with family and friends today.",
        "summary": f"Personal memory {i}",
        "who": "user",
        "timestamp": "2024-01-01T12:00:00",
        "importance": 0.6,
        "dominant_emotion": "calm",
        "embedding": None,
    }
    for i in range(3)
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_consolidator(tmp_path):
    """Create a dry-run DreamConsolidator backed by a temp directory."""
    from nima_core.dream.consolidator import DreamConsolidator
    return DreamConsolidator(
        db_path=tmp_path / "test.sqlite",
        bot_name="test_bot",
        dry_run=True,
        data_dir=tmp_path,
    )


# ── Tests ─────────────────────────────────────────────────────────────────────

def test_consolidate_returns_result_dict(tmp_path):
    """consolidate() must return a dict with expected top-level keys."""
    dc = _make_consolidator(tmp_path)
    result = dc.consolidate(SAMPLE_MEMORIES)

    assert isinstance(result, dict)
    assert "memories_in" in result
    assert "patterns" in result
    assert "insights" in result
    assert "summary" in result
    assert "dream_vector" in result


def test_consolidate_processes_all_memories(tmp_path):
    """memories_in must equal the length of the input list."""
    dc = _make_consolidator(tmp_path)
    result = dc.consolidate(SAMPLE_MEMORIES)
    assert result["memories_in"] == len(SAMPLE_MEMORIES)


def test_consolidate_detects_patterns(tmp_path):
    """Sufficient memories must produce at least one pattern."""
    dc = _make_consolidator(tmp_path)
    result = dc.consolidate(SAMPLE_MEMORIES)
    assert result["patterns"] >= 1, "Expected at least one pattern from 9 memories"


def test_consolidate_dream_vector_key_present(tmp_path):
    """dream_vector key must always be present (may be None without numpy)."""
    dc = _make_consolidator(tmp_path)
    result = dc.consolidate(SAMPLE_MEMORIES)
    assert "dream_vector" in result


def test_consolidate_empty_memories(tmp_path):
    """consolidate([]) must return a graceful empty result."""
    dc = _make_consolidator(tmp_path)
    result = dc.consolidate([])
    assert result["memories_in"] == 0
    assert result["patterns"] == 0
    assert result["insights"] == 0
    assert "dream_vector" in result


def test_consolidate_top_domains(tmp_path):
    """top_domains must be a list (possibly empty)."""
    dc = _make_consolidator(tmp_path)
    result = dc.consolidate(SAMPLE_MEMORIES)
    assert isinstance(result.get("top_domains", []), list)


def test_consolidate_insight_details_structure(tmp_path):
    """insight_details entries must have type and content keys."""
    dc = _make_consolidator(tmp_path)
    result = dc.consolidate(SAMPLE_MEMORIES)
    for detail in result.get("insight_details", []):
        assert "type" in detail
        assert "content" in detail
