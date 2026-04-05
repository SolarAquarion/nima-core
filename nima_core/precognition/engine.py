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
import time
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH
from nima_core.llm_config import resolve_llm_config
from nima_core.storage.unified_db import get_unified_conn

from .circuit_breaker import CircuitBreaker
from .context_generator import ContextGenerator
from .miner import PatternMiner
from .predictor import PrecognitionPredictor, filter_patterns
from .storage import PrecognitionStorage

logger = logging.getLogger(__name__)


def _persist_patterns(storage, pattern_type: str, patterns: list) -> None:
    """Persist mined patterns to precog_patterns for survival between runs."""
    if not patterns or not storage:
        return
    try:
        for pat in patterns:
            key = _pattern_key(pattern_type, pat)
            if not key:
                continue
            storage.store_pattern(
                pattern_type=pattern_type,
                pattern_key=key,
                pattern_json=json.dumps(pat),
                confidence=pat.get("confidence", 0.0),
                evidence_count=pat.get("observation_count", pat.get("count", 0)),
            )
    except Exception as exc:
        logger.warning("Pattern persistence failed (%s): %s", pattern_type, exc, exc_info=True)


def _pattern_key(pattern_type: str, pat: dict) -> str:
    """Generate a unique key for a pattern. Returns empty string to skip malformed entries."""
    if pattern_type == "temporal_markov":
        src, dst = pat.get("source"), pat.get("target")
        return f"{src}->{dst}" if src and dst else ""
    elif pattern_type == "sequence_ngram":
        ngram = pat.get("ngram", [])
        return "->".join(str(x) for x in ngram) if ngram else ""
    elif pattern_type == "entity_lifecycle":
        entity, phase = pat.get("entity"), pat.get("phase")
        return f"{entity}:{phase}" if entity and phase else ""
    elif pattern_type == "affect_dynamics":
        entity = pat.get("entity")
        from_affect = pat.get("from_affect")
        to_affect = pat.get("to_affect")
        return f"{entity}:{from_affect}->{to_affect}" if entity and from_affect and to_affect else ""
    return ""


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
        min_prediction_confidence: float = 0.4,
        min_predictions_to_store: int = 3,
        v2_enabled: bool = True,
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

        # V2 pipeline toggle
        self.v2_enabled = v2_enabled

        # Component instances (lazy init)
        self._miner: Optional[PatternMiner] = None
        self._predictor: Optional[PrecognitionPredictor] = None
        self._storage: Optional[PrecognitionStorage] = None
        self._context_gen: Optional[ContextGenerator] = None

        # V2 component instances (lazy init, all Optional)
        self._temporal_markov: Optional[Any] = None
        self._sequence_ngram: Optional[Any] = None
        self._entity_lifecycle: Optional[Any] = None
        self._affect_dynamics: Optional[Any] = None
        self._cascade_predictor: Optional[Any] = None
        self._hebbian_spreader: Optional[Any] = None
        self._affect_trajectory: Optional[Any] = None
        self._ema_tracker: Optional[Any] = None
        self._feedback_recorder: Optional[Any] = None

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
                max_tokens=4096,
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
        # V2 component cleanup
        self._temporal_markov = None
        self._sequence_ngram = None
        self._entity_lifecycle = None
        self._affect_dynamics = None
        self._cascade_predictor = None
        self._hebbian_spreader = None
        self._affect_trajectory = None
        self._ema_tracker = None
        self._feedback_recorder = None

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

    # ── V2 Pipeline ────────────────────────────────────────────────────────────

    def _init_v2_miners(self) -> None:
        """Lazily initialize V2 miner instances."""
        if self._temporal_markov is None:
            from .miners import TemporalMarkov
            self._temporal_markov = TemporalMarkov(lookback_days=self.lookback_days)
        if self._sequence_ngram is None:
            from .miners import SequenceNGram
            self._sequence_ngram = SequenceNGram()
        if self._entity_lifecycle is None:
            from .miners import EntityLifecycle
            self._entity_lifecycle = EntityLifecycle()
        if self._affect_dynamics is None:
            from .miners import AffectDynamics
            self._affect_dynamics = AffectDynamics(lookback_days=self.lookback_days)

    def _init_v2_predictors(self) -> None:
        """Lazily initialize V2 predictor instances."""
        if self._cascade_predictor is None:
            from .predictors import CascadePredictor
            self._cascade_predictor = CascadePredictor()
        if self._hebbian_spreader is None:
            from .predictors import HebbianSpreader
            self._hebbian_spreader = HebbianSpreader()
        if self._affect_trajectory is None:
            from .predictors import AffectTrajectory
            self._affect_trajectory = AffectTrajectory()

    def _init_v2_scoring(self) -> None:
        """Lazily initialize V2 scoring/feedback instances."""
        if self._ema_tracker is None:
            from .scoring import EMAWeightTracker
            self._ema_tracker = EMAWeightTracker(storage=self.storage)
        if self._feedback_recorder is None:
            try:
                from .feedback import FeedbackRecorder
                self._feedback_recorder = FeedbackRecorder(
                    storage=self.storage, ema_tracker=self._ema_tracker
                )
            except ImportError:
                logger.debug("FeedbackRecorder not available, skipping")

    def _entity_names_to_node_ids(
        self, conn: Any, names: List[str]
    ) -> List[int]:
        """Map entity names to recent memory node IDs."""
        if not names:
            return []
        placeholders = ",".join("?" for _ in names)
        try:
            rows = conn.execute(
                f"""SELECT DISTINCT mn.id FROM memory_nodes mn
                    JOIN memory_entities me ON me.memory_id = mn.id
                    JOIN entities e ON e.id = me.entity_id
                    WHERE e.name IN ({placeholders}) AND mn.is_ghost = 0
                    ORDER BY mn.timestamp DESC LIMIT 100""",
                names,
            ).fetchall()
            return [r[0] for r in rows]
        except Exception as exc:
            logger.warning("Entity-to-node-id mapping failed: %s", exc)
            return []

    def run_v2_pipeline(self) -> Dict[str, Any]:
        """Run the V2 algorithmic pipeline: miners -> predictors -> RRF -> store."""
        from .scoring import rrf_aggregate
        from .predictors import PredictionResult
        from .miners import MinerResult

        stats: Dict[str, Any] = {"timings_ms": {}}
        pipeline_start = time.time()

        if self.db_path is None:
            return {"status": "error", "reason": "no db_path configured"}

        # Open connection
        t0 = time.time()
        conn = get_unified_conn(self.db_path)
        stats["timings_ms"]["conn"] = round((time.time() - t0) * 1000, 1)

        try:
            return self._run_v2_pipeline_body(conn, stats, pipeline_start)
        finally:
            conn.close()

    def _run_v2_pipeline_body(
        self,
        conn: Any,
        stats: Dict[str, Any],
        pipeline_start: float,
    ) -> Dict[str, Any]:
        """Inner body of run_v2_pipeline, called within try/finally for conn.close()."""
        from .scoring import rrf_aggregate
        from .predictors import PredictionResult
        from .miners import MinerResult

        # Initialize V2 components lazily
        self._init_v2_miners()
        self._init_v2_predictors()
        self._init_v2_scoring()

        # ── Feedback pass ────────────────────────────────────────────────────
        feedback_stats: Dict[str, int] = {}
        if self._feedback_recorder is not None:
            try:
                t0 = time.time()
                feedback_stats = self._feedback_recorder.record_matches(conn)
                stats["timings_ms"]["feedback"] = round((time.time() - t0) * 1000, 1)
            except Exception as exc:
                logger.error("V2 feedback pass failed: %s", exc)
        stats["feedback"] = feedback_stats

        # ── Mining pass ──────────────────────────────────────────────────────
        markov_result = MinerResult(pattern_type="temporal_markov")
        ngram_result = MinerResult(pattern_type="sequence_ngram")
        lifecycle_result = MinerResult(pattern_type="entity_lifecycle")
        affect_result = MinerResult(pattern_type="affect_dynamics")
        sessions: List[Any] = []

        # 1. TemporalMarkov
        try:
            t0 = time.time()
            markov_result = self._temporal_markov.mine(conn)
            stats["timings_ms"]["temporal_markov"] = round((time.time() - t0) * 1000, 1)
            sessions = markov_result.metadata.get("sessions", [])
        except Exception as exc:
            logger.error("TemporalMarkov failed: %s", exc)

        # 2. SequenceNGram (uses sessions from Markov)
        try:
            t0 = time.time()
            ngram_result = self._sequence_ngram.mine_from_sessions(sessions)
            stats["timings_ms"]["sequence_ngram"] = round((time.time() - t0) * 1000, 1)
        except Exception as exc:
            logger.error("SequenceNGram failed: %s", exc)

        # 3. EntityLifecycle (readiness-gated)
        try:
            t0 = time.time()
            if self._entity_lifecycle.check_readiness(conn):
                # Weekly extended lookback on Sundays
                if datetime.now().weekday() == 6:
                    original_window = self._entity_lifecycle.window_weeks
                    self._entity_lifecycle.window_weeks = 90 // 7
                    lifecycle_result = self._entity_lifecycle.mine(conn)
                    self._entity_lifecycle.window_weeks = original_window
                else:
                    lifecycle_result = self._entity_lifecycle.mine(conn)
            stats["timings_ms"]["entity_lifecycle"] = round((time.time() - t0) * 1000, 1)
        except Exception as exc:
            logger.error("EntityLifecycle failed: %s", exc)

        # 4. AffectDynamics (readiness-gated)
        affect_ready = False
        try:
            t0 = time.time()
            if self._affect_dynamics.check_readiness(conn):
                affect_result = self._affect_dynamics.mine(conn)
                affect_ready = True
            stats["timings_ms"]["affect_dynamics"] = round((time.time() - t0) * 1000, 1)
        except Exception as exc:
            logger.error("AffectDynamics failed: %s", exc)

        # ── Persist mined patterns (so they survive between daily runs) ─────
        _persist_patterns(self.storage, "temporal_markov", markov_result.patterns)
        _persist_patterns(self.storage, "sequence_ngram", ngram_result.patterns)
        _persist_patterns(self.storage, "entity_lifecycle", lifecycle_result.patterns)
        if affect_ready:
            _persist_patterns(self.storage, "affect_dynamics", affect_result.patterns)

        # ── Detect active entities (last 30 days) ──────────────────────────
        active_entities: List[str] = []
        try:
            cutoff_ms = int((datetime.now().timestamp() - 30 * 24 * 3600) * 1000)
            rows = conn.execute(
                """SELECT DISTINCT e.name FROM entities e
                   JOIN memory_entities me ON e.id = me.entity_id
                   JOIN memory_nodes mn ON me.memory_id = mn.id
                   WHERE mn.timestamp >= ? AND mn.is_ghost = 0
                   GROUP BY e.name ORDER BY COUNT(*) DESC LIMIT 50""",
                (cutoff_ms,),
            ).fetchall()
            active_entities = [r[0] for r in rows]
        except Exception as exc:
            logger.warning("Active entity detection failed: %s", exc)

        stats["active_entities"] = len(active_entities)

        # ── Prediction pass ──────────────────────────────────────────────────
        prediction_results: List[PredictionResult] = []

        # 5. CascadePredictor
        try:
            t0 = time.time()
            # CascadePredictor can use persisted patterns as fallback
            patterns = markov_result.patterns
            if not patterns:
                persisted = self.storage.get_patterns("temporal_markov")
                if persisted:
                    safe_patterns: list = []
                    for p in persisted:
                        raw = p.get("data")
                        if not raw:
                            continue
                        try:
                            pattern = json.loads(raw) if isinstance(raw, str) else raw
                        except (json.JSONDecodeError, TypeError):
                            logger.warning("Skipping invalid persisted Markov pattern")
                            continue
                        if isinstance(pattern, dict):
                            safe_patterns.append(pattern)
                    patterns = safe_patterns
                    logger.info("Using %d persisted Markov patterns", len(patterns))
            if patterns:
                cascade_result = self._cascade_predictor.predict(
                    active_entities,
                    MinerResult(pattern_type="temporal_markov", patterns=patterns),
                    ngram_result, lifecycle_result,
                )
            else:
                cascade_result = None
            if cascade_result.predictions:
                cascade_result.weight = self._ema_tracker.get_weight("cascade") if self._ema_tracker else 0.5
                prediction_results.append(cascade_result)
            stats["timings_ms"]["cascade"] = round((time.time() - t0) * 1000, 1)
        except Exception as exc:
            logger.error("CascadePredictor failed: %s", exc)

        # 6. HebbianSpreader (readiness-gated)
        try:
            t0 = time.time()
            if self._hebbian_spreader.check_readiness(conn):
                node_ids = self._entity_names_to_node_ids(conn, active_entities)
                hebbian_result = self._hebbian_spreader.predict(conn, node_ids)
                if hebbian_result.predictions:
                    hebbian_result.weight = self._ema_tracker.get_weight("hebbian") if self._ema_tracker else 0.5
                    prediction_results.append(hebbian_result)
            stats["timings_ms"]["hebbian"] = round((time.time() - t0) * 1000, 1)
        except Exception as exc:
            logger.error("HebbianSpreader failed: %s", exc)

        # 7. AffectTrajectory (only if affect mining passed)
        if affect_ready:
            try:
                t0 = time.time()
                affect_pred = self._affect_trajectory.predict(
                    affect_result, active_entities
                )
                if affect_pred.predictions:
                    affect_pred.weight = self._ema_tracker.get_weight("affect") if self._ema_tracker else 0.5
                    prediction_results.append(affect_pred)
                stats["timings_ms"]["affect_trajectory"] = round((time.time() - t0) * 1000, 1)
            except Exception as exc:
                logger.error("AffectTrajectory failed: %s", exc)

        # ── RRF aggregation ──────────────────────────────────────────────────
        t0 = time.time()
        aggregated = rrf_aggregate(prediction_results)
        stats["timings_ms"]["rrf"] = round((time.time() - t0) * 1000, 1)

        # ── Store V2 predictions ─────────────────────────────────────────────
        stored = 0
        try:
            t0 = time.time()
            stored = self.storage.store_v2_predictions(aggregated)
            stats["timings_ms"]["store"] = round((time.time() - t0) * 1000, 1)
        except Exception as exc:
            logger.error("V2 prediction storage failed: %s", exc)

        # ── Expire stale ─────────────────────────────────────────────────────
        expired = 0
        try:
            expired = self.storage.cleanup_expired()
        except Exception as exc:
            logger.error("V2 cleanup failed: %s", exc)

        stats.update({
            "markov_patterns": len(markov_result.patterns),
            "ngram_patterns": len(ngram_result.patterns),
            "lifecycle_patterns": len(lifecycle_result.patterns),
            "affect_patterns": len(affect_result.patterns),
            "predictions_generated": len(aggregated),
            "stored": stored,
            "expired": expired,
            "total_ms": round((time.time() - pipeline_start) * 1000, 1),
        })

        logger.info(
            "V2 pipeline: %d patterns -> %d predictions, %d stored in %.0fms",
            len(markov_result.patterns) + len(ngram_result.patterns),
            len(aggregated),
            stored,
            stats["total_ms"],
        )

        return stats

    # ── Full Cycle ────────────────────────────────────────────────────────────

    def run_mining_cycle(self) -> Dict[str, Any]:
        """Full pipeline: mine patterns -> generate predictions -> store.

        If v2_enabled, runs the V2 algorithmic pipeline instead of the
        v1 LLM-based pipeline.
        """
        if self.v2_enabled:
            v2_stats = self.run_v2_pipeline()
            total_patterns = (
                v2_stats.get("markov_patterns", 0)
                + v2_stats.get("ngram_patterns", 0)
                + v2_stats.get("lifecycle_patterns", 0)
                + v2_stats.get("affect_patterns", 0)
            )
            generated = v2_stats.get("predictions_generated", 0)
            stored = v2_stats.get("stored", 0)

            if total_patterns == 0 and generated == 0:
                return {
                    "status": "no_signal",
                    "reason": "v2_pipeline: no patterns or predictions generated",
                    "memory_count": v2_stats.get("active_entities", 0),
                    "patterns": 0,
                    "generated": 0,
                    "stored": 0,
                    "v2_stats": v2_stats,
                }

            return {
                "status": "ok",
                "reason": "v2_pipeline",
                "memory_count": v2_stats.get("active_entities", 0),
                "patterns": total_patterns,
                "generated": generated,
                "stored": stored,
                "v2_stats": v2_stats,
            }

        # ── V1 LLM pipeline (unchanged) ─────────────────────────────────────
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
