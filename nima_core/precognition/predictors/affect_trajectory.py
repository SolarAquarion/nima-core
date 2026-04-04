"""AffectTrajectory - Emotional trajectory predictions.

Consumes AffectDynamics miner output to predict emotional state transitions
for active entities.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any, Dict, List

from nima_core.precognition.miners import MinerResult

logger = logging.getLogger(__name__)


class AffectTrajectory:
    """Predict emotional trajectory from affect dynamics patterns."""

    def predict(
        self,
        affect_result: MinerResult,
        current_entities: List[str],
    ) -> Any:
        """Generate affect trajectory predictions.

        Args:
            affect_result: Output from AffectDynamics miner.
            current_entities: Currently active entity names.

        Returns:
            PredictionResult with affect trajectory predictions.
        """
        from nima_core.precognition.predictors import PredictionResult

        if not affect_result or not affect_result.patterns:
            return PredictionResult(source="affect")

        if not current_entities:
            return PredictionResult(source="affect")

        # Reconstruct lookup structures from flat patterns
        # AffectDynamics patterns have "type": "entity_signature" or "affect_transition"
        entity_signatures: Dict[str, Dict[str, Any]] = {}
        # affect_transitions keyed by "(from_affect, entity)" -> {to_affect: probability}
        affect_transitions: Dict[str, Dict[str, float]] = defaultdict(dict)

        for pat in affect_result.patterns:
            pat_type = pat.get("type", "")
            if pat_type == "entity_signature":
                entity = pat.get("entity", "")
                if entity:
                    entity_signatures[entity] = pat
            elif pat_type == "affect_transition":
                from_affect = pat.get("from_affect", "")
                entity = pat.get("entity", "")
                to_affect = pat.get("to_affect", "")
                prob = pat.get("probability", 0.0)
                if from_affect and entity and to_affect:
                    trans_key = f"{from_affect}:{entity}"
                    affect_transitions[trans_key][to_affect] = prob

        # Read emotional momentum from metadata (key: "emotional_momentum")
        metadata = affect_result.metadata or {}
        current_momentum = metadata.get("emotional_momentum", 0.0)

        if not affect_transitions:
            return PredictionResult(source="affect")

        predictions: List[Dict[str, Any]] = []
        seen: set = set()

        for entity in current_entities:
            sig = entity_signatures.get(entity, {})
            dominant_affect = sig.get("dominant_affect")
            if not dominant_affect:
                continue

            # Look up transition probabilities for (dominant_affect, entity)
            trans_key = f"{dominant_affect}:{entity}"
            transitions = affect_transitions.get(trans_key, {})

            # Also try affect-only key via scanning transitions for this entity
            if not transitions:
                for key, trans in affect_transitions.items():
                    if key.endswith(f":{entity}"):
                        transitions.update(trans)

            if not transitions:
                continue

            # Find most likely next affect state
            for next_affect, prob in sorted(
                transitions.items(), key=lambda x: x[1], reverse=True
            ):
                if prob < 0.1:
                    continue

                pred_key = f"affect:{entity}:{dominant_affect}->{next_affect}"
                if pred_key in seen:
                    continue
                seen.add(pred_key)

                # Momentum adjustment: boost confidence if momentum aligns
                confidence = prob
                next_upper = next_affect.upper() if isinstance(next_affect, str) else ""
                if current_momentum > 0.3 and next_upper in ("SEEKING", "PLAY", "CARE"):
                    confidence = min(confidence * 1.15, 1.0)
                elif current_momentum < -0.3 and next_upper in ("FEAR", "PANIC", "RAGE"):
                    confidence = min(confidence * 1.15, 1.0)

                predictions.append({
                    "what": (
                        f"Emotional state for {entity} may shift from "
                        f"{dominant_affect} to {next_affect}"
                    ),
                    "who": entity,
                    "confidence": round(confidence, 4),
                    "prediction_type": "affect",
                    "trigger_entities": [entity],
                    "source_pattern": f"affect:{dominant_affect}->{next_affect}",
                    "explanation": (
                        f"Affect transition {dominant_affect}->{next_affect} "
                        f"with probability {prob:.2f} "
                        f"(momentum: {current_momentum:.2f})"
                    ),
                })

        predictions.sort(key=lambda p: p["confidence"], reverse=True)

        return PredictionResult(source="affect", predictions=predictions)
