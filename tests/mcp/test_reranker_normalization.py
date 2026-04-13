"""PR2b: reranker score normalization + confidence bucketing.

Pure unit tests — no DB, no ollama, no API. Verifies the
contract of `CrossEncoderReranker.normalize_scores` and
`confidence_bucket`, which the /retrieve handler uses to attach
`normalized_score` and `confidence` fields to every MemoryResult.
"""

from __future__ import annotations

import pytest

from nima_core.cognition.reranker import CrossEncoderReranker


# ─── normalize_scores ─────────────────────────────────────────────────────────


def test_normalize_empty_input() -> None:
    assert CrossEncoderReranker.normalize_scores([]) == []


def test_normalize_single_element_collapses_to_one() -> None:
    """A single result has no relative range — pin it at the top
    of the [0, 1] band so its confidence reads as 'high'."""
    result = CrossEncoderReranker.normalize_scores([(42, 7.5)])
    assert result == [(42, 1.0)]


def test_normalize_three_element_min_max() -> None:
    """Standard min-max scaling over a clear range."""
    result = CrossEncoderReranker.normalize_scores([
        (1, 10.0),
        (2, 5.0),
        (3, 0.0),
    ])
    assert result == [(1, 1.0), (2, 0.5), (3, 0.0)]


def test_normalize_preserves_order() -> None:
    """The order of the input list must be preserved — only the
    score values are rewritten. The /retrieve handler relies on
    this when zipping normalized scores with the post-rerank
    result list."""
    result = CrossEncoderReranker.normalize_scores([
        (10, 0.1),
        (20, 0.9),
        (30, 0.5),
    ])
    ids = [mid for mid, _ in result]
    assert ids == [10, 20, 30]


def test_normalize_all_equal_scores_collapse_to_zero() -> None:
    """When max == min, normalization is undefined; we collapse
    everything to 0.0 (= 'low' confidence) rather than divide
    by zero."""
    result = CrossEncoderReranker.normalize_scores([
        (1, 5.0),
        (2, 5.0),
        (3, 5.0),
    ])
    assert all(score == 0.0 for _, score in result)


def test_normalize_negative_scores() -> None:
    """BM25 returns negative scores; min-max still works."""
    result = CrossEncoderReranker.normalize_scores([
        (1, -1.0),
        (2, -5.0),
        (3, -10.0),
    ])
    # -1.0 is the highest (least negative), so it gets 1.0.
    # -5.0 sits 5/9 of the way from -10 (lo) to -1 (hi).
    assert result == [(1, 1.0), (2, 5.0 / 9.0), (3, 0.0)]


# ─── confidence_bucket ────────────────────────────────────────────────────────


def test_bucket_high_threshold() -> None:
    assert CrossEncoderReranker.confidence_bucket(1.0) == "high"
    assert CrossEncoderReranker.confidence_bucket(0.81) == "high"


def test_bucket_medium_threshold() -> None:
    assert CrossEncoderReranker.confidence_bucket(0.80) == "medium"
    assert CrossEncoderReranker.confidence_bucket(0.50) == "medium"
    assert CrossEncoderReranker.confidence_bucket(0.65) == "medium"


def test_bucket_low_threshold() -> None:
    assert CrossEncoderReranker.confidence_bucket(0.49) == "low"
    assert CrossEncoderReranker.confidence_bucket(0.0) == "low"
    assert CrossEncoderReranker.confidence_bucket(0.001) == "low"


def test_bucket_boundary_inclusivity() -> None:
    """The contract is: > 0.8 = high, 0.5–0.8 = medium, < 0.5 = low.
    Test the exact boundaries to pin the inclusivity."""
    assert CrossEncoderReranker.confidence_bucket(0.8) == "medium"  # not strictly > 0.8
    assert CrossEncoderReranker.confidence_bucket(0.5) == "medium"  # >= 0.5
    assert CrossEncoderReranker.confidence_bucket(0.4999) == "low"
