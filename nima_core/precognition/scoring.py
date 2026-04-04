"""Scoring - RRF ensemble aggregation and EMA weight tracking.

Combines predictions from multiple predictors using Reciprocal Rank Fusion,
with self-correcting EMA-based predictor reliability weights.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from typing import Any, Dict, List, Optional

from nima_core.precognition.predictors import PredictionResult

logger = logging.getLogger(__name__)

# RRF constant (matches unified_retrieve)
RRF_K = 60
# Maximum predictions to return
MAX_PREDICTIONS = 15


def rrf_aggregate(results: List[PredictionResult]) -> List[Dict[str, Any]]:
    """Aggregate predictions from multiple predictors using Reciprocal Rank Fusion.

    RRF formula: score(d) = sum(w_i / (k + rank_i(d)))
    where w_i is the predictor weight and k=60.

    Deduplicates by SHA256 hash of normalized prediction text.

    Args:
        results: List of PredictionResult from each predictor.

    Returns:
        Top 15 predictions ranked by RRF score, each tagged with source predictors.
    """
    if not results:
        return []

    # Accumulate RRF scores per unique prediction
    # Key: dedup hash -> {prediction dict, rrf_score, source_predictors}
    scored: Dict[str, Dict[str, Any]] = {}

    for result in results:
        if not result.predictions:
            continue

        weight = result.weight

        for rank, pred in enumerate(result.predictions):
            what = pred.get("what", "")
            if not what:
                continue

            # Deduplication key: SHA256 of normalized text
            normalized = what.strip().lower()
            dedup_key = hashlib.sha256(normalized.encode()).hexdigest()

            rrf_score = weight / (RRF_K + rank)

            if dedup_key in scored:
                scored[dedup_key]["rrf_score"] += rrf_score
                if result.source not in scored[dedup_key]["source_predictors"]:
                    scored[dedup_key]["source_predictors"].append(result.source)
                # Keep the higher confidence
                existing_conf = scored[dedup_key]["prediction"].get("confidence", 0)
                new_conf = pred.get("confidence", 0)
                if new_conf > existing_conf:
                    scored[dedup_key]["prediction"] = dict(pred)
            else:
                scored[dedup_key] = {
                    "prediction": dict(pred),
                    "rrf_score": rrf_score,
                    "source_predictors": [result.source],
                }

    # Sort by RRF score descending
    ranked = sorted(scored.values(), key=lambda x: x["rrf_score"], reverse=True)

    # Build final output
    output: List[Dict[str, Any]] = []
    for entry in ranked[:MAX_PREDICTIONS]:
        pred = entry["prediction"]
        pred["rrf_score"] = round(entry["rrf_score"], 6)
        pred["source_predictors"] = entry["source_predictors"]
        output.append(pred)

    return output


class EMAWeightTracker:
    """Track predictor reliability using exponential moving average.

    Uses Adam-style moment estimation for stable convergence:
    - m_t = beta1 * m_{t-1} + (1 - beta1) * outcome
    - v_t = beta2 * v_{t-1} + (1 - beta2) * outcome^2
    - Bias-corrected reliability = m_hat / (sqrt(v_hat) + epsilon)

    Persists weights to precog_patterns with pattern_type='weight'.
    """

    BETA1 = 0.9
    BETA2 = 0.999
    EPSILON = 1e-8
    NEUTRAL_PRIOR = 0.5

    def __init__(self, storage: Optional[Any] = None):
        """Initialize weight tracker.

        Args:
            storage: PrecognitionStorage instance for persistence.
                     If None, weights are in-memory only.
        """
        self._storage = storage
        # State per predictor: {name: {"m": float, "v": float, "t": int, "weight": float}}
        self._state: Dict[str, Dict[str, float]] = {}
        self._load_weights()

    def _load_weights(self) -> None:
        """Load persisted weights from storage."""
        if self._storage is None:
            return
        try:
            patterns = self._storage.get_patterns("weight")
            for pat in patterns:
                name = pat["key"]
                data = pat["data"] if isinstance(pat["data"], dict) else {}
                self._state[name] = {
                    "m": float(data.get("m", 0.0)),
                    "v": float(data.get("v", 0.0)),
                    "t": int(data.get("t", 0)),
                    "weight": float(data.get("weight", self.NEUTRAL_PRIOR)),
                }
        except Exception as exc:
            logger.warning("Failed to load EMA weights: %s", exc)

    def get_weight(self, predictor_name: str) -> float:
        """Get current reliability weight for a predictor.

        Args:
            predictor_name: Name of the predictor.

        Returns:
            Current reliability weight (neutral prior 0.5 if no observations).
        """
        state = self._state.get(predictor_name)
        if state is None or state["t"] == 0:
            return self.NEUTRAL_PRIOR
        return state["weight"]

    def update(self, predictor_name: str, outcome: float) -> None:
        """Update predictor weight with a new observation.

        Args:
            predictor_name: Name of the predictor.
            outcome: Observation value (1.0 for hit, 0.0 for miss).
        """
        state = self._state.get(predictor_name, {"m": 0.0, "v": 0.0, "t": 0, "weight": self.NEUTRAL_PRIOR})

        t = int(state["t"]) + 1
        m = self.BETA1 * state["m"] + (1 - self.BETA1) * outcome
        v = self.BETA2 * state["v"] + (1 - self.BETA2) * (outcome ** 2)

        # Bias correction
        m_hat = m / (1 - self.BETA1 ** t)
        v_hat = v / (1 - self.BETA2 ** t)

        # Reliability estimate
        weight = m_hat / (math.sqrt(v_hat) + self.EPSILON)
        # Clamp to [0, 1] range
        weight = max(0.0, min(1.0, weight))

        self._state[predictor_name] = {
            "m": m,
            "v": v,
            "t": t,
            "weight": weight,
        }

        self._persist(predictor_name)

    def _persist(self, predictor_name: str) -> None:
        """Persist weight state to storage."""
        if self._storage is None:
            return
        state = self._state.get(predictor_name)
        if state is None:
            return
        try:
            self._storage.store_pattern(
                pattern_type="weight",
                pattern_key=predictor_name,
                pattern_json=json.dumps({
                    "m": state["m"],
                    "v": state["v"],
                    "t": state["t"],
                    "weight": state["weight"],
                }),
                confidence=state["weight"],
                evidence_count=int(state["t"]),
            )
        except Exception as exc:
            logger.warning("Failed to persist EMA weight for %s: %s", predictor_name, exc)
