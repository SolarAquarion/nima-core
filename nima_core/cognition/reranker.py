#!/usr/bin/env python3
"""
NIMA 2.0 Phase 7 — Cross-Encoder Reranker
===========================================
Two-stage retrieval: fast RRF → cross-encoder → final ranking.

Stage 1: hebbian_rrf retrieves top-20 candidates (fast, no content reading)
Stage 2: cross-encoder reads (query + memory) jointly and scores true relevance

Uses DeepInfra API for Qwen/Qwen3-Reranker-4B — no local GPU required.
Falls back to RRF result if API is unavailable.

Results are cached by (query_hash, memory_id) in SQLite to avoid redundant API calls.

Pipeline:
    query → RRFRetriever (top-20 candidates)
          → CrossEncoderReranker (scores query+memory pairs)
          → top-7 returned

Usage:
    reranker = CrossEncoderReranker()

    # High-quality retrieval
    results = reranker.rerank(
        query="What did I do last time AtlasDB crashed?",
        candidates=[(memory_id, rrf_score), ...],
        memory_texts={memory_id: "text..."},
        top_k=7,
    )

    # Via /retrieve endpoint: method="rerank"

Author: NIMA 2.0 Phase 7
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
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
# CrossEncoderReranker
# ---------------------------------------------------------------------------

class CrossEncoderReranker:
    """
    Cross-encoder reranker using DeepInfra's Qwen/Qwen3-Reranker-4B API.

    Cross-encoders read (query, memory_text) pairs jointly — fundamentally
    different from RRF which only looks at rank positions. The cross-encoder
    understands *why* a memory is relevant to the query.

    Fallback: if API unavailable or times out, returns RRF result unchanged.
    Cache: (query_hash, memory_id) → score in SQLite, TTL 24h.
    """

    DEEPINFRA_ENDPOINT = "https://api.deepinfra.com/v1/inference/Qwen/Qwen3-Reranker-4B"
    MODEL_NAME = "Qwen/Qwen3-Reranker-4B"
    API_TIMEOUT_SECS = 15
    MAX_TEXT_LENGTH = 512  # Characters per memory text sent to reranker

    def __init__(
        self,
        api_key: Optional[str] = None,
        cache_db: Optional[str] = None,
    ) -> None:
        """
        Args:
            api_key:  DeepInfra API key. Resolved via doppler or env if not provided.
            cache_db: Path to SQLite cache DB (default: ~/.nima/memory/reranker_cache.sqlite).
        """
        self._api_key = api_key or self._resolve_api_key()
        self._available = bool(self._api_key)
        self._cache_db = cache_db or str(
            Path.home() / ".nima" / "memory" / "reranker_cache.sqlite"
        )
        self._ensure_cache_db()

        if not self._available:
            logger.warning(
                "[reranker] No DeepInfra API key — cross-encoder disabled, will fall back to RRF"
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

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
            Falls back to input candidates if API unavailable.
        """
        if not candidates:
            return []

        if not self._available:
            return candidates[:top_k]

        # Check cache first
        query_hash = self._hash_query(query)
        scored: List[Tuple[int, float]] = []
        needs_api: List[Tuple[int, str]] = []

        for mem_id, _ in candidates:
            cache_key = f"{query_hash}:{mem_id}"
            cached_score = self._get_cached_score(cache_key)
            if cached_score is not None:
                scored.append((mem_id, cached_score))
            else:
                text = memory_texts.get(mem_id, "")
                if text:
                    needs_api.append((mem_id, text[:self.MAX_TEXT_LENGTH]))
                else:
                    # No text available: use original RRF score
                    rrf_score = next((s for mid, s in candidates if mid == mem_id), 0.0)
                    scored.append((mem_id, rrf_score))

        # Batch API call for uncached items
        if needs_api and self._available:
            try:
                api_scores = self._batch_score(query, needs_api)
                for mem_id, score in api_scores.items():
                    cache_key = f"{query_hash}:{mem_id}"
                    self._cache_score(cache_key, score)
                    scored.append((mem_id, score))
            except Exception as exc:
                logger.warning("[reranker] API call failed, using RRF fallback: %s", exc)
                # Fallback: add uncached items with their original RRF scores
                for mem_id, _ in needs_api:
                    rrf_score = next((s for mid, s in candidates if mid == mem_id), 0.0)
                    scored.append((mem_id, rrf_score))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:top_k]

    def is_available(self) -> bool:
        return self._available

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
    # Internal: DeepInfra API
    # ------------------------------------------------------------------

    def _batch_score(
        self,
        query: str,
        id_text_pairs: List[Tuple[int, str]],
    ) -> Dict[int, float]:
        """
        Score (query, text) pairs using DeepInfra cross-encoder.

        Returns dict of {memory_id: score}.
        """
        import urllib.request

        pairs = [[query, text] for _, text in id_text_pairs]
        payload = json.dumps({"pairs": pairs}).encode()

        req = urllib.request.Request(
            self.DEEPINFRA_ENDPOINT,
            data=payload,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=self.API_TIMEOUT_SECS) as resp:
            data = json.loads(resp.read().decode())

        # DeepInfra returns {"scores": [float, ...]} or {"output": [{"score": float}, ...]}
        raw_scores: List[float] = []
        if "scores" in data:
            raw_scores = [float(s) for s in data["scores"]]
        elif "output" in data:
            raw_scores = [float(item.get("score", 0.0)) for item in data["output"]]
        else:
            raise ValueError(f"Unexpected DeepInfra response format: {list(data.keys())}")

        if len(raw_scores) != len(id_text_pairs):
            raise ValueError(
                f"Expected {len(id_text_pairs)} scores, got {len(raw_scores)}"
            )

        return {
            mem_id: raw_scores[i]
            for i, (mem_id, _) in enumerate(id_text_pairs)
        }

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

    def _cache_score(self, cache_key: str, score: float) -> None:
        try:
            conn = sqlite3.connect(self._cache_db, timeout=2.0)
            conn.execute(
                "INSERT OR REPLACE INTO reranker_cache (cache_key, score, model, created_at) VALUES (?, ?, ?, ?)",
                (cache_key, score, self.MODEL_NAME, int(time.time())),
            )
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.debug("[reranker] _cache_score: %s", exc)

    @staticmethod
    def _hash_query(query: str) -> str:
        return hashlib.sha256(query.encode()).hexdigest()[:16]

    @staticmethod
    def _resolve_api_key() -> Optional[str]:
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
