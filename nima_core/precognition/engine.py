#!/usr/bin/env python3
"""NIMA Precognition — Proposal #4: Precognitive Memory Injection
==============================================================
# EMBEDDING STANDARD: Use nima_core.embeddings — see docs/EMBEDDING_STANDARD.md

Mine temporal patterns from memory, generate predictions via LLM,
and inject the most relevant precognitions into agent prompts.

v3.0: Refactored with separated concerns:
- miner.PatternMiner: Pattern extraction (DB reads only)
- predictor.PrecognitionPredictor: LLM generation (pure function)
- storage.PrecognitionStorage: Persistence (writes only)
- context_generator.ContextGenerator: Prompt formatting
- circuit_breaker.CircuitBreaker: Graceful degradation

Usage:
    from nima_core.precognition import NimaPrecognition

    pc = NimaPrecognition()

    # Mine patterns and generate predictions (run daily/weekly)
    pc.run_mining_cycle()

    # Inject relevant precognitions into a task prompt
    enriched_prompt = pc.inject("Write a research summary on neural oscillations")
    print(enriched_prompt)
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH
from nima_core.llm_config import resolve_llm_config

from .circuit_breaker import CircuitBreaker
from .context_generator import ContextGenerator
from .miner import PatternMiner
from .predictor import PrecognitionPredictor, filter_patterns
from .storage import PrecognitionStorage

logger = logging.getLogger(__name__)


def _default_nima_db() -> Path:
    """Return the configured unified NIMA database path."""
    return Path(NIMA_DB_PATH).expanduser()


class NimaPrecognition:
    """Mine temporal patterns from SQLite memory and generate predictions.

    Thin orchestration layer that delegates to specialized components:
    - PatternMiner for pattern extraction
    - PrecognitionPredictor for LLM generation
    - PrecognitionStorage for persistence
    - ContextGenerator for prompt injection

    Reads and writes to the unified ``nima.db`` SQLite database.
    """

    DEFAULT_PRECOG_DB = str(NIMA_DB_PATH)

    def __init__(
        self,
        db_path: Optional[str] = None,
        precog_db_path: Optional[str] = None,
        llm_base_url: Optional[str] = None,
        llm_api_key: Optional[str] = None,
        llm_model: Optional[str] = None,
        voyage_api_key: Optional[str] = None,
        lookback_days: int = 30,
        min_memory_count: int = 25,
        min_pattern_count: int = 2,
        min_pattern_frequency: int = 3,
        min_pattern_confidence: float = 0.35,
        min_prediction_confidence: float = 0.6,
        min_predictions_to_store: int = 1,
    ):
        # Paths
        if db_path is not None:
            self.db_path: Optional[Path] = Path(db_path).expanduser()
        else:
            self.db_path = _default_nima_db()

        self.precog_db_path = Path(
            precog_db_path or self.DEFAULT_PRECOG_DB
        ).expanduser()

        # LLM config
        llm_config = resolve_llm_config(
            api_key=llm_api_key, model=llm_model, base_url=llm_base_url
        )
        self.llm_model = llm_config.model

        # Thresholds
        self.lookback_days = lookback_days
        self.min_memory_count = max(1, int(min_memory_count))
        self.min_pattern_count = max(1, int(min_pattern_count))
        self.min_pattern_frequency = max(1, int(min_pattern_frequency))
        self.min_pattern_confidence = float(min_pattern_confidence)
        self.min_prediction_confidence = float(min_prediction_confidence)
        self.min_predictions_to_store = max(1, int(min_predictions_to_store))

        # Component instances (lazy init)
        self._miner: Optional[PatternMiner] = None
        self._predictor: Optional[PrecognitionPredictor] = None
        self._storage: Optional[PrecognitionStorage] = None
        self._context_gen: Optional[ContextGenerator] = None

        # Circuit breaker for storage operations
        self._storage_breaker = CircuitBreaker(
            name="precognition_storage",
            failure_threshold=3,
            recovery_timeout=30.0,
        )

    # ── Component accessors (lazy initialization) ─────────────────────────────

    @property
    def miner(self) -> PatternMiner:
        """Lazy initialization of PatternMiner."""
        if self._miner is None:
            if self.db_path is None:
                raise RuntimeError("db_path is required for pattern mining")
            self._miner = PatternMiner(
                db_path=self.db_path,
                lookback_days=self.lookback_days,
            )
        return self._miner

    @property
    def predictor(self) -> PrecognitionPredictor:
        """Lazy initialization of PrecognitionPredictor."""
        if self._predictor is None:
            self._predictor = PrecognitionPredictor(
                llm_model=self.llm_model,
                max_tokens=1000,
                timeout=60,
            )
        return self._predictor

    @property
    def storage(self) -> PrecognitionStorage:
        """Lazy initialization of PrecognitionStorage."""
        if self._storage is None:
            self._storage = PrecognitionStorage(
                db_path=self.precog_db_path,
            )
        return self._storage

    # ── Context manager / cleanup ─────────────────────────────────────────────

    def close(self) -> None:
        """Close all component connections."""
        if self._storage is not None:
            self._storage.close()
            self._storage = None
        self._miner = None
        self._predictor = None
        self._context_gen = None

    def __enter__(self) -> "NimaPrecognition":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ── Readiness check ───────────────────────────────────────────────────────

    def assess_readiness(self) -> Dict[str, Any]:
        """Check whether enough memory history exists to mine patterns."""
        return self.miner.assess_readiness(min_memory_count=self.min_memory_count)

    # ── Pattern Mining ─────────────────────────────────────────────────────────

    def mine_patterns(self) -> List[Dict[str, Any]]:
        """Mine recurring temporal patterns from the memory database."""
        patterns = self.miner.mine_patterns()
        entity_patterns = self.miner.mine_entity_patterns(min_occurrences=2)
        patterns.extend(entity_patterns)
        return patterns

    # ── Pattern filtering ─────────────────────────────────────────────────────

    def filter_useful_patterns(
        self, patterns: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Filter patterns by confidence and frequency thresholds."""
        return filter_patterns(
            patterns,
            min_confidence=self.min_pattern_confidence,
            min_frequency=self.min_pattern_frequency,
        )

    # ── LLM Prediction Generation ─────────────────────────────────────────────

    def generate_precognitions(
        self, patterns: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Call LLM to generate predictions from mined patterns."""
        return self.predictor.generate_predictions(
            patterns,
            min_confidence=self.min_prediction_confidence,
            days_ahead=7,
        )

    def filter_useful_precognitions(
        self, precognitions: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Filter predictions by confidence threshold."""
        useful = []
        for p in precognitions:
            what = str(p.get("what", "") or "").strip()
            confidence = float(p.get("confidence", 0.0) or 0.0)
            if not what or confidence < self.min_prediction_confidence:
                continue
            useful.append({**p, "what": what, "confidence": confidence})
        return useful

    # ── Storage ───────────────────────────────────────────────────────────────

    def store_precognitions(self, precognitions: List[Dict[str, Any]]) -> int:
        """Store predictions in SQLite with circuit breaker protection."""
        if not self._storage_breaker.is_available():
            logger.warning("Storage circuit breaker is open - skipping storage")
            return 0

        try:
            with self.storage:
                return self.storage.store_predictions(precognitions)
        except Exception as e:
            logger.error("Failed to store precognitions: %s", e)
            self._storage_breaker._on_failure()
            return 0

    # ── Injection ─────────────────────────────────────────────────────────────

    def get_relevant(self, task: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """Retrieve precognitions most relevant to the given task string."""
        if not self._storage_breaker.is_available():
            logger.warning("Storage circuit breaker is open - skipping retrieval")
            return []

        try:
            with self.storage:
                return self.storage.get_relevant(task, top_k=top_k)
        except Exception as e:
            logger.error("Failed to retrieve precognitions: %s", e)
            self._storage_breaker._on_failure()
            return []

    def inject(self, task: str, top_k: int = 3) -> str:
        """Inject relevant precognitions into a task prompt."""
        relevant = self.get_relevant(task, top_k=top_k)

        if self._context_gen is None:
            self._context_gen = ContextGenerator()

        return self._context_gen.inject(task, relevant, top_k)

    # ── Full Cycle ────────────────────────────────────────────────────────────

    def run_mining_cycle(self) -> Dict[str, Any]:
        """Full pipeline: mine patterns → generate predictions → store."""
        # Step 1: Check readiness
        readiness = self.assess_readiness()
        if not readiness.get("ready"):
            return {
                "status": "no_signal",
                "reason": readiness.get("reason", "not ready"),
                "memory_count": readiness.get("memory_count", 0),
                "patterns": 0,
                "useful_patterns": 0,
                "generated": 0,
                "useful_predictions": 0,
                "stored": 0,
            }

        # Step 2: Mine patterns
        patterns = self.mine_patterns()
        useful_patterns = self.filter_useful_patterns(patterns)
        if len(useful_patterns) < self.min_pattern_count:
            return {
                "status": "no_signal",
                "reason": (
                    f"not enough recurring patterns "
                    f"({len(useful_patterns)}/{self.min_pattern_count})"
                ),
                "memory_count": readiness.get("memory_count", 0),
                "patterns": len(patterns),
                "useful_patterns": len(useful_patterns),
                "generated": 0,
                "useful_predictions": 0,
                "stored": 0,
            }

        # Step 3: Generate predictions
        precogs = self.generate_precognitions(useful_patterns)
        useful_precogs = self.filter_useful_precognitions(precogs)
        if len(useful_precogs) < self.min_predictions_to_store:
            return {
                "status": "no_signal",
                "reason": (
                    f"no actionable precognitions above confidence threshold "
                    f"({len(useful_precogs)}/{self.min_predictions_to_store})"
                ),
                "memory_count": readiness.get("memory_count", 0),
                "patterns": len(patterns),
                "useful_patterns": len(useful_patterns),
                "generated": len(precogs),
                "useful_predictions": len(useful_precogs),
                "stored": 0,
            }

        # Step 4: Store predictions
        stored = self.store_precognitions(useful_precogs)
        return {
            "status": "ok",
            "reason": "ok",
            "memory_count": readiness.get("memory_count", 0),
            "patterns": len(patterns),
            "useful_patterns": len(useful_patterns),
            "generated": len(precogs),
            "useful_predictions": len(useful_precogs),
            "stored": stored,
        }

    def cleanup_expired(self) -> int:
        """Mark expired predictions as expired."""
        if not self._storage_breaker.is_available():
            logger.warning("Storage circuit breaker is open - skipping cleanup")
            return 0

        try:
            with self.storage:
                return self.storage.cleanup_expired()
        except Exception as e:
            logger.error("Failed to cleanup expired precognitions: %s", e)
            self._storage_breaker._on_failure()
            return 0


def mine(**kwargs: Any) -> Dict[str, Any]:
    """Run the precognition mining cycle for cron-style callers."""
    with NimaPrecognition(**kwargs) as pc:
        return pc.run_mining_cycle()


__all__ = ["NimaPrecognition", "mine"]
