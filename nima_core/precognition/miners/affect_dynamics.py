"""AffectDynamics miner - Emotional pattern extraction from affective memory tags.

Computes per-entity affect signatures, affect transition matrices, and emotional
momentum using the 7D Panksepp affect space (SEEKING, RAGE, FEAR, LUST, CARE,
PANIC, PLAY).
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from nima_core.precognition.miners import BaseMiner, MinerResult

logger = logging.getLogger(__name__)

# Panksepp affect dimensions
AFFECT_DIMS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]

# Valence text-to-numeric mapping
VALENCE_MAP = {"positive": 1.0, "neutral": 0.0, "negative": -1.0}


class AffectDynamics(BaseMiner):
    """Mine emotional patterns from memory affective tags."""

    def __init__(self, lookback_days: int = 30, ema_alpha: float = 0.1):
        self.lookback_days = lookback_days
        self.ema_alpha = ema_alpha

    def check_readiness(self, conn: Any) -> bool:
        """Require > 50% affective tag coverage on recent (30-day) memories."""
        cutoff_ms = self._cutoff_ms()
        try:
            mem_row = conn.execute(
                "SELECT COUNT(*) FROM memory_nodes WHERE is_ghost = 0 AND timestamp >= ?",
                (cutoff_ms,),
            ).fetchone()
            total_memories = int(mem_row[0]) if mem_row else 0
            if total_memories == 0:
                return False

            tag_row = conn.execute(
                """SELECT COUNT(*)
                   FROM memory_affective_tags mat
                   JOIN memory_nodes mn ON mn.id = mat.memory_id
                   WHERE mn.is_ghost = 0 AND mn.timestamp >= ?""",
                (cutoff_ms,),
            ).fetchone()
            tagged_count = int(tag_row[0]) if tag_row else 0

            coverage = tagged_count / total_memories
            return coverage > 0.5
        except Exception as exc:
            logger.warning("AffectDynamics readiness check failed: %s", exc)
            return False

    def mine(self, conn: Any) -> MinerResult:
        """Extract affect signatures, transition matrices, and emotional momentum."""
        if not self.check_readiness(conn):
            return MinerResult(pattern_type="affect_dynamics")

        cutoff_ms = self._cutoff_ms()

        try:
            rows = conn.execute(
                """SELECT mat.affect_vector, mat.dominant_affect, mat.valence,
                          mn.timestamp, e.name
                   FROM memory_affective_tags mat
                   JOIN memory_nodes mn ON mn.id = mat.memory_id
                   JOIN memory_entities me ON me.memory_id = mn.id
                   JOIN entities e ON e.id = me.entity_id
                   WHERE mn.is_ghost = 0 AND mn.timestamp >= ?
                   ORDER BY mn.timestamp ASC""",
                (cutoff_ms,),
            ).fetchall()
        except Exception as exc:
            logger.error("AffectDynamics query failed: %s", exc)
            return MinerResult(pattern_type="affect_dynamics")

        if not rows:
            return MinerResult(pattern_type="affect_dynamics")

        # Parse rows and build per-entity data
        entity_vectors: Dict[str, List[List[float]]] = defaultdict(list)
        entity_valences: Dict[str, List[float]] = defaultdict(list)
        # Track (dominant_affect, entity) -> next dominant_affect transitions
        affect_transitions: Dict[Tuple[str, str], Counter[str]] = defaultdict(Counter)

        # For transition tracking: last dominant affect per entity
        last_affect_per_entity: Dict[str, str] = {}

        # For global momentum: ordered valence values
        ordered_valences: List[float] = []

        for affect_vec_text, dominant_affect, valence_text, ts, ent_name in rows:
            # Parse affect_vector (JSON string -> 7D float array)
            try:
                affect_vec = json.loads(affect_vec_text)
                if not isinstance(affect_vec, list) or len(affect_vec) != 7:
                    continue
                affect_vec = [float(v) for v in affect_vec]
            except (json.JSONDecodeError, TypeError, ValueError):
                continue

            # Parse valence (text -> numeric)
            valence_num = VALENCE_MAP.get(
                str(valence_text).lower().strip() if valence_text else "neutral",
                0.0,
            )

            entity_vectors[ent_name].append(affect_vec)
            entity_valences[ent_name].append(valence_num)
            ordered_valences.append(valence_num)

            # Track affect transitions per entity
            if dominant_affect:
                if ent_name in last_affect_per_entity:
                    prev = last_affect_per_entity[ent_name]
                    affect_transitions[(prev, ent_name)][dominant_affect] += 1
                last_affect_per_entity[ent_name] = dominant_affect

        # Compute per-entity affect signatures (mean, std across 7D)
        entity_signatures: List[Dict[str, Any]] = []
        for ent_name, vectors in entity_vectors.items():
            if not vectors:
                continue
            n = len(vectors)
            mean_vec = [0.0] * 7
            for vec in vectors:
                for i in range(7):
                    mean_vec[i] += vec[i]
            mean_vec = [v / n for v in mean_vec]

            std_vec = [0.0] * 7
            if n > 1:
                for vec in vectors:
                    for i in range(7):
                        std_vec[i] += (vec[i] - mean_vec[i]) ** 2
                std_vec = [(v / (n - 1)) ** 0.5 for v in std_vec]

            # Determine dominant affect from mean vector
            dominant_idx = max(range(7), key=lambda i: mean_vec[i])
            dominant = AFFECT_DIMS[dominant_idx]

            entity_signatures.append({
                "entity": ent_name,
                "mean": [round(v, 4) for v in mean_vec],
                "std": [round(v, 4) for v in std_vec],
                "dominant_affect": dominant,
                "observation_count": n,
            })

        # Build affect transition patterns
        transition_patterns: List[Dict[str, Any]] = []
        for (prev_affect, ent_name), counter in affect_transitions.items():
            total = sum(counter.values())
            if total < 2:
                continue
            for next_affect, count in counter.most_common(5):
                transition_patterns.append({
                    "from_affect": prev_affect,
                    "entity": ent_name,
                    "to_affect": next_affect,
                    "probability": round(count / total, 4),
                    "count": count,
                })

        # Compute emotional momentum via EMA on valence
        momentum = 0.0
        if ordered_valences:
            momentum = ordered_valences[0]
            for v in ordered_valences[1:]:
                momentum = self.ema_alpha * v + (1.0 - self.ema_alpha) * momentum

        # Combine into patterns list
        patterns: List[Dict[str, Any]] = []
        for sig in entity_signatures:
            patterns.append({
                "type": "entity_signature",
                **sig,
                "confidence": round(min(sig["observation_count"] / 10.0, 1.0), 4),
            })
        for trans in transition_patterns:
            patterns.append({
                "type": "affect_transition",
                **trans,
                "confidence": round(min(trans["count"] / 5.0, 1.0), 4),
            })

        logger.info(
            "AffectDynamics mined %d entity signatures, %d transitions, momentum=%.3f",
            len(entity_signatures),
            len(transition_patterns),
            momentum,
        )

        return MinerResult(
            pattern_type="affect_dynamics",
            patterns=patterns,
            metadata={
                "entity_signature_count": len(entity_signatures),
                "transition_count": len(transition_patterns),
                "emotional_momentum": round(momentum, 4),
                "total_observations": len(ordered_valences),
            },
        )

    def _cutoff_ms(self) -> int:
        """Compute the lookback cutoff in epoch milliseconds."""
        return int(
            (datetime.now() - timedelta(days=self.lookback_days)).timestamp() * 1000
        )
