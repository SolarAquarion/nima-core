"""
Hebbian Learning Rate Tuning System
====================================

Adaptive learning rate system for affective response patterns.
Automatically tunes learning rates based on:
- Time since last interaction (recency weighting)
- Pattern confidence (how many times seen)
- Outcome volatility (success rate variance)
- Context relevance (topic similarity)

Usage:
    from nima_core.cognition.hebbian_tuner import HebbianTuner

    tuner = HebbianTuner()
    learning_rate = tuner.calculate_rate(
        pattern_key="SEEKING-0.8-to-CARE-0.6-bugs",
        outcome="positive",
        context_similarity=0.85
    )

Author: NIMA Core Team
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from nima_core.storage.unified_db import get_unified_conn


@dataclass
class LearningRateConfig:
    """Configuration for learning rate calculation."""

    base_rate: float = 0.05
    min_rate: float = 0.01
    max_rate: float = 0.5
    recency_decay: float = 0.95  # Decay per day
    confidence_threshold: int = 10  # Min occurrences for stable rate
    volatility_penalty: float = 0.3  # Reduce rate if volatile
    context_boost: float = 1.5  # Boost for high context similarity


class HebbianTuner:
    """
    Adaptive learning rate tuner for Hebbian affective learning.

    Adjusts learning rates dynamically based on:
    - Pattern maturity (how many times seen)
    - Recent performance (success rate trend)
    - Context relevance (similarity to current context)
    - Volatility (how consistent outcomes are)
    """

    def __init__(self, config: Optional[LearningRateConfig] = None):
        """
        Initialize the tuner with configuration.

        Args:
            config: Learning rate configuration (uses defaults if None)
        """
        self.config = config or LearningRateConfig()

    def calculate_rate(
        self,
        pattern_key: str,
        outcome: str,
        context_similarity: float = 1.0,
        conn: Optional[Any] = None,
    ) -> float:
        """
        Calculate the optimal learning rate for a pattern update.

        Args:
            pattern_key: The pattern being learned (e.g., "SEEKING-0.8-to-CARE-0.6-bugs")
            outcome: "positive", "negative", or "neutral"
            context_similarity: How similar current context is (0-1)
            conn: Database connection (optional, creates new if None)

        Returns:
            Learning rate between min_rate and max_rate
        """
        should_close = False
        if conn is None:
            conn = get_unified_conn()
            should_close = True

        try:
            # Get pattern statistics
            stats = self._get_pattern_stats(conn, pattern_key)

            # Start with base rate
            rate = self.config.base_rate

            # Factor 1: Pattern maturity (reduce rate for well-established patterns)
            maturity_factor = self._calculate_maturity_factor(stats.occurrence_count)
            rate *= maturity_factor

            # Factor 2: Recency decay (increase rate if not seen recently)
            recency_factor = self._calculate_recency_factor(stats.days_since_last)
            rate *= recency_factor

            # Factor 3: Volatility penalty (reduce rate if outcomes are inconsistent)
            volatility_factor = self._calculate_volatility_factor(
                stats.success_rate_variance
            )
            rate *= volatility_factor

            # Factor 4: Context relevance boost
            if context_similarity > 0.8:
                rate *= self.config.context_boost

            # Factor 5: Outcome type (negative outcomes learn faster to avoid repeats)
            if outcome == "negative":
                rate *= 1.3  # Learn faster from mistakes
            elif outcome == "positive":
                rate *= 1.0  # Normal learning
            else:
                rate *= 0.7  # Learn slower from neutral outcomes

            # Clamp to bounds
            rate = max(self.config.min_rate, min(self.config.max_rate, rate))

            return rate

        finally:
            if should_close and conn:
                conn.close()

    def get_pattern_insights(self, pattern_key: str) -> Dict[str, Any]:
        """
        Get detailed insights about a pattern's learning state.

        Args:
            pattern_key: The pattern to analyze

        Returns:
            Dict with maturity, volatility, recency, and recommended rate
        """
        conn = get_unified_conn()
        try:
            stats = self._get_pattern_stats(conn, pattern_key)
            current_rate = self.calculate_rate(pattern_key, "neutral", 1.0, conn)

            return {
                "pattern_key": pattern_key,
                "maturity_level": self._get_maturity_level(stats.occurrence_count),
                "is_stable": stats.occurrence_count >= self.config.confidence_threshold,
                "success_rate_trend": stats.success_rate_trend,
                "volatility": "high" if stats.success_rate_variance > 0.3 else "low",
                "days_since_last": stats.days_since_last,
                "recommended_rate": round(current_rate, 4),
                "confidence": min(
                    1.0, stats.occurrence_count / self.config.confidence_threshold
                ),
            }
        finally:
            conn.close()

    def tune_all_patterns(self) -> Dict[str, Any]:
        """
        Analyze all patterns and return tuning recommendations.

        Returns:
            Dict with statistics and recommendations
        """
        conn = get_unified_conn()
        try:
            rows = conn.execute(
                """SELECT pattern_key, occurrence_count, positive_count, 
                          total_engagement, first_seen, last_seen
                   FROM response_patterns
                   ORDER BY occurrence_count DESC"""
            ).fetchall()

            total = len(rows)
            mature = sum(1 for r in rows if r[1] >= self.config.confidence_threshold)
            volatile = 0
            stale = 0

            recommendations = []

            for row in rows:
                pattern_key, count, positive, total_eng, first, last = row

                # Check volatility
                if count > 5:
                    success_rate = positive / count if count > 0 else 0
                    # Simple volatility check: success rate far from 0.5
                    if abs(success_rate - 0.5) < 0.2:
                        volatile += 1

                # Check staleness (not seen in 30 days)
                if last:
                    from datetime import datetime

                    last_dt = datetime.fromtimestamp(last)
                    days_since = (datetime.now() - last_dt).days
                    if days_since > 30:
                        stale += 1
                        recommendations.append(
                            {
                                "pattern": pattern_key,
                                "issue": "stale",
                                "days_inactive": days_since,
                                "action": "Consider pruning or refreshing",
                            }
                        )

            return {
                "total_patterns": total,
                "mature_patterns": mature,
                "volatile_patterns": volatile,
                "stale_patterns": stale,
                "mature_percentage": round(mature / max(1, total) * 100, 1),
                "recommendations": recommendations[:10],  # Top 10
            }
        finally:
            conn.close()

    # -------------------------------------------------------------------------
    # Internal helpers
    # -------------------------------------------------------------------------

    @dataclass
    class _PatternStats:
        occurrence_count: int
        success_rate: float
        success_rate_variance: float
        success_rate_trend: str
        days_since_last: int

    def _get_pattern_stats(self, conn: Any, pattern_key: str) -> _PatternStats:
        """Fetch pattern statistics from database."""
        row = conn.execute(
            """SELECT occurrence_count, positive_count, total_engagement,
                      last_seen, first_seen
               FROM response_patterns WHERE pattern_key = ?""",
            (pattern_key,),
        ).fetchone()

        if not row:
            # New pattern - default stats
            return self._PatternStats(
                occurrence_count=0,
                success_rate=0.5,
                success_rate_variance=0.5,
                success_rate_trend="unknown",
                days_since_last=999,
            )

        count, positive, total_eng, last_seen, first_seen = row

        # Calculate success rate
        success_rate = positive / count if count > 0 else 0.5

        # Calculate days since last seen
        days_since_last = 999
        if last_seen:
            last_dt = datetime.fromtimestamp(last_seen)
            days_since_last = (datetime.now() - last_dt).days

        # Estimate variance (simplified - assumes binary outcomes)
        # For binomial distribution: variance = p(1-p)
        variance = success_rate * (1 - success_rate)

        # Determine trend (simplified)
        if count >= self.config.confidence_threshold:
            if success_rate > 0.7:
                trend = "improving"
            elif success_rate < 0.3:
                trend = "declining"
            else:
                trend = "stable"
        else:
            trend = "insufficient_data"

        return self._PatternStats(
            occurrence_count=count,
            success_rate=success_rate,
            success_rate_variance=variance,
            success_rate_trend=trend,
            days_since_last=days_since_last,
        )

    def _calculate_maturity_factor(self, occurrence_count: int) -> float:
        """
        Calculate maturity factor - well-established patterns learn slower.

        New patterns: 1.5x rate (exploration)
        Mature patterns: 0.5x rate (exploitation)
        """
        if occurrence_count < 5:
            return 1.5  # Explore new patterns
        elif occurrence_count < self.config.confidence_threshold:
            return 1.0  # Normal learning
        else:
            # Decay rate for mature patterns
            maturity = min(
                occurrence_count / (self.config.confidence_threshold * 2), 1.0
            )
            return 1.0 - (maturity * 0.5)  # Down to 0.5x

    def _calculate_recency_factor(self, days_since_last: int) -> float:
        """
        Calculate recency factor - forgotten patterns get boost.
        """
        if days_since_last < 1:
            return 1.0

        # Exponential decay of learning rate for recent patterns
        factor = 1.0 / (self.config.recency_decay**days_since_last)
        return min(2.0, factor)  # Cap at 2x boost

    def _calculate_volatility_factor(self, variance: float) -> float:
        """
        Calculate volatility penalty - inconsistent outcomes reduce rate.
        """
        if variance > 0.25:  # High variance (near 0.5 success rate)
            return 1.0 - self.config.volatility_penalty
        return 1.0

    def _get_maturity_level(self, occurrence_count: int) -> str:
        """Get human-readable maturity level."""
        if occurrence_count < 5:
            return "new"
        elif occurrence_count < self.config.confidence_threshold:
            return "developing"
        elif occurrence_count < self.config.confidence_threshold * 3:
            return "mature"
        else:
            return "well_established"


class ProductionLearningRateProvider:
    """
    Production-ready learning rate provider with caching and monitoring.

    This class wraps HebbianTuner with:
    - LRU cache for frequently accessed patterns
    - Metrics collection for monitoring
    - Fallback rates for unknown patterns
    """

    def __init__(self, cache_size: int = 1000):
        """
        Initialize the provider.

        Args:
            cache_size: Number of patterns to cache
        """
        self.tuner = HebbianTuner()
        self._cache: Dict[str, Tuple[float, datetime]] = {}
        self._cache_size = cache_size
        self._cache_hits = 0
        self._cache_misses = 0
        self._fallback_count = 0

    def get_rate(
        self,
        pattern_key: str,
        outcome: str,
        context_similarity: float = 1.0,
    ) -> float:
        """
        Get learning rate with caching.

        Args:
            pattern_key: The pattern to look up
            outcome: "positive", "negative", or "neutral"
            context_similarity: Context similarity (0-1)

        Returns:
            Learning rate
        """
        cache_key = f"{pattern_key}:{outcome}:{context_similarity:.2f}"
        now = datetime.now()

        # Check cache (invalidate after 5 minutes)
        if cache_key in self._cache:
            rate, cached_at = self._cache[cache_key]
            if (now - cached_at).seconds < 300:
                self._cache_hits += 1
                return rate

        self._cache_misses += 1

        # Calculate new rate
        try:
            rate = self.tuner.calculate_rate(pattern_key, outcome, context_similarity)
        except Exception:
            # Fallback to base rate on error
            rate = self.tuner.config.base_rate
            self._fallback_count += 1

        # Update cache
        self._cache[cache_key] = (rate, now)
        self._cleanup_cache()

        return rate

    def get_stats(self) -> Dict[str, Any]:
        """Get cache and operation statistics."""
        total = self._cache_hits + self._cache_misses
        hit_rate = self._cache_hits / max(1, total)

        return {
            "cache_size": len(self._cache),
            "cache_hits": self._cache_hits,
            "cache_misses": self._cache_misses,
            "hit_rate": round(hit_rate, 3),
            "fallback_count": self._fallback_count,
        }

    def invalidate_cache(self) -> None:
        """Clear the cache."""
        self._cache.clear()

    def _cleanup_cache(self) -> None:
        """Remove old entries if cache is too large."""
        if len(self._cache) > self._cache_size:
            # Remove oldest 20%
            sorted_items = sorted(self._cache.items(), key=lambda x: x[1][1])
            to_remove = int(len(sorted_items) * 0.2)
            for key, _ in sorted_items[:to_remove]:
                del self._cache[key]


# Convenience function for unified_db.py integration
def get_tuned_learning_rate(
    pattern_key: str,
    outcome: str,
    context_similarity: float = 1.0,
) -> float:
    """
    Get the tuned learning rate for a pattern update.

    This is a convenience function that can be called from unified_db.py
    to get context-aware learning rates.

    Args:
        pattern_key: Pattern identifier
        outcome: Outcome type ("positive", "negative", "neutral")
        context_similarity: How similar the context is (0-1)

    Returns:
        Learning rate between 0.01 and 0.5
    """
    provider = ProductionLearningRateProvider()
    return provider.get_rate(pattern_key, outcome, context_similarity)
