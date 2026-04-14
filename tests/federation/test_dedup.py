"""Unit tests for nima_core.federation.dedup.collapse_near_duplicates.

Pure-function tests — no DB, no fixtures. Embeddings are tiny 4-dim
float32 blobs built inline so the cosine values are trivial to reason
about.
"""
from __future__ import annotations

import numpy as np
import pytest

from nima_core.federation.dedup import collapse_near_duplicates
from nima_core.federation.hub_endpoints import RetrieveResult


def _emb(*values: float) -> bytes:
    """Build a float32 embedding blob from literal values."""
    return np.asarray(values, dtype=np.float32).tobytes()


def _result(rid: int, score: float, origin: str) -> RetrieveResult:
    return RetrieveResult(
        id=rid, text=f"row {rid}", score=score, origin_node=origin
    )


def test_empty_input_returns_empty():
    out = collapse_near_duplicates([], {}, threshold=0.92)
    assert out == []


def test_single_result_unchanged():
    r = _result(1, 1.0, "leaf-a")
    out = collapse_near_duplicates([r], {1: _emb(1, 0, 0, 0)}, threshold=0.92)
    assert len(out) == 1
    assert out[0].id == 1
    assert out[0].duplicate_count == 1
    assert out[0].duplicate_origins == []


def test_identical_embeddings_collapse():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    e = _emb(1, 0, 0, 0)
    out = collapse_near_duplicates([r1, r2], {1: e, 2: e}, threshold=0.92)
    assert len(out) == 1
    assert out[0].id == 1
    assert out[0].duplicate_count == 2
    assert out[0].duplicate_origins == ["leaf-b"]


def test_dissimilar_embeddings_both_kept():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1, 0, 0, 0), 2: _emb(0, 1, 0, 0)},
        threshold=0.92,
    )
    assert len(out) == 2
    assert [r.id for r in out] == [1, 2]
    assert all(r.duplicate_count == 1 for r in out)


def test_threshold_boundary_collapses_above():
    # cosine = 5 / (1 * sqrt(26)) ~= 0.9806 — above 0.92 threshold
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1.0, 0.0, 0.0, 0.0), 2: _emb(5.0, 1.0, 0.0, 0.0)},
        threshold=0.92,
    )
    assert len(out) == 1
    assert out[0].duplicate_count == 2


def test_threshold_boundary_keeps_below():
    # cosine = 2 / sqrt(5) ~= 0.8944 — below 0.92 threshold
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1.0, 0.0, 0.0, 0.0), 2: _emb(2.0, 1.0, 0.0, 0.0)},
        threshold=0.92,
    )
    assert len(out) == 2


def test_missing_embedding_fails_open():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2], {1: _emb(1, 0, 0, 0), 2: None}, threshold=0.92
    )
    assert len(out) == 2
    assert out[1].id == 2
    assert out[1].duplicate_count == 1


def test_malformed_embedding_treated_as_missing():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1, 0, 0, 0), 2: b"\x00\x01\x02"},  # wrong length
        threshold=0.92,
    )
    assert len(out) == 2


def test_three_way_cluster():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    r3 = _result(3, 0.8, "leaf-c")
    e = _emb(1, 0, 0, 0)
    out = collapse_near_duplicates(
        [r1, r2, r3], {1: e, 2: e, 3: e}, threshold=0.92
    )
    assert len(out) == 1
    assert out[0].id == 1
    assert out[0].duplicate_count == 3
    assert sorted(out[0].duplicate_origins) == ["leaf-b", "leaf-c"]


def test_rank_preservation():
    r1 = _result(1, 1.0, "leaf-a")  # winner 1
    r2 = _result(2, 0.9, "leaf-b")  # winner 2 (different embedding)
    r3 = _result(3, 0.8, "leaf-c")  # merges into r1
    out = collapse_near_duplicates(
        [r1, r2, r3],
        {
            1: _emb(1, 0, 0, 0),
            2: _emb(0, 1, 0, 0),
            3: _emb(1, 0, 0, 0),
        },
        threshold=0.92,
    )
    assert [r.id for r in out] == [1, 2]
    assert out[0].duplicate_count == 2
    assert out[0].duplicate_origins == ["leaf-c"]
    assert out[1].duplicate_count == 1


def test_merged_row_with_none_origin():
    """A merged row whose origin_node is None contributes to
    duplicate_count but must NOT inject None into duplicate_origins."""
    r1 = _result(1, 1.0, "leaf-a")
    r2 = RetrieveResult(id=2, text="row 2", score=0.9, origin_node=None)
    e = _emb(1, 0, 0, 0)
    out = collapse_near_duplicates([r1, r2], {1: e, 2: e}, threshold=0.92)
    assert len(out) == 1
    assert out[0].id == 1
    assert out[0].duplicate_count == 2
    assert out[0].duplicate_origins == []
    assert all(isinstance(o, str) for o in out[0].duplicate_origins)
