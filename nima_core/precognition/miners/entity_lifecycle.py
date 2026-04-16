"""EntityLifecycle miner - Phase detection via Population Stability Index (PSI).

Classifies entities into lifecycle phases (emerging, re-emerging, declining,
dormant, active) based on weekly mention distribution shifts over a 12-week window.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List

from nima_core.config import ENTITY_LIFECYCLE_MIN_COUNT
from nima_core.precognition.miners import BaseMiner, MinerResult

logger = logging.getLogger(__name__)

# Smoothing constant to avoid division by zero in PSI calculation
_PSI_EPSILON = 1e-6


class EntityLifecycle(BaseMiner):
    """Detect entity lifecycle phases via weekly mention distribution analysis."""

    def __init__(self, window_weeks: int = 12):
        self.window_weeks = window_weeks

    def check_readiness(self, conn: Any) -> bool:
        """Require ENTITY_LIFECYCLE_MIN_COUNT entities and >= 12 weeks of timestamp data.

        Returns False (no-op) when ENTITY_LIFECYCLE_MIN_COUNT is None (default).
        """
        if ENTITY_LIFECYCLE_MIN_COUNT is None:
            return False
        try:
            ent_row = conn.execute("SELECT COUNT(*) FROM entities").fetchone()
            entity_count = int(ent_row[0]) if ent_row else 0
            if entity_count < ENTITY_LIFECYCLE_MIN_COUNT:
                return False

            # Check if we have at least 12 weeks of data span
            span_row = conn.execute(
                """SELECT MIN(mn.timestamp), MAX(mn.timestamp)
                   FROM memory_nodes mn
                   WHERE mn.is_ghost = 0 AND mn.timestamp IS NOT NULL"""
            ).fetchone()
            if not span_row or span_row[0] is None or span_row[1] is None:
                return False

            span_ms = span_row[1] - span_row[0]
            required_span_ms = self.window_weeks * 7 * 24 * 3600 * 1000
            return span_ms >= required_span_ms
        except Exception as exc:
            logger.warning("EntityLifecycle readiness check failed: %s", exc)
            return False

    def mine(self, conn: Any) -> MinerResult:
        """Compute PSI and classify entity lifecycle phases."""
        if not self.check_readiness(conn):
            return MinerResult(pattern_type="entity_lifecycle")

        now = datetime.now()
        window_start_ms = int(
            (now - timedelta(weeks=self.window_weeks)).timestamp() * 1000
        )
        now_ms = int(now.timestamp() * 1000)

        try:
            rows = conn.execute(
                """SELECT e.id, e.name, e.first_seen, mn.timestamp
                   FROM entities e
                   JOIN memory_entities me ON me.entity_id = e.id
                   JOIN memory_nodes mn ON mn.id = me.memory_id
                   WHERE mn.is_ghost = 0 AND mn.timestamp >= ?
                   ORDER BY e.id, mn.timestamp ASC""",
                (window_start_ms,),
            ).fetchall()
        except Exception as exc:
            logger.error("EntityLifecycle query failed: %s", exc)
            return MinerResult(pattern_type="entity_lifecycle")

        if not rows:
            return MinerResult(pattern_type="entity_lifecycle")

        # Group mentions by entity, bucketed into weeks
        week_ms = 7 * 24 * 3600 * 1000
        entity_weekly: Dict[str, Dict[str, Any]] = {}

        for ent_id, ent_name, first_seen, ts in rows:
            if ent_name not in entity_weekly:
                entity_weekly[ent_name] = {
                    "first_seen": first_seen,
                    "weeks": defaultdict(int),
                }
            week_idx = min(
                self.window_weeks - 1,
                max(0, int((ts - window_start_ms) / week_ms)),
            )
            entity_weekly[ent_name]["weeks"][week_idx] += 1

        # Compute PSI and classify phases
        patterns: List[Dict[str, Any]] = []
        split = max(1, int(self.window_weeks * 2 // 3))
        baseline_weeks = range(0, split)
        recent_weeks = range(split, self.window_weeks)

        for ent_name, data in entity_weekly.items():
            weeks = data["weeks"]
            first_seen = data["first_seen"]

            baseline_counts = [weeks.get(w, 0) for w in baseline_weeks]
            recent_counts = [weeks.get(w, 0) for w in recent_weeks]

            baseline_mean = sum(baseline_counts) / len(baseline_counts) if baseline_counts else 0
            recent_mean = sum(recent_counts) / len(recent_counts) if recent_counts else 0

            psi = self._compute_psi(baseline_counts, recent_counts)
            phase = self._detect_phase(
                psi, baseline_mean, recent_mean, first_seen, now_ms
            )

            total_mentions = sum(weeks.values())
            confidence = min(total_mentions / 20.0, 1.0)

            patterns.append({
                "entity": ent_name,
                "phase": phase,
                "psi": round(psi, 4),
                "baseline_mean": round(baseline_mean, 2),
                "recent_mean": round(recent_mean, 2),
                "total_mentions": total_mentions,
                "confidence": round(confidence, 4),
            })

        # Sort by PSI descending (most shifted entities first)
        patterns.sort(key=lambda p: p["psi"], reverse=True)

        logger.info(
            "EntityLifecycle mined %d entity phases", len(patterns)
        )

        return MinerResult(
            pattern_type="entity_lifecycle",
            patterns=patterns,
            metadata={
                "entity_count": len(entity_weekly),
                "window_weeks": self.window_weeks,
            },
        )

    def _compute_psi(
        self,
        baseline_counts: List[int],
        recent_counts: List[int],
    ) -> float:
        """Compute Population Stability Index between two distributions.

        PSI = sum((actual_i - expected_i) * ln(actual_i / expected_i))
        where actual_i and expected_i are proportions per bin.
        """
        baseline_total = sum(baseline_counts) or 1
        recent_total = sum(recent_counts) or 1

        # We compare per-bin proportions; use max bin count across both periods
        n_bins = max(len(baseline_counts), len(recent_counts))
        if n_bins == 0:
            return 0.0

        # Pad to same length
        b = list(baseline_counts) + [0] * (n_bins - len(baseline_counts))
        r = list(recent_counts) + [0] * (n_bins - len(recent_counts))

        psi = 0.0
        for i in range(n_bins):
            expected = (b[i] / baseline_total) + _PSI_EPSILON
            actual = (r[i] / recent_total) + _PSI_EPSILON
            psi += (actual - expected) * math.log(actual / expected)

        return max(psi, 0.0)

    def _detect_phase(
        self,
        psi: float,
        baseline_mean: float,
        recent_mean: float,
        first_seen: Any,
        now_ms: int,
    ) -> str:
        """Classify entity lifecycle phase."""
        # Emerging: first seen < 14 days ago
        if first_seen is not None:
            try:
                first_seen_val = int(first_seen)
                fourteen_days_ms = 14 * 24 * 3600 * 1000
                if now_ms - first_seen_val < fourteen_days_ms:
                    return "emerging"
            except (ValueError, TypeError):
                pass

        # Re-emerging: significant shift upward
        if psi > 0.25 and recent_mean > baseline_mean:
            return "re-emerging"

        # Declining: significant shift downward
        if psi > 0.25 and recent_mean < baseline_mean:
            return "declining"

        # Dormant: very low recent activity
        if recent_mean < 1.0:
            return "dormant"

        return "active"
