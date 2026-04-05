"""CascadePredictor - Markov + N-gram cascade predictions.

Consumes TemporalMarkov and SequenceNGram miner outputs to generate
entity co-occurrence predictions with lifecycle boosting.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any, Dict, List

from nima_core.precognition.miners import MinerResult

logger = logging.getLogger(__name__)


class CascadePredictor:
    """Generate cascade predictions from Markov transitions and n-gram sequences."""

    def predict(
        self,
        active_entities: List[str],
        markov_result: MinerResult,
        ngram_result: MinerResult,
        lifecycle_result: MinerResult,
    ) -> Any:
        """Generate predictions from active entities using miner outputs.

        Args:
            active_entities: Currently active entity names.
            markov_result: Output from TemporalMarkov miner.
            ngram_result: Output from SequenceNGram miner.
            lifecycle_result: Output from EntityLifecycle miner.

        Returns:
            PredictionResult with cascade predictions sorted by confidence.
        """
        from nima_core.precognition.predictors import PredictionResult

        if not active_entities:
            return PredictionResult(source="cascade")

        # Build lifecycle phase lookup for boosting
        # EntityLifecycle patterns have flat keys: "entity", "phase"
        lifecycle_phases: Dict[str, str] = {}
        for pat in (lifecycle_result.patterns if lifecycle_result else []):
            entity = pat.get("entity", "")
            phase = pat.get("phase", "active")
            if entity:
                lifecycle_phases[entity] = phase

        predictions: List[Dict[str, Any]] = []
        seen: set = set()

        # Build transition matrix from TemporalMarkov patterns
        # Markov patterns have flat keys: "source", "target", "probability"
        transition_matrix: Dict[str, Dict[str, float]] = defaultdict(dict)
        markov_obs: Dict[str, int] = {}
        for pat in (markov_result.patterns if markov_result else []):
            src = pat.get("source", "")
            dst = pat.get("target", "")
            prob = pat.get("probability", 0.0)
            if src and dst:
                transition_matrix[src][dst] = prob
                markov_obs[src] = pat.get("observation_count", 0)

        # Markov transition predictions
        for entity in active_entities:
            transitions = transition_matrix.get(entity, {})
            for target, prob in transitions.items():
                if prob <= 0.10:
                    continue
                pred_key = f"markov:{entity}->{target}"
                if pred_key in seen:
                    continue
                seen.add(pred_key)

                confidence = prob
                # Lifecycle boost for re-emerging targets
                if lifecycle_phases.get(target) == "re-emerging":
                    confidence = min(confidence * 1.3, 1.0)

                predictions.append({
                    "what": f"{target} will likely follow {entity} in upcoming activity",
                    "who": target,
                    "confidence": round(confidence, 4),
                    "prediction_type": "cascade",
                    "trigger_entities": [entity],
                    "source_pattern": f"markov:{entity}->{target}",
                    "explanation": (
                        f"Markov transition probability {prob:.2f} "
                        f"from {entity} to {target}"
                    ),
                })

        # N-gram prefix predictions
        # SequenceNGram patterns have flat keys: "ngram" (list), "n", "count", "confidence"
        # We need to check if any active entity is the second-to-last element
        for pat in (ngram_result.patterns if ngram_result else []):
            ngram = pat.get("ngram", [])
            ngram_confidence = pat.get("confidence", 0.0)
            if not ngram or len(ngram) < 2:
                continue

            # The prefix is all elements except the last; the last is the "following"
            prefix = ngram[:-1]
            following_entity = ngram[-1]

            # Check if any active entity is the last element of the prefix
            if prefix[-1] not in active_entities:
                continue

            trigger = prefix[-1]
            # The n-gram encodes a single transition, so prob ~= confidence
            prob = ngram_confidence

            pred_key = f"ngram:{trigger}->{following_entity}"
            if pred_key in seen:
                continue
            seen.add(pred_key)

            confidence = prob
            # Lifecycle boost
            if lifecycle_phases.get(following_entity) == "re-emerging":
                confidence = min(confidence * 1.3, 1.0)

            predictions.append({
                "what": f"{following_entity} is predicted after sequence ending with {trigger}",
                "who": following_entity,
                "confidence": round(confidence, 4),
                "prediction_type": "cascade",
                "trigger_entities": list(prefix),
                "source_pattern": f"ngram:{'|'.join(prefix)}->{following_entity}",
                "explanation": (
                    f"N-gram sequence {'->'.join(ngram[:-1])} predicts "
                    f"{following_entity} (count={pat.get('count', 0)}, "
                    f"confidence={ngram_confidence:.2f})"
                ),
            })

        # Sort by confidence descending
        predictions.sort(key=lambda p: p["confidence"], reverse=True)

        return PredictionResult(source="cascade", predictions=predictions)
