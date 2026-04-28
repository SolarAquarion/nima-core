"""Reranker integration tests.

Covers three layers:
  1. CrossEncoderReranker — availability detection, rerank() flow,
     cache hit/miss, score-zero fallback, batch exception fallback.
  2. _rerank_results() — server-side wrapper that maps result dicts
     through the reranker and rebuilds the ordered list.
  3. /retrieve API gate — skipRerank flag wiring and the 500ms
     elapsed-time guard that skips reranking on slow first-stage.

All tests are offline (no Ollama, no DeepInfra). Backends are mocked
at the method level so these tests pass in any environment.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from unittest.mock import MagicMock, patch

import pytest

from nima_core.cognition.reranker import CrossEncoderReranker


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _reset_availability_cache():
    """Clear the class-level Ollama availability cache between tests."""
    CrossEncoderReranker._availability_cache = None


def _make_reranker(tmp_path: Path, deepinfra_key: str = "") -> CrossEncoderReranker:
    cache_db = str(tmp_path / "reranker_cache.sqlite")
    r = CrossEncoderReranker(api_key=deepinfra_key or None, cache_db=cache_db)
    return r


# ---------------------------------------------------------------------------
# 1. is_available()
# ---------------------------------------------------------------------------

class TestIsAvailable:
    def setup_method(self):
        _reset_availability_cache()

    def test_false_when_ollama_down_and_no_key(self, tmp_path):
        r = _make_reranker(tmp_path)
        with patch.object(r, "_try_ollama", return_value=False):
            assert r.is_available() is False

    def test_true_with_deepinfra_key_only(self, tmp_path):
        r = _make_reranker(tmp_path, deepinfra_key="fake-key")
        with patch.object(r, "_try_ollama", return_value=False):
            assert r.is_available() is True

    def test_true_with_ollama_available(self, tmp_path):
        r = _make_reranker(tmp_path)
        with patch.object(r, "_try_ollama", return_value=True):
            assert r.is_available() is True

    def test_class_cache_prevents_re_probe(self, tmp_path):
        """Second call within TTL must not invoke _try_ollama again."""
        r = _make_reranker(tmp_path)
        call_count = 0

        def _counting_probe():
            nonlocal call_count
            call_count += 1
            return True

        with patch.object(r, "_try_ollama", side_effect=_counting_probe):
            r.is_available()
            r.is_available()

        assert call_count == 1, "Ollama probe called more than once within TTL"

    def test_class_cache_re_probes_after_ttl(self, tmp_path):
        """Once the cached entry is older than _AVAILABILITY_CACHE_TTL, probe again."""
        r = _make_reranker(tmp_path)
        # Inject a stale cache entry
        CrossEncoderReranker._availability_cache = (False, time.monotonic() - 9999)
        call_count = 0

        def _probe():
            nonlocal call_count
            call_count += 1
            return True

        with patch.object(r, "_try_ollama", side_effect=_probe):
            result = r.is_available()

        assert call_count == 1
        assert result is True


# ---------------------------------------------------------------------------
# 2. rerank()
# ---------------------------------------------------------------------------

class TestRerank:
    def setup_method(self):
        _reset_availability_cache()

    def test_empty_candidates_returns_empty(self, tmp_path):
        r = _make_reranker(tmp_path)
        assert r.rerank("query", [], {}) == []

    def test_passthrough_when_not_available(self, tmp_path):
        r = _make_reranker(tmp_path)
        candidates = [(1, 0.9), (2, 0.5), (3, 0.1)]
        with patch.object(r, "_try_ollama", return_value=False):
            result = r.rerank("query", candidates, {1: "a", 2: "b", 3: "c"}, top_k=3)
        assert result == candidates

    def test_top_k_respected(self, tmp_path):
        r = _make_reranker(tmp_path)
        candidates = [(1, 0.9), (2, 0.8), (3, 0.7), (4, 0.6), (5, 0.5)]
        texts = {i: f"text {i}" for i in range(1, 6)}

        def _fake_batch(query, pairs):
            # Return fixed scores for all
            return ({mem_id: 0.5 for mem_id, _ in pairs}, "deepinfra:fake")

        r._deepinfra_key = "fake"
        with patch.object(r, "_try_ollama", return_value=False), \
             patch.object(r, "_batch_score", side_effect=_fake_batch):
            result = r.rerank("query", candidates, texts, top_k=3)

        assert len(result) == 3

    def test_reranker_reorders_by_score(self, tmp_path):
        """Item ranked 3rd by RRF should win if reranker scores it highest."""
        r = _make_reranker(tmp_path)
        candidates = [(10, 0.9), (20, 0.5), (30, 0.1)]
        texts = {10: "irrelevant text", 20: "somewhat relevant", 30: "very relevant query match"}

        # Reranker gives id=30 the highest score
        def _fake_batch(query, pairs):
            scores = {mem_id: {10: 0.2, 20: 0.4, 30: 0.95}.get(mem_id, 0.1) for mem_id, _ in pairs}
            return (scores, "deepinfra:fake")

        r._deepinfra_key = "fake"
        with patch.object(r, "_try_ollama", return_value=False), \
             patch.object(r, "_batch_score", side_effect=_fake_batch):
            result = r.rerank("query", candidates, texts, top_k=3)

        ids = [mid for mid, _ in result]
        assert ids[0] == 30, f"Expected id=30 first after reranking, got {ids}"

    def test_score_zero_falls_back_to_rrf_score(self, tmp_path):
        """When the API returns 0.0, the original RRF score should be used."""
        r = _make_reranker(tmp_path)
        candidates = [(1, 0.77)]
        texts = {1: "some text"}

        def _fake_batch(query, pairs):
            return ({1: 0.0}, "deepinfra:fake")

        r._deepinfra_key = "fake"
        with patch.object(r, "_try_ollama", return_value=False), \
             patch.object(r, "_batch_score", side_effect=_fake_batch):
            result = r.rerank("query", candidates, texts, top_k=1)

        assert len(result) == 1
        assert result[0] == (1, pytest.approx(0.77))

    def test_batch_score_exception_falls_back_to_rrf(self, tmp_path):
        """If _batch_score raises, all items fall back to their RRF scores."""
        r = _make_reranker(tmp_path)
        candidates = [(1, 0.9), (2, 0.6)]
        texts = {1: "text one", 2: "text two"}

        r._deepinfra_key = "fake"
        with patch.object(r, "_try_ollama", return_value=False), \
             patch.object(r, "_batch_score", side_effect=RuntimeError("API down")):
            result = r.rerank("query", candidates, texts, top_k=2)

        ids = [mid for mid, _ in result]
        scores = [s for _, s in result]
        assert set(ids) == {1, 2}
        assert scores[0] >= scores[1]  # still sorted descending by RRF score

    def test_cache_hit_skips_api_call(self, tmp_path):
        """Pre-warming the cache must prevent any _batch_score call."""
        r = _make_reranker(tmp_path)
        r._deepinfra_key = "fake"

        # Prime the cache manually
        query = "cached query"
        query_hash = CrossEncoderReranker._hash_query(query)
        backend = "deepinfra:Qwen/Qwen3-Reranker-4B"
        cache_key = f"{query_hash}:{backend}:42"
        r._cache_score(cache_key, 0.88, backend="deepinfra")

        batch_called = []

        def _fake_batch(q, pairs):
            batch_called.append(pairs)
            return ({}, "deepinfra:fake")

        # Force availability cache to say: Ollama unavailable (DeepInfra active)
        CrossEncoderReranker._availability_cache = (False, time.monotonic())

        with patch.object(r, "_batch_score", side_effect=_fake_batch):
            result = r.rerank(query, [(42, 0.5)], {42: "some text"}, top_k=1)

        assert not batch_called, "_batch_score was called despite cache hit"
        assert len(result) == 1
        assert result[0][1] == pytest.approx(0.88)

    def test_no_text_for_candidate_uses_rrf_score(self, tmp_path):
        """A candidate with no text in memory_texts skips the API and keeps RRF."""
        r = _make_reranker(tmp_path)
        r._deepinfra_key = "fake"

        batch_called = []

        def _fake_batch(q, pairs):
            batch_called.append(pairs)
            return ({}, "deepinfra:fake")

        with patch.object(r, "_try_ollama", return_value=False), \
             patch.object(r, "_batch_score", side_effect=_fake_batch):
            result = r.rerank("query", [(99, 0.55)], {}, top_k=1)

        assert not batch_called
        assert result == [(99, pytest.approx(0.55))]


# ---------------------------------------------------------------------------
# 3. _parse_score
# ---------------------------------------------------------------------------

class TestParseScore:
    def test_plain_float(self):
        assert CrossEncoderReranker._parse_score("0.85") == pytest.approx(0.85)

    def test_leading_dot(self):
        assert CrossEncoderReranker._parse_score(".9") == pytest.approx(0.9)

    def test_integer_one(self):
        assert CrossEncoderReranker._parse_score("1") == pytest.approx(1.0)

    def test_score_with_trailing_explanation(self):
        assert CrossEncoderReranker._parse_score("0.72\nThis memory is relevant.") == pytest.approx(0.72)

    def test_score_clamped_above_one(self):
        assert CrossEncoderReranker._parse_score("1.5") == pytest.approx(1.0)

    def test_score_clamped_below_zero(self):
        assert CrossEncoderReranker._parse_score("-0.3") == pytest.approx(0.0)

    def test_gibberish_returns_zero(self):
        assert CrossEncoderReranker._parse_score("no score here") == pytest.approx(0.0)

    def test_empty_string_returns_zero(self):
        assert CrossEncoderReranker._parse_score("") == pytest.approx(0.0)

    def test_none_returns_zero(self):
        assert CrossEncoderReranker._parse_score(None) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 4. _rerank_results() server function
# ---------------------------------------------------------------------------

class TestRerankResultsServerFn:
    """Tests for the _rerank_results() wrapper in nima_core.api.server."""

    def setup_method(self):
        _reset_availability_cache()

    def _make_results(self, ids_scores: List[Tuple[int, float]]) -> List[Dict[str, Any]]:
        return [
            {"id": mid, "text": f"text for {mid}", "score": score}
            for mid, score in ids_scores
        ]

    def test_reorders_results_by_reranker_score(self, tmp_path, monkeypatch):
        from nima_core.api.server import _rerank_results
        from nima_core.cognition.reranker import CrossEncoderReranker

        results = self._make_results([(1, 0.9), (2, 0.5), (3, 0.1)])

        # Reranker promotes id=3 to top
        def _fake_rerank(self, query, candidates, memory_texts, top_k):
            return [(3, 0.99), (1, 0.6), (2, 0.2)]

        monkeypatch.setattr(CrossEncoderReranker, "rerank", _fake_rerank)
        monkeypatch.setattr(CrossEncoderReranker, "is_available", lambda self: True)

        out = _rerank_results("query", results, 3)
        assert [r["id"] for r in out] == [3, 1, 2]

    def test_score_replaced_with_reranker_score(self, tmp_path, monkeypatch):
        from nima_core.api.server import _rerank_results
        from nima_core.cognition.reranker import CrossEncoderReranker

        results = self._make_results([(10, 0.5)])

        def _fake_rerank(self, query, candidates, memory_texts, top_k):
            return [(10, 0.777)]

        monkeypatch.setattr(CrossEncoderReranker, "rerank", _fake_rerank)
        monkeypatch.setattr(CrossEncoderReranker, "is_available", lambda self: True)

        out = _rerank_results("q", results, 1)
        assert out[0]["score"] == pytest.approx(0.777)

    def test_fallback_when_not_available(self, monkeypatch):
        from nima_core.api.server import _rerank_results
        from nima_core.cognition.reranker import CrossEncoderReranker

        results = self._make_results([(1, 0.9), (2, 0.5)])
        monkeypatch.setattr(CrossEncoderReranker, "is_available", lambda self: False)

        out = _rerank_results("q", results, 2)
        assert [r["id"] for r in out] == [1, 2]

    def test_fallback_on_exception(self, monkeypatch):
        from nima_core.api.server import _rerank_results
        from nima_core.cognition.reranker import CrossEncoderReranker

        results = self._make_results([(1, 0.9), (2, 0.5)])

        def _boom(self, *a, **kw):
            raise RuntimeError("backend exploded")

        monkeypatch.setattr(CrossEncoderReranker, "is_available", lambda self: True)
        monkeypatch.setattr(CrossEncoderReranker, "rerank", _boom)

        out = _rerank_results("q", results, 2)
        assert [r["id"] for r in out] == [1, 2]

    def test_uses_index_as_id_when_no_id_field(self, monkeypatch):
        """Results without 'id' or 'memory_id' should use list index as pseudo-ID."""
        from nima_core.api.server import _rerank_results
        from nima_core.cognition.reranker import CrossEncoderReranker

        results = [
            {"text": "first", "score": 0.9},
            {"text": "second", "score": 0.5},
        ]

        # Reranker promotes index=1 (second item) to top
        def _fake_rerank(self, query, candidates, memory_texts, top_k):
            ids = [mid for mid, _ in candidates]
            return [(ids[1], 0.99), (ids[0], 0.1)]

        monkeypatch.setattr(CrossEncoderReranker, "is_available", lambda self: True)
        monkeypatch.setattr(CrossEncoderReranker, "rerank", _fake_rerank)

        out = _rerank_results("q", results, 2)
        assert out[0]["text"] == "second"

    def test_only_pools_top_20_candidates(self, monkeypatch):
        """_rerank_results must only pass the first 20 items to the reranker."""
        from nima_core.api.server import _rerank_results
        from nima_core.cognition.reranker import CrossEncoderReranker

        results = self._make_results([(i, float(25 - i) / 25) for i in range(25)])
        seen_candidate_count = []

        def _fake_rerank(self, query, candidates, memory_texts, top_k):
            seen_candidate_count.append(len(candidates))
            return candidates[:top_k]

        monkeypatch.setattr(CrossEncoderReranker, "is_available", lambda self: True)
        monkeypatch.setattr(CrossEncoderReranker, "rerank", _fake_rerank)

        _rerank_results("q", results, 5)
        assert seen_candidate_count[0] == 20, (
            f"Expected 20 candidates passed to reranker, got {seen_candidate_count[0]}"
        )


# ---------------------------------------------------------------------------
# 5. /retrieve API — skipRerank gate
# ---------------------------------------------------------------------------

class TestSkipRerankApiGate:
    """Verify the skipRerank flag and the 500ms elapsed guard via the /retrieve API."""

    def setup_method(self):
        _reset_availability_cache()

    def _fake_retrieve_fn(self):
        def _fake(self, query, namespaces=None, top_k=7, methods=None,
                  spatial_ids=None, use_cortical_filter=True,
                  strict_spatial=None, signal_counts=None,
                  current_affect=None):
            return [(1, 0.9), (2, 0.5)]
        return _fake

    def _fake_resolve_fn(self):
        def _fake(raw_tuples, top_k=20):
            return [
                {"id": 1, "memory_id": 1, "turn_id": "t1", "timestamp": 1,
                 "who": "u", "layer": "episodic", "text": "first", "summary": "f",
                 "is_ghost": False, "strength": 1.0, "namespace": "ns", "score": 0.9},
                {"id": 2, "memory_id": 2, "turn_id": "t2", "timestamp": 2,
                 "who": "u", "layer": "episodic", "text": "second", "summary": "s",
                 "is_ghost": False, "strength": 1.0, "namespace": "ns", "score": 0.5},
            ][:top_k]
        return _fake

    def test_skip_rerank_true_never_calls_reranker(self, monkeypatch):
        from nima_core.cognition.rrf_retriever import RRFRetriever
        import nima_core.api.server as api_server
        from fastapi.testclient import TestClient
        from nima_core.api.server import app

        monkeypatch.setattr(RRFRetriever, "retrieve", self._fake_retrieve_fn())
        monkeypatch.setattr(api_server, "_resolve_memory_dicts", self._fake_resolve_fn())

        rerank_called = []
        monkeypatch.setattr(
            api_server, "_rerank_results",
            lambda q, r, k: rerank_called.append(True) or r[:k],
        )

        with TestClient(app) as client:
            resp = client.post("/retrieve", json={
                "query": "test", "topK": 2, "userId": "u", "skipRerank": True,
            })

        assert resp.status_code == 200
        assert not rerank_called, "_rerank_results was called despite skipRerank=True"

    def test_skip_rerank_false_calls_reranker(self, monkeypatch):
        import nima_core.config as _cfg
        from nima_core.cognition.rrf_retriever import RRFRetriever
        import nima_core.api.server as api_server
        from fastapi.testclient import TestClient
        from nima_core.api.server import app

        monkeypatch.setattr(_cfg, "NIMA_RERANK", True)  # pin — don't inherit env
        monkeypatch.setattr(RRFRetriever, "retrieve", self._fake_retrieve_fn())
        monkeypatch.setattr(api_server, "_resolve_memory_dicts", self._fake_resolve_fn())

        rerank_called = []

        def _fake_rerank(query, results, top_k):
            rerank_called.append(True)
            return results[:top_k]

        monkeypatch.setattr(api_server, "_rerank_results", _fake_rerank)

        with TestClient(app) as client:
            resp = client.post("/retrieve", json={
                "query": "test", "topK": 2, "userId": "u", "skipRerank": False,
            })

        assert resp.status_code == 200
        assert rerank_called, "_rerank_results was NOT called with skipRerank=False"

    def test_reranker_skipped_when_first_stage_too_slow(self, monkeypatch):
        """If first-stage retrieval takes >= 500ms, reranking is skipped even with
        skipRerank=False — to preserve end-to-end latency budgets."""
        import nima_core.config as _cfg
        from nima_core.cognition.rrf_retriever import RRFRetriever
        import nima_core.api.server as api_server
        from fastapi.testclient import TestClient
        from nima_core.api.server import app

        monkeypatch.setattr(_cfg, "NIMA_RERANK", True)  # pin — don't inherit env

        # Slow retriever — sleeps 600ms to exceed the 500ms gate.
        # Returns 2 results so the len(raw_results) > 1 guard doesn't mask
        # the 500ms elapsed gate we're actually testing here.
        def _slow_retrieve(self, query, namespaces=None, top_k=7, methods=None,
                           spatial_ids=None, use_cortical_filter=True,
                           strict_spatial=None, signal_counts=None,
                           current_affect=None):
            time.sleep(0.6)
            return [(1, 0.9), (2, 0.5)]

        monkeypatch.setattr(RRFRetriever, "retrieve", _slow_retrieve)
        monkeypatch.setattr(api_server, "_resolve_memory_dicts", self._fake_resolve_fn())

        rerank_called = []

        def _fake_rerank(query, results, top_k):
            rerank_called.append(True)
            return results[:top_k]

        monkeypatch.setattr(api_server, "_rerank_results", _fake_rerank)

        with TestClient(app) as client:
            resp = client.post("/retrieve", json={
                "query": "test", "topK": 2, "userId": "u", "skipRerank": False,
            })

        assert resp.status_code == 200
        assert not rerank_called, (
            "_rerank_results was called despite first-stage elapsed >= 500ms"
        )
