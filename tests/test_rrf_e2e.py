"""AC-6: RRF retrieval returns results with multiple signals."""

from __future__ import annotations

import pytest

from nima_core.cognition.rrf_retriever import reciprocal_rank_fusion


def test_rrf_fusion_basic():
    """reciprocal_rank_fusion should merge multiple ranked lists correctly."""
    # Two retrieval signals returning overlapping memory IDs
    keyword_results = [10, 20, 30, 40]
    graph_results = [20, 50, 10, 60]

    fused = reciprocal_rank_fusion([keyword_results, graph_results])

    assert len(fused) > 0, "RRF returned empty results"

    # Each entry is (memory_id, score)
    ids = [mid for mid, _ in fused]

    # memory_id 20 and 10 appear in both lists, should rank higher
    assert 20 in ids, "memory_id 20 (in both lists) missing from fused results"
    assert 10 in ids, "memory_id 10 (in both lists) missing from fused results"

    # Items appearing in both lists should have higher scores
    scores = {mid: score for mid, score in fused}
    # 20 is rank 0 in keyword and rank 0 in graph => highest combined score
    # 40 is rank 3 in keyword only => lower score
    assert scores[20] > scores[40], "Overlapping item should score higher than single-source item"


def test_rrf_fusion_single_list():
    """RRF with a single list should preserve ordering."""
    single = [100, 200, 300]
    fused = reciprocal_rank_fusion([single])

    ids = [mid for mid, _ in fused]
    assert ids == [100, 200, 300], f"Single-list ordering not preserved: {ids}"


def test_rrf_fusion_empty():
    """RRF with empty lists should return empty."""
    fused = reciprocal_rank_fusion([[], []])
    assert fused == [], "Empty lists should produce empty fusion"
