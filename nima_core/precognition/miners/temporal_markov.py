"""TemporalMarkov miner - Entity transition probabilities from session data.

Builds a first-order Markov chain over entity names within conversation sessions,
computes transition probabilities, and derives a stationary distribution via
power iteration.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List

from nima_core.precognition.miners import BaseMiner, MinerResult, group_into_sessions

logger = logging.getLogger(__name__)


class TemporalMarkov(BaseMiner):
    """Mine entity transition probabilities from session-grouped memory data."""

    def __init__(self, lookback_days: int = 30):
        self.lookback_days = lookback_days

    def check_readiness(self, conn: Any) -> bool:
        """Require >= 25 memories and >= 10 entities in the lookback window."""
        cutoff_ms = self._cutoff_ms()
        try:
            mem_row = conn.execute(
                "SELECT COUNT(*) FROM memory_nodes WHERE is_ghost = 0 AND timestamp >= ?",
                (cutoff_ms,),
            ).fetchone()
            memory_count = int(mem_row[0]) if mem_row else 0

            ent_row = conn.execute(
                """SELECT COUNT(DISTINCT e.id)
                   FROM entities e
                   JOIN memory_entities me ON me.entity_id = e.id
                   JOIN memory_nodes mn ON mn.id = me.memory_id
                   WHERE mn.is_ghost = 0 AND mn.timestamp >= ?""",
                (cutoff_ms,),
            ).fetchone()
            entity_count = int(ent_row[0]) if ent_row else 0

            return memory_count >= 25 and entity_count >= 10
        except Exception as exc:
            logger.warning("TemporalMarkov readiness check failed: %s", exc)
            return False

    def mine(self, conn: Any) -> MinerResult:
        """Build transition matrix from entity co-occurrences within sessions."""
        if not self.check_readiness(conn):
            return MinerResult(pattern_type="temporal_markov")

        cutoff_ms = self._cutoff_ms()

        try:
            rows = conn.execute(
                """SELECT mn.id, mn.timestamp, e.name
                   FROM memory_nodes mn
                   JOIN memory_entities me ON me.memory_id = mn.id
                   JOIN entities e ON e.id = me.entity_id
                   WHERE mn.is_ghost = 0 AND mn.timestamp >= ?
                   ORDER BY mn.timestamp ASC""",
                (cutoff_ms,),
            ).fetchall()
        except Exception as exc:
            logger.error("TemporalMarkov query failed: %s", exc)
            return MinerResult(pattern_type="temporal_markov")

        if not rows:
            return MinerResult(pattern_type="temporal_markov")

        # Group rows by memory_id to get entity lists per memory, preserving order
        memory_entities: Dict[int, Dict[str, Any]] = {}
        for mem_id, ts, ent_name in rows:
            if mem_id not in memory_entities:
                memory_entities[mem_id] = {"id": mem_id, "timestamp": ts, "entities": []}
            if ent_name not in memory_entities[mem_id]["entities"]:
                memory_entities[mem_id]["entities"].append(ent_name)

        # Build ordered list of (timestamp, entity_list) for session grouping
        mem_list = sorted(memory_entities.values(), key=lambda m: m["timestamp"])
        # Convert to tuples for group_into_sessions: (timestamp, entities)
        mem_tuples = [(m["timestamp"], m["entities"]) for m in mem_list]

        sessions = group_into_sessions(mem_tuples, gap_ms=7_200_000, timestamp_index=0)

        # Build transition matrix from entity sequences within sessions
        transitions: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        observation_counts: Dict[str, int] = defaultdict(int)

        for session in sessions:
            # Flatten entities across memories in session, deduplicate consecutive
            entity_sequence: List[str] = []
            for _ts, entities in session:
                for ent in entities:
                    if not entity_sequence or entity_sequence[-1] != ent:
                        entity_sequence.append(ent)

            # Count transitions
            for i in range(len(entity_sequence) - 1):
                src = entity_sequence[i]
                dst = entity_sequence[i + 1]
                transitions[src][dst] += 1
                observation_counts[src] += 1

        # Normalize rows to probabilities
        transition_probs: Dict[str, Dict[str, float]] = {}
        for src, dsts in transitions.items():
            total = sum(dsts.values())
            if total > 0:
                transition_probs[src] = {
                    dst: count / total for dst, count in dsts.items()
                }

        # Compute stationary distribution via power iteration
        all_entities = sorted(set(list(transitions.keys()) + [
            dst for dsts in transitions.values() for dst in dsts
        ]))
        stationary = self._power_iteration(transition_probs, all_entities, iterations=10)

        # Build pattern list with confidence
        patterns: List[Dict[str, Any]] = []
        for src, dsts in transition_probs.items():
            obs = observation_counts[src]
            confidence = min(obs / 10.0, 1.0)
            for dst, prob in dsts.items():
                patterns.append({
                    "source": src,
                    "target": dst,
                    "probability": round(prob, 4),
                    "observation_count": obs,
                    "confidence": round(confidence, 4),
                })

        # Store sessions in metadata for SequenceNGram reuse
        metadata = {
            "stationary_distribution": stationary,
            "entity_count": len(all_entities),
            "session_count": len(sessions),
            "sessions": sessions,
        }

        logger.info(
            "TemporalMarkov mined %d transitions across %d entities in %d sessions",
            len(patterns),
            len(all_entities),
            len(sessions),
        )

        return MinerResult(
            pattern_type="temporal_markov",
            patterns=patterns,
            metadata=metadata,
        )

    def _power_iteration(
        self,
        transition_probs: Dict[str, Dict[str, float]],
        entities: List[str],
        iterations: int = 10,
    ) -> Dict[str, float]:
        """Compute stationary distribution via power iteration."""
        if not entities:
            return {}

        n = len(entities)
        idx = {e: i for i, e in enumerate(entities)}

        # Initialize uniform distribution
        dist = [1.0 / n] * n

        for _ in range(iterations):
            new_dist = [0.0] * n
            for src, dsts in transition_probs.items():
                src_i = idx.get(src)
                if src_i is None:
                    continue
                for dst, prob in dsts.items():
                    dst_i = idx.get(dst)
                    if dst_i is None:
                        continue
                    new_dist[dst_i] += dist[src_i] * prob

            # Normalize to handle dangling nodes
            total = sum(new_dist)
            if total > 0:
                dist = [v / total for v in new_dist]
            else:
                break

        return {entities[i]: round(dist[i], 6) for i in range(n) if dist[i] > 1e-8}

    def _cutoff_ms(self) -> int:
        """Compute the lookback cutoff in epoch milliseconds."""
        return int(
            (datetime.now() - timedelta(days=self.lookback_days)).timestamp() * 1000
        )
