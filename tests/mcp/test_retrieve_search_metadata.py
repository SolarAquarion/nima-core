"""PR2b integration: /retrieve surfaces normalized_score, confidence,
and search_metadata correctly.

The unit tests in `test_reranker_normalization.py` verify the
normalization + bucketing helpers in isolation. This file verifies
the WIRING — that the `/retrieve` handler actually calls the
helpers, attaches their output to every MemoryResult, and returns
populated SearchMetadata with signal_counts from the retriever.

Per PR #259 review (sourcery): the reranker helpers are well
unit-tested but the API-level behavior that uses them wasn't,
so a regression that stopped calling `normalize_scores` or
dropped the `signal_counts` plumbing would have gone unnoticed.

These tests use monkeypatching to feed the retriever a deterministic
fixed result set so they don't depend on actual retrieval quality,
ollama availability, or the state of the temp SQLite DB.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest
from fastapi.testclient import TestClient

# tests/mcp/conftest.py sets NIMA_DB_PATH to a temp path before
# any nima_core imports happen — read it back from env.
_TEST_DB_PATH = Path(os.environ["NIMA_DB_PATH"])

from nima_core.api.server import app  # noqa: E402


def _fake_retrieve_factory(
    fake_tuples: List[Tuple[int, float]],
    signal_counts_value: Dict[str, int],
):
    """Build a `RRFRetriever.retrieve` replacement that ignores the
    query, populates signal_counts from a fixture, and returns the
    canned list of (id, score) tuples."""
    def _fake_retrieve(
        self,
        query: str,
        namespaces: Optional[Set[str]] = None,
        top_k: int = 7,
        methods: Optional[List[str]] = None,
        spatial_ids: Optional[set] = None,
        use_cortical_filter: bool = True,
        strict_spatial: Optional[bool] = None,
        signal_counts: Optional[Dict[str, int]] = None,
        current_affect: Optional[List[float]] = None,
    ) -> List[Tuple[int, float]]:
        if signal_counts is not None:
            signal_counts.update(signal_counts_value)
        return list(fake_tuples[:top_k])
    return _fake_retrieve


def _fake_resolve_memory_dicts_factory(fake_rows: List[Dict[str, Any]]):
    """Replacement for `_resolve_memory_dicts` that ignores its
    input tuples and returns a canned list of full memory dicts.
    Guarantees the test doesn't touch SQLite."""
    def _fake(raw_tuples, top_k: int = 20):
        return fake_rows[:top_k]
    return _fake


def test_retrieve_response_includes_populated_search_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SearchMetadata must come back with all fields populated
    from real signal_counts the retriever wrote, not hardcoded."""
    from nima_core.cognition.rrf_retriever import RRFRetriever
    import nima_core.api.server as api_server

    fake_tuples = [(1001, 0.9), (1002, 0.6), (1003, 0.3)]
    fake_signal_counts = {
        "semantic_candidates": 42,
        "symbolic_candidates": 78,
        "intersection_size": 17,
    }
    fake_rows = [
        {
            "id": 1001, "memory_id": 1001, "turn_id": "t1",
            "timestamp": 1, "who": "test", "layer": "episodic",
            "text": "first fake memory",
            "summary": "first fake",
            "is_ghost": False, "strength": 1.0,
            "namespace": "pr2b-meta-test", "score": 0.9,
        },
        {
            "id": 1002, "memory_id": 1002, "turn_id": "t2",
            "timestamp": 2, "who": "test", "layer": "episodic",
            "text": "second fake memory",
            "summary": "second fake",
            "is_ghost": False, "strength": 1.0,
            "namespace": "pr2b-meta-test", "score": 0.6,
        },
        {
            "id": 1003, "memory_id": 1003, "turn_id": "t3",
            "timestamp": 3, "who": "test", "layer": "episodic",
            "text": "third fake memory",
            "summary": "third fake",
            "is_ghost": False, "strength": 1.0,
            "namespace": "pr2b-meta-test", "score": 0.3,
        },
    ]

    monkeypatch.setattr(
        RRFRetriever, "retrieve",
        _fake_retrieve_factory(fake_tuples, fake_signal_counts),
    )
    monkeypatch.setattr(
        api_server, "_resolve_memory_dicts",
        _fake_resolve_memory_dicts_factory(fake_rows),
    )
    # Skip the reranker so raw scores flow through deterministically
    monkeypatch.setattr(
        api_server, "_rerank_results",
        lambda query, results, top_k: results[:top_k],
    )

    with TestClient(app) as client:
        r = client.post(
            "/retrieve",
            json={
                "query": "any query",
                "topK": 5,
                "userId": "pr2b-meta-test",
                "skipRerank": True,
            },
        )

    assert r.status_code == 200
    body = r.json()

    # SearchMetadata present with real counts from the retriever
    meta = body.get("search_metadata")
    assert meta is not None, "search_metadata missing from response"
    assert meta["semantic_candidates"] == 42
    assert meta["symbolic_candidates"] == 78
    assert meta["intersection_size"] == 17
    assert meta["search_time_ms"] > 0
    assert meta["federation_status"] == "local-only"


def test_retrieve_response_attaches_normalized_score_and_confidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every returned MemoryResult must carry `normalized_score`
    (in [0, 1]) and `confidence` (high/medium/low) derived from
    min-max scaling the raw scores in the top_k slice."""
    from nima_core.cognition.rrf_retriever import RRFRetriever
    import nima_core.api.server as api_server

    # Three rows with raw scores 10.0 / 5.0 / 0.0 → normalized
    # [1.0, 0.5, 0.0] → confidence [high, medium, low]
    fake_tuples = [(2001, 10.0), (2002, 5.0), (2003, 0.0)]
    fake_rows = [
        {
            "id": 2001, "memory_id": 2001, "turn_id": "ta",
            "timestamp": 100, "who": "test", "layer": "episodic",
            "text": "top hit", "summary": "top",
            "is_ghost": False, "strength": 1.0,
            "namespace": "pr2b-meta-test2", "score": 10.0,
        },
        {
            "id": 2002, "memory_id": 2002, "turn_id": "tb",
            "timestamp": 101, "who": "test", "layer": "episodic",
            "text": "mid hit", "summary": "mid",
            "is_ghost": False, "strength": 1.0,
            "namespace": "pr2b-meta-test2", "score": 5.0,
        },
        {
            "id": 2003, "memory_id": 2003, "turn_id": "tc",
            "timestamp": 102, "who": "test", "layer": "episodic",
            "text": "low hit", "summary": "low",
            "is_ghost": False, "strength": 1.0,
            "namespace": "pr2b-meta-test2", "score": 0.0,
        },
    ]

    monkeypatch.setattr(
        RRFRetriever, "retrieve",
        _fake_retrieve_factory(fake_tuples, {}),
    )
    monkeypatch.setattr(
        api_server, "_resolve_memory_dicts",
        _fake_resolve_memory_dicts_factory(fake_rows),
    )
    monkeypatch.setattr(
        api_server, "_rerank_results",
        lambda query, results, top_k: results[:top_k],
    )

    with TestClient(app) as client:
        r = client.post(
            "/retrieve",
            json={
                "query": "any query",
                "topK": 3,
                "userId": "pr2b-meta-test2",
                "skipRerank": True,
            },
        )

    assert r.status_code == 200
    memories = r.json().get("memories", [])
    assert len(memories) == 3, f"expected 3 memories, got {memories}"

    # Normalized scores should be [1.0, 0.5, 0.0] in order
    norms = [m.get("normalized_score") for m in memories]
    assert norms == pytest.approx([1.0, 0.5, 0.0]), (
        f"unexpected normalized_scores: {norms}"
    )

    # Confidence bucketing: > 0.8 = high, 0.5-0.8 = medium, < 0.5 = low
    buckets = [m.get("confidence") for m in memories]
    assert buckets == ["high", "medium", "low"], (
        f"unexpected confidence buckets: {buckets}"
    )


def test_retrieve_empty_result_still_returns_search_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even when no memories match, the response must include a
    SearchMetadata block with zeroed counts and a positive
    elapsed_ms — so downstream consumers can distinguish
    "retriever ran and found nothing" from "retriever failed"."""
    from nima_core.cognition.rrf_retriever import RRFRetriever
    import nima_core.api.server as api_server

    monkeypatch.setattr(
        RRFRetriever, "retrieve",
        _fake_retrieve_factory([], {
            "semantic_candidates": 0,
            "symbolic_candidates": 0,
            "intersection_size": 0,
        }),
    )
    monkeypatch.setattr(
        api_server, "_resolve_memory_dicts",
        _fake_resolve_memory_dicts_factory([]),
    )

    with TestClient(app) as client:
        r = client.post(
            "/retrieve",
            json={
                "query": "no-match query",
                "topK": 5,
                "userId": "pr2b-empty-test",
            },
        )

    assert r.status_code == 200
    body = r.json()
    assert body["memories"] == []
    assert body["count"] == 0
    meta = body["search_metadata"]
    assert meta is not None
    assert meta["semantic_candidates"] == 0
    assert meta["symbolic_candidates"] == 0
    assert meta["intersection_size"] == 0
    assert meta["search_time_ms"] > 0
    assert meta["federation_status"] == "local-only"
