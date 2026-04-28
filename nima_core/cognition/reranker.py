#!/usr/bin/env python3
"""
NIMA 2.0 Phase 7 — Cross-Encoder Reranker
===========================================
Two-stage retrieval: fast RRF → cross-encoder → final ranking.

Stage 1: hebbian_rrf retrieves top-20 candidates (fast, no content reading)
Stage 2: cross-encoder reads (query + memory) jointly and scores true relevance

Supports two backends (tried in order):
  1. Ollama  — NIMA_LLM_MODEL via localhost:11434/v1 (no API key needed)
  2. DeepInfra — Qwen/Qwen3-Reranker-4B (API key via env/Doppler)

Falls back to RRF result if no backend is available.

Results are cached by (query_hash, memory_id) in SQLite to avoid redundant API calls.

Pipeline:
    query → RRFRetriever (top-20 candidates)
          → CrossEncoderReranker (scores query+memory pairs)
          → top-7 returned

Usage:
    reranker = CrossEncoderReranker()
    results = reranker.rerank(
        query="What did I do last time AtlasDB crashed?",
        candidates=[(memory_id, rrf_score), ...],
        memory_texts={memory_id: "text..."},
        top_k=7,
    )

Author: NIMA 2.0 Phase 7
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Cache schema
# ---------------------------------------------------------------------------

_RERANKER_CACHE_DDL = """
CREATE TABLE IF NOT EXISTS reranker_cache (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key   TEXT NOT NULL UNIQUE,
    score       REAL NOT NULL,
    model       TEXT NOT NULL,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rc_cache_key ON reranker_cache(cache_key);
CREATE INDEX IF NOT EXISTS idx_rc_created_at ON reranker_cache(created_at);
"""

_CACHE_TTL_SECS = 3600 * 24  # 24 hours

# ---------------------------------------------------------------------------
# Scoring prompt
# ---------------------------------------------------------------------------

_RERANK_PROMPT_TEMPLATE = """You are a relevance scorer. Rate how relevant a memory is to a query.

Query: {query}
Memory: {memory_text}

Respond with ONLY a single float between 0.0 and 1.0 (0=irrelevant, 1=perfectly relevant). No explanation.
""".strip()

# ---------------------------------------------------------------------------
# CrossEncoderReranker
# ---------------------------------------------------------------------------

class CrossEncoderReranker:
    """
    Cross-encoder reranker using Ollama or DeepInfra.

    Ollama is tried first (uses existing NIMA_LLM_MODEL from ~/.nima/.env).
    DeepInfra Qwen3-Reranker-4B is the fallback.

    Cross-encoders read (query, memory_text) pairs jointly — fundamentally
    different from RRF which only looks at rank positions. The cross-encoder
    understands *why* a memory is relevant to the query.

    Fallback: if no backend is available, returns RRF candidates unchanged.
    Cache: (query_hash, memory_id) → score in SQLite, TTL 24h.
    """

    DEEPINFRA_ENDPOINT = "https://api.deepinfra.com/v1/inference/Qwen/Qwen3-Reranker-4B"
    DEEPINFRA_MODEL = "Qwen/Qwen3-Reranker-4B"
    DEEPINFRA_TIMEOUT_SECS = 3
    MAX_TEXT_LENGTH = 2000  # Characters per memory text sent to reranker
    BATCH_SIZE = 10         # Ollama batch size (rate-limit friendly)

    # Class-level availability cache: caches is_available() result
    # across all instances for a short window so we don't probe Ollama
    # on every single /retrieve call.
    # NOTE: two CrossEncoderReranker instances in the same process share this
    # class-level Ollama-availability cache. Score caches are stored in the
    # SQLite `reranker_cache` table and are therefore shared across all instances
    # that point to the same cache DB path — they are NOT per-instance. This is
    # intentional — Ollama availability is process-global; score caches are
    # shared on-disk across instances via the same SQLite DB.
    _availability_cache: Optional[Tuple[bool, float]] = None  # (result, timestamp)
    _AVAILABILITY_CACHE_TTL = 10.0  # seconds

    def __init__(
        self,
        api_key: Optional[str] = None,
        cache_db: Optional[str] = None,
    ) -> None:
        """
        Args:
            api_key:  DeepInfra API key (optional — only needed if Ollama is unavailable).
            cache_db: Path to SQLite cache DB (default: ~/.nima/memory/reranker_cache.sqlite).
        """
        self._deepinfra_key = api_key or self._resolve_deepinfra_key()
        self._available = None  # per-instance, set by is_available()
        self._cache_db = cache_db or str(
            Path.home() / ".nima" / "memory" / "reranker_cache.sqlite"
        )
        self._ensure_cache_db()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @staticmethod
    def normalize_scores(
        scored: List[Tuple[int, float]],
    ) -> List[Tuple[int, float]]:
        """PR2b: min-max normalize raw reranker scores to [0, 1].

        Raw cross-encoder scores live in different ranges depending
        on the backend (ollama vs DeepInfra) and the query, so a
        bare score has no meaning to the model. Normalizing lets
        the API layer bucket scores into high/medium/low confidence
        consistently across backends.

        - Single-element lists collapse to score=1.0
        - Constant-score lists (max == min, which includes but is
          not limited to all-zero input) collapse to score=0.0 —
          no relative quality signal is available, so everything is
          rendered as "low" confidence downstream.
        - Otherwise: score' = (score - min) / (max - min)

        The order of the input is preserved; only the score values
        are rewritten.
        """
        if not scored:
            return []
        if len(scored) == 1:
            return [(scored[0][0], 1.0)]
        scores_only = [s for _, s in scored]
        lo = min(scores_only)
        hi = max(scores_only)
        if hi <= lo:
            return [(mid, 0.0) for mid, _ in scored]
        denom = hi - lo
        return [(mid, (s - lo) / denom) for mid, s in scored]

    @staticmethod
    def confidence_bucket(normalized_score: float) -> str:
        """Map a normalized [0, 1] score to a coarse confidence label.

        > 0.8  → "high"
        0.5–0.8 → "medium"
        < 0.5  → "low"

        These thresholds are pinned in the PR2b ralplan AC16 — they
        are the contract the MCP client renders to the model so it
        can decide how much to trust each recall result.
        """
        if normalized_score > 0.8:
            return "high"
        if normalized_score >= 0.5:
            return "medium"
        return "low"

    def rerank(
        self,
        query: str,
        candidates: List[Tuple[int, float]],
        memory_texts: Dict[int, str],
        top_k: int = 7,
    ) -> List[Tuple[int, float]]:
        """
        Rerank candidate memories using cross-encoder scoring.

        Args:
            query:         The search query.
            candidates:    List of (memory_id, rrf_score) tuples from first-stage retrieval.
            memory_texts:  Dict mapping memory_id → text content.
            top_k:         Final number of results to return.

        Returns:
            List of (memory_id, reranker_score) tuples sorted descending.
            Falls back to input candidates if no backend is available.
        """
        if not candidates:
            return []

        if not self.is_available():
            return candidates[:top_k]

        # Check cache first
        query_hash = self._hash_query(query)
        scored: List[Tuple[int, float]] = []
        needs_api: List[Tuple[int, str]] = []

        # Use the cached availability result from is_available() above.
        # self._available is True/False after the is_available() call — no extra probe needed.
        # Also read the class-level cache to determine the backend without re-probing.
        ollama_available = False
        if CrossEncoderReranker._availability_cache is not None:
            cached_ollama, _ = CrossEncoderReranker._availability_cache
            ollama_available = cached_ollama
        current_backend = (
            f"ollama:{self._detect_model()}" if ollama_available
            else f"deepinfra:{self.DEEPINFRA_MODEL}"
        )

        for mem_id, _ in candidates:
            cache_key = f"{query_hash}:{current_backend}:{mem_id}"
            cached_score = self._get_cached_score(cache_key)
            if cached_score is not None:
                scored.append((mem_id, cached_score))
            else:
                text = memory_texts.get(mem_id, "")
                if text:
                    needs_api.append((mem_id, text[:self.MAX_TEXT_LENGTH]))
                else:
                    rrf_score = next((s for mid, s in candidates if mid == mem_id), 0.0)
                    scored.append((mem_id, rrf_score))

        # Batch API call for uncached items
        if needs_api and self.is_available():
            try:
                api_scores, backend = self._batch_score(query, needs_api)
                for mem_id, score in api_scores.items():
                    # Skip transport/parse failures (score stays None internally as 0.0
                    # but we don't cache/use it — fall back to RRF score instead)
                    if score == 0.0:
                        rrf_score = next((s for mid, s in candidates if mid == mem_id), 0.0)
                        scored.append((mem_id, rrf_score))
                        continue
                    cache_key = f"{query_hash}:{backend}:{mem_id}"
                    self._cache_score(cache_key, score, backend=backend)
                    scored.append((mem_id, score))
            except Exception as exc:
                logger.warning("[reranker] batch scoring failed, using RRF fallback: %s", exc)
                for mem_id, _ in needs_api:
                    rrf_score = next((s for mid, s in candidates if mid == mem_id), 0.0)
                    scored.append((mem_id, rrf_score))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]

    def is_available(self) -> bool:
        """Lazy detection: Ollama first, then DeepInfra. Cached for _AVAILABILITY_CACHE_TTL seconds."""
        now = time.monotonic()
        # Cache only the Ollama probe result — _deepinfra_key is per-instance
        # and must not leak into the shared cache.
        if CrossEncoderReranker._availability_cache is not None:
            cached_ollama, cached_at = CrossEncoderReranker._availability_cache
            if now - cached_at < CrossEncoderReranker._AVAILABILITY_CACHE_TTL:
                available = cached_ollama or bool(self._deepinfra_key)
                self._available = available
                return available
        # Not cached — run the Ollama probe (combine with _deepinfra_key per instance below)
        ollama_available = self._try_ollama()
        CrossEncoderReranker._availability_cache = (ollama_available, now)
        available = ollama_available or bool(self._deepinfra_key)
        self._available = available
        return available

    def purge_old_cache(self, max_age_secs: int = _CACHE_TTL_SECS) -> int:
        """Remove cache entries older than max_age_secs. Returns number of rows deleted."""
        cutoff = int(time.time()) - max_age_secs
        try:
            conn = sqlite3.connect(self._cache_db, timeout=3.0)
            cur = conn.execute("DELETE FROM reranker_cache WHERE created_at < ?", (cutoff,))
            deleted = cur.rowcount
            conn.commit()
            conn.close()
            return deleted
        except Exception as exc:
            logger.debug("[reranker] purge_old_cache: %s", exc)
            return 0

    # ------------------------------------------------------------------
    # Internal: backend detection
    # ------------------------------------------------------------------

    def _try_ollama(self) -> bool:
        """Check if Ollama is reachable with a live model."""
        try:
            from nima_core.config import NIMA_LLM_MODEL, NIMA_LLM_BASE_URL
            base = (NIMA_LLM_BASE_URL or "http://localhost:11434").rstrip("/")
            if base.endswith("/v1"):
                base = base[:-3]  # strip trailing /v1 to avoid //api/chat duplication
            endpoint = f"{base}/api/chat"
            import urllib.request
            payload = json.dumps({
                "model": NIMA_LLM_MODEL,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 8,
                "stream": False,
            }).encode()
            req = urllib.request.Request(
                endpoint, data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            # Use max_tokens=8 + stream=False: min 1 token is enough for the probe,
            # but max_tokens=1 with streaming Ollama fragments the response into
            # multiple SSE-like JSON lines that json.loads() cannot parse on a single
            # read. stream=False (with any max_tokens >= 2) returns one complete
            # JSON object in a single read — fast and parseable.
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                _ = json.loads(resp.read().decode())
            return True
        except Exception as exc:
            logger.debug("[reranker] Ollama not available: %s", exc)
            return False

    # ------------------------------------------------------------------
    # Internal: Ollama scoring
    # ------------------------------------------------------------------

    def _score_via_ollama(
        self,
        query: str,
        id_text_pairs: List[Tuple[int, str]],
    ) -> Dict[int, float]:
        """
        Score (query, text) pairs using Ollama NIMA_LLM_MODEL.
        Uses the shared llm_complete from nima_core.llm_client.

        Processes in batches of BATCH_SIZE to be rate-limit friendly.
        Returns dict of {memory_id: score}.

        Speed gate: if any single call exceeds 2s, abort and return what we have
        so reranking doesn't add 100s of latency on a loaded model.
        """
        from nima_core.llm_client import llm_complete

        scores: Dict[int, float] = {}
        model = self._detect_model()
        max_time_per_call = 2.0  # seconds — abort if model is this slow

        for i in range(0, len(id_text_pairs), self.BATCH_SIZE):
            batch = id_text_pairs[i:i + self.BATCH_SIZE]
            for mem_id, text in batch:
                prompt = _RERANK_PROMPT_TEMPLATE.format(
                    query=query,
                    memory_text=text[:self.MAX_TEXT_LENGTH],
                )
                try:
                    start = time.monotonic()
                    response = llm_complete(
                        prompt,
                        model=model,
                        max_tokens=8,
                        timeout=5,  # reduced from 15s — too slow means skip
                    )
                    elapsed = time.monotonic() - start
                    if elapsed > max_time_per_call:
                        logger.warning(
                            "[reranker] %s too slow (%.1fs) — skipping rerank for this batch",
                            model, elapsed,
                        )
                        return scores  # return what we have, skip remaining
                    score = self._parse_score(response)
                    scores[mem_id] = score
                except Exception as exc:
                    logger.debug("[reranker] Ollama scoring failed for mem_id=%d: %s", mem_id, exc)
                    scores[mem_id] = 0.0
            # Small delay between batches to avoid overwhelming Ollama
            if i + self.BATCH_SIZE < len(id_text_pairs):
                time.sleep(0.2)

        return scores

    def _detect_model(self) -> str:
        """Return the configured Ollama model."""
        try:
            from nima_core.config import NIMA_LLM_MODEL
            return NIMA_LLM_MODEL or "qwen3-coder:480b-cloud"
        except Exception:
            return "qwen3-coder:480b-cloud"

    @staticmethod
    def _parse_score(response: Optional[str]) -> float:
        """Extract a 0.0-1.0 float from LLM response text."""
        if not response:
            return 0.0
        text = response.strip()
        # Collect standalone numeric tokens; prefer the first already in [0, 1].
        matches = re.findall(r'(?<![\w/])(-?(?:\d*\.\d+|\d+))(?![\w/])', text)
        for token in matches:
            val = float(token)
            if 0.0 <= val <= 1.0:
                return val
        if matches:
            val = float(matches[0])
            return max(0.0, min(1.0, val))
        # Fallback: last-resort
        try:
            val = float(text)
            return max(0.0, min(1.0, val))
        except ValueError:
            return 0.0

    # ------------------------------------------------------------------
    # Internal: DeepInfra scoring
    # ------------------------------------------------------------------

    def _score_via_deepinfra(
        self,
        query: str,
        id_text_pairs: List[Tuple[int, str]],
    ) -> Dict[int, float]:
        """Score (query, text) pairs using DeepInfra Qwen3-Reranker-4B."""
        import urllib.request

        pairs = [[query, text] for _, text in id_text_pairs]
        payload = json.dumps({"pairs": pairs}).encode()

        req = urllib.request.Request(
            self.DEEPINFRA_ENDPOINT,
            data=payload,
            headers={
                "Authorization": f"Bearer {self._deepinfra_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=self.DEEPINFRA_TIMEOUT_SECS) as resp:
            data = json.loads(resp.read().decode())

        raw_scores: List[float] = []
        if "scores" in data:
            raw_scores = [float(s) for s in data["scores"]]
        elif "output" in data:
            raw_scores = [float(item.get("score", 0.0)) for item in data["output"]]
        else:
            raise ValueError(f"Unexpected DeepInfra response format: {list(data.keys())}")

        if len(raw_scores) != len(id_text_pairs):
            raise ValueError(f"Expected {len(id_text_pairs)} scores, got {len(raw_scores)}")

        return {
            mem_id: raw_scores[i]
            for i, (mem_id, _) in enumerate(id_text_pairs)
        }

    def _batch_score(
        self,
        query: str,
        id_text_pairs: List[Tuple[int, str]],
    ) -> Tuple[Dict[int, float], str]:
        """
        Route to the best available backend.
        Tries Ollama first, falls back to DeepInfra.

        Returns:
            Tuple of (scores dict, backend identifier).
            The backend identifier is suitable for use in cache keys to distinguish
            scores produced by different models/backends.
        """
        # Use cached availability check. _available is populated by is_available() above.
        if not hasattr(self, '_available') or self._available is None:
            self.is_available()
        # Reuse the cached availability result from is_available().
        # _available is True/False after is_available() call above — no extra probe needed.
        if self._available and self._detect_model():
            try:
                return (self._score_via_ollama(query, id_text_pairs), f"ollama:{self._detect_model()}")
            except Exception as exc:
                logger.debug("[reranker] Ollama backend failed, trying DeepInfra: %s", exc)

        # Fall back to DeepInfra
        if self._deepinfra_key:
            return (self._score_via_deepinfra(query, id_text_pairs), f"deepinfra:{self.DEEPINFRA_MODEL}")

        raise RuntimeError("No reranker backend available")

    # ------------------------------------------------------------------
    # Internal: cache
    # ------------------------------------------------------------------

    def _ensure_cache_db(self) -> None:
        try:
            Path(self._cache_db).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._cache_db, timeout=3.0)
            conn.executescript(_RERANKER_CACHE_DDL)
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.debug("[reranker] _ensure_cache_db: %s", exc)

    def _get_cached_score(self, cache_key: str) -> Optional[float]:
        try:
            conn = sqlite3.connect(self._cache_db, timeout=2.0)
            cutoff = int(time.time()) - _CACHE_TTL_SECS
            row = conn.execute(
                "SELECT score FROM reranker_cache WHERE cache_key = ? AND created_at > ?",
                (cache_key, cutoff),
            ).fetchone()
            conn.close()
            return float(row[0]) if row else None
        except Exception:
            return None

    def _cache_score(
        self, cache_key: str, score: float, backend: Optional[str] = None
    ) -> None:
        """Store a score in the cache with the actual backend/model name."""
        try:
            # Determine the actual model name based on backend
            if backend == "deepinfra":
                model_name = self.DEEPINFRA_MODEL
            elif backend == "ollama":
                model_name = self._detect_model()
            else:
                model_name = "unknown"

            conn = sqlite3.connect(self._cache_db, timeout=2.0)
            conn.execute(
                "INSERT OR REPLACE INTO reranker_cache (cache_key, score, model, created_at) VALUES (?, ?, ?, ?)",
                (cache_key, score, model_name, int(time.time())),
            )
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.debug("[reranker] _cache_score: %s", exc)

    @staticmethod
    def _hash_query(query: str) -> str:
        return hashlib.sha256(query.encode()).hexdigest()[:16]

    @staticmethod
    def _resolve_deepinfra_key() -> Optional[str]:
        key = os.environ.get("DEEPINFRA_API_KEY", "").strip()
        if key:
            return key
        try:
            result = subprocess.run(
                ["doppler", "secrets", "get", "DEEPINFRA_API_KEY", "--plain"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass
        return None
