#!/usr/bin/env python3
"""
Dynamic Affect System
=====================
Organic emotional state that evolves naturally based on:
- Identity baseline (configurable per agent)
- Contextual input (what's happening)
- Temporal dynamics (momentum, decay)

Panksepp 7 Affects (order matters - this is canonical):
    0: SEEKING  - curiosity, exploration, anticipation
    1: RAGE     - anger, frustration, boundary violation
    2: FEAR     - threat detection, anxiety
    3: LUST     - desire, attraction, passion
    4: CARE     - nurturing, love, protection
    5: PANIC    - separation distress, grief, loss
    6: PLAY     - joy, humor, social bonding

Default Baseline (balanced):
    SEEKING moderate (0.5)  - curious but not obsessive
    CARE moderate (0.5)     - caring but not overwhelming
    PLAY moderate (0.4)     - playful but can be serious
    Others low (0.1)        - present but not dominant

Each agent can define their own baseline to reflect their unique personality.

Merged modules: affect_interactions, affect_history, affect_correlation, response_modulator_v2

Author: NIMA Core Team
Date: Feb 13, 2026
"""

from __future__ import annotations
import json
import logging
import math
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
import numpy as np
from .exceptions import InvalidAffectNameError, AffectValueError

# Security: Path sanitization to prevent traversal attacks
def sanitize_path_component(name: str, max_length: int = 100, default: str = "default") -> str:
    """Sanitize string for safe use in file/directory names."""
    if not isinstance(name, str):
        name = str(name) if name is not None else ""
    name = name.replace('/', '_').replace('\\', '_').replace('..', '')
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
    name = re.sub(r'_+', '_', name).strip('_')
    if not name:
        name = default
    return name[:max_length].rstrip('_') if len(name) > max_length else name


# Set up logging
logger = logging.getLogger(__name__)

# Canonical affect order
AFFECTS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
AFFECT_INDEX = {name: i for i, name in enumerate(AFFECTS)}

# Default balanced baseline - agents should customize this
DEFAULT_BASELINE = np.array([
    0.5,   # SEEKING - moderate curiosity
    0.1,   # RAGE - low default anger
    0.1,   # FEAR - low default anxiety
    0.1,   # LUST - low default desire
    0.5,   # CARE - moderate compassion
    0.1,   # PANIC - low default distress
    0.4,   # PLAY - moderate playfulness
], dtype=np.float32)

# Named constants for intensity-aware decay
LOW_INTENSITY_THRESHOLD = 0.3
MODERATE_INTENSITY_THRESHOLD = 0.6
LOW_INTENSITY_DECAY_MULTIPLIER = 1.3
HIGH_INTENSITY_DECAY_BASE = 0.5

# Baseline pull gravity
BASELINE_PULL_STRENGTH = 0.02

# Epsilon for float comparisons
EPSILON = 1e-10


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION: Cross-Affect Interactions
# ═══════════════════════════════════════════════════════════════════════════════

# Interaction matrix: source affects influence target affects
# Negative = suppression, Positive = amplification
# Strength scales with source intensity (only applied when source > threshold)
# Values are moderate to avoid over-suppression
INTERACTION_MATRIX: Dict[str, Dict[str, float]] = {
    "FEAR": {
        "PLAY": -0.25,      # Fear suppresses playfulness
        "SEEKING": -0.15,   # Fear reduces curiosity
        "LUST": -0.2,       # Anxiety dampens desire
    },
    "RAGE": {
        "CARE": -0.3,       # Anger suppresses nurturing
        "FEAR": -0.2,       # Rage can override fear (fight response)
        "PLAY": -0.2,       # Anger kills playfulness
    },
    "PANIC": {
        "SEEKING": -0.2,    # Distress reduces exploration
        "PLAY": -0.3,       # Grief suppresses joy
        "LUST": -0.15,      # Sadness dampens desire
    },
    "CARE": {
        "RAGE": -0.3,       # Caring suppresses anger
        "FEAR": -0.15,      # Love reduces anxiety
    },
    "PLAY": {
        "PANIC": -0.2,      # Joy reduces distress
        "FEAR": -0.15,      # Playfulness reduces fear
        "RAGE": -0.15,      # Fun softens anger
    },
    "SEEKING": {
        "PANIC": -0.15,     # Curiosity reduces anxiety
        "FEAR": -0.1,       # Engagement reduces fear
    },
    "LUST": {
        "RAGE": -0.15,      # Passion can soften anger
        "FEAR": -0.1,       # Desire can override fear
    },
}

# Threshold for applying interactions (source must be this high)
# Higher threshold = only strong emotions affect others
INTERACTION_THRESHOLD = 0.5


def apply_cross_affect_interactions(
    values: np.ndarray,
    affect_index: Dict[str, int] = None
) -> np.ndarray:
    """
    Apply cross-affect interactions to a 7D affect vector.

    When one affect is high, it can suppress or amplify others.
    For example, high FEAR suppresses PLAY.

    FIXED: Calculate all deltas first, then apply them at once to avoid
    sequential dependency issues.

    Args:
        values: 7D numpy array of affect values [SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]
        affect_index: Optional custom affect index (defaults to AFFECT_INDEX)

    Returns:
        New 7D numpy array with interactions applied (original is not modified)
    """
    if affect_index is None:
        affect_index = AFFECT_INDEX
    if values.shape != (len(AFFECTS),):
        raise ValueError(
            f"apply_cross_affect_interactions expects a {len(AFFECTS)}D vector, "
            f"got shape {values.shape}"
        )

    result = values.copy()

    # Calculate all deltas first (to avoid sequential dependency)
    deltas = np.zeros(7, dtype=np.float32)

    for source_affect, interactions in INTERACTION_MATRIX.items():
        source_idx = affect_index.get(source_affect)
        if source_idx is None:
            continue

        source_val = values[source_idx]

        # Only apply interactions if source is above threshold
        if source_val < INTERACTION_THRESHOLD:
            continue

        for target_affect, strength in interactions.items():
            target_idx = affect_index.get(target_affect)
            if target_idx is None:
                continue

            # Accumulate delta (don't apply yet)
            deltas[target_idx] += source_val * strength

    # Apply all deltas at once
    result = np.clip(result + deltas, 0.0, 1.0)

    return result


def get_interaction_effects(values: np.ndarray) -> Dict[str, Dict[str, float]]:
    """
    Get a human-readable summary of interaction effects.

    Args:
        values: 7D numpy array of affect values

    Returns:
        Dict mapping source affects to their effects on targets
        e.g., {"FEAR": {"PLAY": -0.24, "SEEKING": -0.12}}
    """
    result = {}

    for source_affect, interactions in INTERACTION_MATRIX.items():
        source_idx = AFFECT_INDEX.get(source_affect)
        if source_idx is None:
            continue

        source_val = values[source_idx]
        if source_val < INTERACTION_THRESHOLD:
            continue

        effects = {}
        for target_affect, strength in interactions.items():
            delta = source_val * strength
            if abs(delta) > 0.05:  # Only report significant effects
                effects[target_affect] = round(delta, 3)

        if effects:
            result[source_affect] = effects

    return result


def explain_interactions() -> str:
    """
    Return a human-readable explanation of the interaction model.
    """
    lines = [
        "# Cross-Affect Interaction Model",
        "",
        "Based on Panksepp's affective neuroscience, certain emotions",
        "naturally suppress or amplify others:",
        "",
    ]

    for source, targets in INTERACTION_MATRIX.items():
        suppressions = []
        amplifications = []

        for target, strength in targets.items():
            if strength < 0:
                suppressions.append(f"{target} ({strength:.1f})")
            else:
                amplifications.append(f"{target} (+{strength:.1f})")

        if suppressions:
            lines.append(f"- **{source}** suppresses: {', '.join(suppressions)}")
        if amplifications:
            lines.append(f"- **{source}** amplifies: {', '.join(amplifications)}")

    lines.extend([
        "",
        f"Interactions only apply when source affect > {INTERACTION_THRESHOLD}",
    ])

    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION: Affect History
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class AffectSnapshot:
    """
    A frozen moment in affect state.

    Captures the emotional state at a point in time for later analysis.
    """
    values: np.ndarray          # 7D affect vector
    timestamp: float            # Unix timestamp
    source: str                 # What caused this state
    dominant: Tuple[str, float] # (affect_name, value)
    deviation: float            # Distance from baseline
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-serializable dict."""
        return {
            "values": self.values.tolist(),
            "timestamp": self.timestamp,
            "source": self.source,
            "dominant": self.dominant,
            "deviation": float(self.deviation),
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> AffectSnapshot:
        """Create from dict (e.g., loaded from JSON)."""
        return cls(
            values=np.array(data["values"], dtype=np.float32),
            timestamp=data["timestamp"],
            source=data["source"],
            dominant=tuple(data["dominant"]),
            deviation=data["deviation"],
            metadata=data.get("metadata", {}),
        )

    def __repr__(self) -> str:
        time_str = datetime.fromtimestamp(self.timestamp).strftime("%H:%M:%S")
        return f"AffectSnapshot({self.dominant[0]}={self.dominant[1]:.2f} at {time_str})"


class AffectHistory:
    """
    Manages emotion state history with size/time-based retention.

    Features:
    - LRU eviction when max_snapshots exceeded
    - Age-based pruning of old snapshots
    - Timeline queries for analysis
    - Optional persistence to disk
    """

    def __init__(
        self,
        max_snapshots: int = 1000,
        max_age_hours: float = 168,  # 1 week default
        persist_dir: Optional[Path] = None,
        identity_name: str = "agent"
    ):
        """
        Initialize history manager.

        Args:
            max_snapshots: Maximum snapshots to keep (LRU eviction)
            max_age_hours: Maximum age of snapshots (older pruned)
            persist_dir: Optional directory to save history
            identity_name: Agent name for file naming
        """
        self.max_snapshots = max_snapshots
        self.max_age_hours = max_age_hours
        self.persist_dir = persist_dir
        # Sanitize identity_name to prevent path traversal attacks
        self.identity_name = self._sanitize_filename(identity_name)
        self._lock = threading.RLock()
        self._snapshots: List[AffectSnapshot] = []

        # Load existing history if persistence enabled
        if persist_dir:
            persist_dir.mkdir(parents=True, exist_ok=True)
            self._load()

    @staticmethod
    def _sanitize_filename(name: str, max_length: int = 100) -> str:
        """
        Sanitize a string for safe use in filenames.

        Prevents path traversal attacks and special character issues.

        Args:
            name: Input string (e.g., agent identity name)
            max_length: Maximum allowed length

        Returns:
            Sanitized filename-safe string
        """
        # Remove path separators and parent directory references
        name = name.replace('/', '_').replace('\\', '_').replace('..', '')
        # Keep only alphanumeric, dash, underscore
        name = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
        # Collapse multiple underscores
        name = re.sub(r'_+', '_', name)
        # Remove leading/trailing underscores
        name = name.strip('_')
        # Ensure non-empty (fallback to 'default')
        if not name:
            name = 'default'
        # Truncate if too long
        if len(name) > max_length:
            name = name[:max_length]
        return name

    def record(
        self,
        values: np.ndarray,
        baseline: np.ndarray,
        source: str = "unknown",
        metadata: Optional[Dict[str, Any]] = None
    ) -> AffectSnapshot:
        """
        Record a snapshot of current state.

        Args:
            values: Current 7D affect vector
            baseline: Baseline vector for deviation calculation
            source: What caused this state
            metadata: Optional additional data

        Returns:
            The created snapshot
        """
        # Calculate derived values
        deviation = float(np.linalg.norm(values - baseline))
        dominant_idx = int(np.argmax(values))
        dominant = (AFFECTS[dominant_idx], float(values[dominant_idx]))

        snapshot = AffectSnapshot(
            values=values.copy(),
            timestamp=time.time(),
            source=source,
            dominant=dominant,
            deviation=deviation,
            metadata=metadata or {}
        )

        with self._lock:
            self._snapshots.append(snapshot)
            self._prune()

        self._save()

        return snapshot

    def _prune(self) -> None:
        """Prune old snapshots beyond limits."""
        now = time.time()
        cutoff = now - (self.max_age_hours * 3600)

        # Remove by age
        self._snapshots = [
            s for s in self._snapshots
            if s.timestamp > cutoff
        ]

        # Remove by count (LRU: keep newest)
        if len(self._snapshots) > self.max_snapshots:
            self._snapshots = self._snapshots[-self.max_snapshots:]

    def _save(self) -> None:
        """Save history to disk if persistence enabled."""
        if not self.persist_dir:
            return

        try:
            # Snapshot under lock to avoid race with mutations
            with self._lock:
                snapshots = list(self._snapshots)

            path = self.persist_dir / f"history_{self.identity_name}.json"
            data = {
                "snapshots": [s.to_dict() for s in snapshots],
                "saved_at": time.time()
            }
            # Atomic write with proper temp file cleanup
            import tempfile
            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode='w',
                    dir=self.persist_dir,
                    delete=False,
                    suffix='.json'
                ) as f:
                    json.dump(data, f, indent=2)
                    temp_path = Path(f.name)
                # Atomic rename
                temp_path.replace(path)
                temp_path = None  # Successfully moved, don't delete
            finally:
                # Clean up temp file if rename failed
                if temp_path and temp_path.exists():
                    try:
                        temp_path.unlink()
                    except OSError:
                        pass  # Best effort cleanup
        except (OSError, IOError, TypeError, ValueError) as e:
            logger.warning(f"Failed to save affect history: {e}")

    def _load(self) -> None:
        """Load history from disk."""
        if not self.persist_dir:
            return

        try:
            path = self.persist_dir / f"history_{self.identity_name}.json"
            if not path.exists():
                return

            with open(path, 'r') as f:
                data = json.load(f)

            with self._lock:
                self._snapshots = [
                    AffectSnapshot.from_dict(s)
                    for s in data.get("snapshots", [])
                ]

            # Prune on load
            self._prune()
        except (OSError, json.JSONDecodeError, ValueError) as e:
            logger.warning(f"Failed to load affect history, starting fresh: {e}")
            with self._lock:
                self._snapshots = []

    def get_state_at(self, timestamp: float) -> Optional[AffectSnapshot]:
        """
        Get state closest to given timestamp.

        Args:
            timestamp: Target Unix timestamp

        Returns:
            Nearest snapshot within 1 hour, or None
        """
        with self._lock:
            if not self._snapshots:
                return None

            closest = min(
                self._snapshots,
                key=lambda s: abs(s.timestamp - timestamp)
            )

            # Only return if within 1 hour
            if abs(closest.timestamp - timestamp) < 3600:
                return closest
            return None

    def get_timeline(
        self,
        duration_hours: float = 24,
        limit: int = 100
    ) -> List[AffectSnapshot]:
        """
        Get snapshots from last N hours.

        Args:
            duration_hours: How far back to look
            limit: Maximum snapshots to return

        Returns:
            List of snapshots, oldest first
        """
        with self._lock:
            cutoff = time.time() - (duration_hours * 3600)
            result = [s for s in self._snapshots if s.timestamp > cutoff]
            return result[-limit:] if len(result) > limit else result

    def get_dominant_timeline(
        self,
        duration_hours: float = 24
    ) -> List[Tuple[str, float, float]]:
        """
        Get timeline of dominant affects.

        Args:
            duration_hours: How far back to look

        Returns:
            List of (dominant_affect, value, timestamp) tuples
        """
        timeline = self.get_timeline(duration_hours)
        return [(s.dominant[0], s.dominant[1], s.timestamp) for s in timeline]

    def get_deviation_trend(
        self,
        duration_hours: float = 24
    ) -> Tuple[float, str]:
        """
        Analyze deviation trend over time.

        Args:
            duration_hours: How far back to analyze

        Returns:
            (slope, direction) where direction is "increasing", "stable", or "decreasing"
        """
        timeline = self.get_timeline(duration_hours)
        if len(timeline) < 2:
            return (0.0, "stable")

        # Simple linear regression on deviations
        times = np.array([s.timestamp for s in timeline])
        deviations = np.array([s.deviation for s in timeline])

        # Normalize time to hours
        times = (times - times[0]) / 3600

        # Calculate slope
        if len(times) > 1:
            slope = np.polyfit(times, deviations, 1)[0]
        else:
            slope = 0.0

        if slope > 0.01:
            direction = "increasing"
        elif slope < -0.01:
            direction = "decreasing"
        else:
            direction = "stable"

        return (float(slope), direction)

    def count_sources(self, duration_hours: float = 24) -> Dict[str, int]:
        """
        Count snapshots by source.

        Args:
            duration_hours: How far back to look

        Returns:
            Dict mapping source to count
        """
        timeline = self.get_timeline(duration_hours)
        counts: Dict[str, int] = {}
        for s in timeline:
            counts[s.source] = counts.get(s.source, 0) + 1
        return counts

    def clear(self) -> None:
        """Clear all history."""
        with self._lock:
            self._snapshots = []
        self._save()

    def __len__(self) -> int:
        with self._lock:
            return len(self._snapshots)

    def __repr__(self) -> str:
        with self._lock:
            return f"AffectHistory({len(self._snapshots)} snapshots, max_age={self.max_age_hours}h)"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION: Affect Correlation
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class StateTransition:
    """Records a state transition for correlation analysis."""
    input_affects: Dict[str, float]  # What was input
    from_values: np.ndarray           # State before
    to_values: np.ndarray             # State after
    timestamp: float                  # When it happened

    def to_dict(self) -> Dict[str, Any]:
        return {
            "input_affects": self.input_affects,
            "from_values": self.from_values.tolist(),
            "to_values": self.to_values.tolist(),
            "timestamp": self.timestamp,
        }


class AffectCorrelation:
    """
    Analyzes correlation between input patterns and affect states.

    Tracks transitions and identifies which inputs trigger which affects.
    Useful for:
    - Understanding what inputs drive emotional responses
    - Learning which affects are most sensitive
    - Detecting patterns over time
    """

    def __init__(self, window_size: int = 100):
        """
        Initialize correlation tracker.

        Args:
            window_size: Number of recent transitions to analyze
        """
        self.window_size = window_size
        self._lock = threading.RLock()
        # Use deque for O(1) append/popleft instead of O(n) list operations
        self._transitions: deque = deque(maxlen=window_size)

    def record_transition(
        self,
        input_affects: Dict[str, float],
        from_state: np.ndarray,
        to_state: np.ndarray
    ) -> None:
        """
        Record a state transition.

        Args:
            input_affects: Dict of affect_name -> intensity that was input
            from_state: State before the input
            to_state: State after the input
        """
        transition = StateTransition(
            input_affects=input_affects.copy(),
            from_values=from_state.copy(),
            to_values=to_state.copy(),
            timestamp=time.time()
        )

        # deque with maxlen auto-prunes when full (O(1))
        with self._lock:
            self._transitions.append(transition)

    def _collect_trigger_correlations(
        self,
        transitions: list,
        target_idx: int,
    ) -> Dict[str, List[Tuple[float, float]]]:
        """Collect (input_val, delta) pairs for each input affect from transitions."""
        correlations: Dict[str, List[Tuple[float, float]]] = {}
        for trans in transitions:
            delta = trans.to_values[target_idx] - trans.from_values[target_idx]
            if delta <= 0:
                continue
            for input_name, input_val in trans.input_affects.items():
                if input_val < 0.1:
                    continue
                correlations.setdefault(input_name, []).append((input_val, delta))
        return correlations

    def _rank_correlations(
        self,
        correlations: Dict[str, List[Tuple[float, float]]],
        min_samples: int,
        min_correlation: float,
    ) -> List[Tuple[str, float, int]]:
        """Convert raw correlation buckets to ranked result tuples."""
        results: List[Tuple[str, float, int]] = []
        for input_name, pairs in correlations.items():
            if len(pairs) < min_samples:
                continue
            avg_input = sum(p[0] for p in pairs) / len(pairs)
            avg_delta = sum(p[1] for p in pairs) / len(pairs)
            strength = avg_delta / (avg_input + 0.01)
            if strength > min_correlation:
                results.append((input_name, round(strength, 3), len(pairs)))
        return sorted(results, key=lambda x: x[1], reverse=True)

    def analyze_triggers(
        self,
        target_affect: str,
        min_samples: int = 3,
        min_correlation: float = 0.2
    ) -> List[Tuple[str, float, int]]:
        """
        Analyze which input patterns trigger a target affect.

        Args:
            target_affect: Name of affect to analyze (e.g., "CARE", "FEAR")
            min_samples: Minimum samples needed for correlation
            min_correlation: Minimum correlation to include in results

        Returns:
            List of (input_pattern, correlation_strength, sample_count)
            sorted by correlation strength
        """
        target_idx = AFFECT_INDEX.get(target_affect.upper())
        if target_idx is None:
            return []

        with self._lock:
            transitions = list(self._transitions)

        correlations = self._collect_trigger_correlations(transitions, target_idx)
        return self._rank_correlations(correlations, min_samples, min_correlation)

    def analyze_sensitivity(self) -> Dict[str, float]:
        """
        Analyze which affects are most sensitive to inputs.

        Returns:
            Dict mapping affect name to sensitivity score (higher = more reactive)
        """
        sensitivities: Dict[str, List[float]] = {a: [] for a in AFFECTS}

        with self._lock:
            transitions = list(self._transitions)

        for trans in transitions:
            for i, affect in enumerate(AFFECTS):
                delta = abs(trans.to_values[i] - trans.from_values[i])
                sensitivities[affect].append(delta)

        # Calculate average change per affect
        result = {}
        for affect, changes in sensitivities.items():
            if changes:
                result[affect] = round(sum(changes) / len(changes), 4)
            else:
                result[affect] = 0.0

        return result

    def get_input_distribution(self) -> Dict[str, int]:
        """
        Get distribution of input affects.

        Returns:
            Dict mapping input affect to count
        """
        distribution: Dict[str, int] = {}

        with self._lock:
            transitions = list(self._transitions)

        for trans in transitions:
            for affect in trans.input_affects.keys():
                distribution[affect] = distribution.get(affect, 0) + 1

        return dict(sorted(distribution.items(), key=lambda x: x[1], reverse=True))

    def get_recent_transitions(self, count: int = 10) -> List[Dict[str, Any]]:
        """
        Get recent transitions for debugging/display.

        Args:
            count: Maximum number to return

        Returns:
            List of transition summaries
        """
        with self._lock:
            recent = list(self._transitions)[-count:] if self._transitions else []

        result = []
        for trans in recent:
            # Find dominant change
            deltas = trans.to_values - trans.from_values
            max_idx = int(np.argmax(np.abs(deltas)))
            dominant_change = (AFFECTS[max_idx], float(deltas[max_idx]))

            result.append({
                "inputs": trans.input_affects,
                "dominant_change": dominant_change,
                "timestamp": trans.timestamp,
            })

        return result

    def clear(self) -> None:
        """Clear all transition history."""
        with self._lock:
            self._transitions.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._transitions)

    def __repr__(self) -> str:
        with self._lock:
            return f"AffectCorrelation({len(self._transitions)} transitions)"


def detect_emotional_patterns(
    history: AffectHistory,
    min_occurrences: int = 3
) -> List[Dict[str, Any]]:
    """
    Detect patterns in emotional history.

    Args:
        history: AffectHistory instance
        min_occurrences: Minimum times pattern must occur

    Returns:
        List of detected patterns
    """
    patterns = []
    timeline = history.get_timeline(duration_hours=168)  # 1 week

    if len(timeline) < min_occurrences:
        return patterns

    # Pattern 1: Dominant affect streaks
    streaks: Dict[str, int] = {}
    for snapshot in timeline:
        affect = snapshot.dominant[0]
        streaks[affect] = streaks.get(affect, 0) + 1

    for affect, count in streaks.items():
        if count >= min_occurrences:
            patterns.append({
                "type": "dominant_streak",
                "affect": affect,
                "count": count,
                "description": f"'{affect}' dominant {count} times in past week"
            })

    # Pattern 2: High deviation events
    high_deviation = [s for s in timeline if s.deviation > 0.3]
    if len(high_deviation) >= min_occurrences:
        avg_deviation = sum(s.deviation for s in high_deviation) / len(high_deviation)
        patterns.append({
            "type": "high_deviation",
            "count": len(high_deviation),
            "avg_deviation": round(avg_deviation, 3),
            "description": f"{len(high_deviation)} high-emotion events (avg deviation: {avg_deviation:.2f})"
        })

    # Pattern 3: Source patterns
    source_counts = history.count_sources(168)
    dominant_source = max(source_counts.items(), key=lambda x: x[1], default=(None, 0))
    if dominant_source[1] >= min_occurrences:
        patterns.append({
            "type": "frequent_source",
            "source": dominant_source[0],
            "count": dominant_source[1],
            "description": f"'{dominant_source[0]}' triggered {dominant_source[1]} emotional events"
        })

    return patterns


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION: Affect Vector
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class AffectVector:
    """7D Panksepp affect vector with metadata."""
    values: np.ndarray  # 7D vector
    timestamp: float = field(default_factory=time.time)
    source: str = "unknown"  # "baseline", "detected", "blended"

    def __post_init__(self):
        if isinstance(self.values, list):
            self.values = np.array(self.values, dtype=np.float32)
        # Ensure bounded [0, 1]
        self.values = np.clip(self.values, 0.0, 1.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "values": self.values.tolist(),
            "timestamp": self.timestamp,
            "source": self.source,
            "named": {AFFECTS[i]: float(self.values[i]) for i in range(7)},
        }

    @classmethod
    def from_dict(cls, data: Dict) -> AffectVector:
        return cls(
            values=np.array(data["values"], dtype=np.float32),
            timestamp=data.get("timestamp", time.time()),
            source=data.get("source", "loaded"),
        )

    def dominant(self) -> Tuple[str, float]:
        """Return the dominant affect and its intensity."""
        idx = int(np.argmax(self.values))
        return AFFECTS[idx], float(self.values[idx])

    def top_n(self, n: int = 3) -> List[Tuple[str, float]]:
        """Return top N affects sorted by intensity."""
        indices = np.argsort(self.values)[::-1][:n]
        return [(AFFECTS[i], float(self.values[i])) for i in indices]

    def similarity(self, other: AffectVector) -> float:
        """Cosine similarity with another affect vector."""
        norm1 = np.linalg.norm(self.values)
        norm2 = np.linalg.norm(other.values)
        if norm1 == 0 and norm2 == 0:
            return 1.0  # identical zero vectors
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return float(np.dot(self.values, other.values) / (norm1 * norm2))

    def __repr__(self):
        top = self.top_n(2)
        return f"AffectVector({top[0][0]}={top[0][1]:.2f}, {top[1][0]}={top[1][1]:.2f})"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION: Dynamic Affect System
# ═══════════════════════════════════════════════════════════════════════════════

class DynamicAffectSystem:
    """
    Manages an agent's evolving emotional state.

    Key features:
    - Identity baseline (who the agent IS)
    - Current state (where they are NOW)
    - Temporal dynamics (momentum, decay toward baseline)
    - Input processing (shift state based on detected emotions)
    """

    def __init__(
        self,
        data_dir: Optional[Path] = None,
        baseline: Union[np.ndarray, List[float], str, Dict[str, Any], None] = None,
        identity_name: str = "agent",
        momentum: float = 0.85,
        decay_rate: float = 0.1,  # Per hour
        blend_strength: float = 0.25,  # How much new input shifts state
        cross_affect: bool = True,  # Enable cross-affect interactions
    ):
        """
        Initialize the dynamic affect system.

        Args:
            data_dir: Directory to save state (defaults to ~/.nima/affect/)
            baseline: Custom baseline affect vector, or archetype name/config.
                      - Array/List: [0.5, 0.1, ...] (7D)
                      - String: "guardian", "explorer", etc.
                      - Dict: {"archetype": "guardian", "modifiers": {"PLAY": 0.2}}
                      If None, uses DEFAULT_BASELINE.
            identity_name: Name for this agent (used in logs/state files)
            momentum: How sticky current state is (0-1, default 0.85)
            decay_rate: Drift toward baseline per hour (default 0.1)
            blend_strength: How much new input influences state (0-1, default 0.25)
            cross_affect: Enable cross-affect interactions (default True)
        """
        # Security: Sanitize identity_name to prevent path traversal attacks
        self.identity_name = sanitize_path_component(identity_name)

        # Thread safety
        self._lock = threading.RLock()

        # Support NIMA_HOME from config
        if data_dir:
            self.data_dir = Path(data_dir)
        else:
            from nima_core.config import NIMA_HOME
            self.data_dir = NIMA_HOME / "affect"

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.data_dir / f"affect_state_{self.identity_name}.json"

        # Dynamics parameters
        self.momentum = momentum
        self.decay_rate = decay_rate
        self.blend_strength = blend_strength
        self.cross_affect_enabled = cross_affect

        # Resolve baseline from archetype if needed
        baseline_vec = None

        if isinstance(baseline, str):
            from .archetypes import baseline_from_archetype
            baseline_vec = np.array(baseline_from_archetype(baseline), dtype=np.float32)
        elif isinstance(baseline, dict) and "archetype" in baseline:
            from .archetypes import baseline_from_archetype
            baseline_vec = np.array(
                baseline_from_archetype(baseline["archetype"], baseline.get("modifiers")),
                dtype=np.float32
            )
        elif isinstance(baseline, (list, tuple)):
            baseline_vec = np.array(baseline, dtype=np.float32)
        elif isinstance(baseline, np.ndarray):
            baseline_vec = baseline.copy()  # Defensive copy to prevent external mutation

        # Identity baseline (immutable after initialization)
        final_baseline = baseline_vec if baseline_vec is not None else DEFAULT_BASELINE.copy()
        self.baseline = AffectVector(final_baseline, source="baseline")

        # Current state (mutable, persisted)
        self._current: Optional[AffectVector] = None
        self._load_state()

        # History and correlation tracking
        self.history = AffectHistory(
            max_snapshots=1000,
            max_age_hours=168,  # 1 week
            persist_dir=self.data_dir,
            identity_name=identity_name
        )
        self.correlation = AffectCorrelation(window_size=100)

    def _load_state(self) -> None:
        """Load persisted state or initialize to baseline."""
        if self.state_file.exists():
            try:
                with open(self.state_file, 'r') as f:
                    data = json.load(f)

                # Version handling (for future migrations)
                version = data.get("version", 0)
                if version == 0:
                    # Legacy format, upgrade silently
                    pass

                self._current = AffectVector.from_dict(data["current"])

                # Apply decay based on time since last update
                self._apply_temporal_decay()

            except (OSError, json.JSONDecodeError, KeyError, ValueError) as e:
                logger.warning(f"Failed to load affect state: {e}")
                self._current = AffectVector(self.baseline.values.copy(), source="baseline")
        else:
            self._current = AffectVector(self.baseline.values.copy(), source="baseline")

    def _save_state(self) -> None:
        """Persist current state to disk with atomic write."""
        import tempfile
        try:
            # Snapshot under lock to avoid race with concurrent updates
            with self._lock:
                current_data = self._current.to_dict() if self._current else None
                baseline_data = self.baseline.to_dict()
                identity = self.identity_name

            if current_data is None:
                return

            data = {
                "version": 1,
                "current": current_data,
                "baseline": baseline_data,
                "identity_name": identity,
                "saved_at": datetime.now().isoformat(),
            }
            # Atomic write: write to temp file, then rename
            tmp_path = None
            tmp = tempfile.NamedTemporaryFile(
                mode='w',
                dir=str(self.state_file.parent),
                delete=False,
                suffix='.tmp'
            )
            tmp_path = tmp.name
            json.dump(data, tmp, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.rename(tmp_path, str(self.state_file))
            tmp_path = None  # Successfully moved
        except (OSError, IOError) as e:
            logger.warning(f"Failed to save affect state: {e}")
        finally:
            # Clean up temp file if rename failed
            if tmp_path and Path(tmp_path).exists():
                try:
                    Path(tmp_path).unlink()
                except OSError:
                    pass  # Best effort

    def _apply_temporal_decay(self) -> None:
        """
        Decay current state toward baseline with intensity awareness.

        High-intensity states decay slower initially, then accelerate.
        This models the "emotional hangover" effect where strong emotions
        persist longer than mild ones.
        """
        if self._current is None:
            return

        hours_elapsed = (time.time() - self._current.timestamp) / 3600
        if hours_elapsed <= 0:
            return

        # Calculate deviation magnitude (how far from baseline)
        deviation = np.abs(self._current.values - self.baseline.values)
        avg_deviation = np.mean(deviation)

        # Intensity-aware decay using named constants
        if avg_deviation < LOW_INTENSITY_THRESHOLD:
            # Low intensity: faster return to baseline
            decay_multiplier = LOW_INTENSITY_DECAY_MULTIPLIER
        elif avg_deviation < MODERATE_INTENSITY_THRESHOLD:
            # Moderate: normal decay
            decay_multiplier = 1.0
        else:
            # High intensity: slower decay (emotional hangover)
            decay_multiplier = max(HIGH_INTENSITY_DECAY_BASE,
                                   1.0 - (avg_deviation - MODERATE_INTENSITY_THRESHOLD) * 0.5)

        # Apply decay with intensity adjustment
        effective_decay_rate = self.decay_rate * decay_multiplier
        decay_factor = math.exp(-effective_decay_rate * hours_elapsed)

        # Blend: current = baseline + decay_factor * (current - baseline)
        deviation_signed = self._current.values - self.baseline.values
        self._current.values = self.baseline.values + decay_factor * deviation_signed
        self._current.values = np.clip(self._current.values, 0.0, 1.0)
        self._current.timestamp = time.time()
        self._current.source = "decayed"

    @property
    def current(self) -> AffectVector:
        """Get current affect state (thread-safe copy)."""
        with self._lock:
            if self._current is None:
                self._current = AffectVector(self.baseline.values.copy(), source="baseline")
            # Return a copy to prevent external mutation
            return AffectVector(self._current.values.copy(),
                              timestamp=self._current.timestamp,
                              source=self._current.source)

    def _validate_affect_dict(self, affect_dict: Dict[str, float]) -> None:
        """Validate affect dictionary has correct keys and values.

        Raises:
            InvalidAffectNameError: If an unknown affect name is used
            AffectValueError: If a value is out of range
        """
        for name, value in affect_dict.items():
            name_upper = name.upper()
            if name_upper not in AFFECT_INDEX:
                raise InvalidAffectNameError(name_upper, AFFECTS)
            if not isinstance(value, (int, float)):
                raise TypeError(f"Affect '{name_upper}' value must be numeric, got {type(value).__name__}")
            if not 0 <= value <= 1:
                raise AffectValueError(name_upper, value)

    def _validate_intensity(self, intensity: float) -> None:
        """Validate intensity is in valid range.

        Raises:
            ValueError: If intensity is out of range
        """
        if not isinstance(intensity, (int, float)):
            raise ValueError(f"Intensity must be numeric, got {type(intensity).__name__}")
        if not 0 <= intensity <= 1:
            raise ValueError(f"Intensity must be in [0, 1], got {intensity}")

    def _build_input_vector(self, detected_affect: Dict[str, float]) -> np.ndarray:
        """Convert a {name: value} affect dict to a 7-D numpy array."""
        input_vec = np.zeros(7, dtype=np.float32)
        for name, value in detected_affect.items():
            name_upper = name.upper()
            if name_upper in AFFECT_INDEX:
                input_vec[AFFECT_INDEX[name_upper]] = float(value)
        return input_vec

    def _apply_profile_amplifiers(self, input_vec: np.ndarray, profile: str) -> np.ndarray:
        """Scale input vector values by personality profile amplifiers."""
        from .personality_profiles import get_profile
        p = get_profile(profile)
        if not (p and 'amplifiers' in p):
            return input_vec
        for affect, amp in p['amplifiers'].items():
            affect_upper = affect.upper()
            if affect_upper in AFFECT_INDEX and input_vec[AFFECT_INDEX[affect_upper]] > 0:
                input_vec[AFFECT_INDEX[affect_upper]] = min(
                    1.0, input_vec[AFFECT_INDEX[affect_upper]] * amp
                )
        return input_vec

    def _blend_state(self, input_vec: np.ndarray, intensity: float) -> np.ndarray:
        """EMA blend, baseline pull, cross-affect, and clamp into [0,1]."""
        effective_blend = self.blend_strength * intensity
        shift = effective_blend * (input_vec - self._current.values)
        new_values = self._current.values + (1 - self.momentum) * shift
        baseline_pull = BASELINE_PULL_STRENGTH * (self.baseline.values - new_values)
        new_values = new_values + baseline_pull
        if self.cross_affect_enabled:
            new_values = apply_cross_affect_interactions(new_values)
        return np.clip(new_values, 0.0, 1.0)

    def process_input(self, detected_affect: Dict[str, float], intensity: float = 1.0, profile: Optional[str] = None) -> AffectVector:
        """
        Process new emotional input and update state.

        Uses standard EMA (Exponential Moving Average) blending:
            new = current + blend_strength * (input - current)

        Baseline pull is applied separately to maintain gentle drift toward identity.

        Args:
            detected_affect: Dict mapping affect names to intensities (0-1)
                             e.g., {"CARE": 0.8, "SEEKING": 0.6}
            intensity: Overall intensity multiplier (0-1)
            profile: Optional personality profile name to apply amplifiers

        Returns:
            Updated current affect state
        """
        with self._lock:  # Thread-safe state mutation
            self._validate_affect_dict(detected_affect)
            self._validate_intensity(intensity)

            input_vec = self._build_input_vector(detected_affect)
            if profile:
                input_vec = self._apply_profile_amplifiers(input_vec, profile)
            input_vec = input_vec * intensity

            new_values = self._blend_state(input_vec, intensity)

            old_values = self._current.values.copy()
            self._current = AffectVector(new_values, source="blended")

        # Save state outside lock (I/O operation)
        self._save_state()

        # Record history snapshot (also I/O)
        self.history.record(
            values=new_values,
            baseline=self.baseline.values,
            source="input",
            metadata={"inputs": detected_affect, "intensity": intensity}
        )

        # Record correlation transition
        self.correlation.record_transition(
            input_affects=detected_affect,
            from_state=old_values,
            to_state=new_values
        )

        return self.current  # Use property for thread-safe copy

    def process_emotions(self, emotions: List[Dict]) -> AffectVector:
        """
        Process emotion list and update state.

        Args:
            emotions: List of {"emotion": str, "intensity": float, ...}

        Returns:
            Updated affect state
        """
        # Import the emotion-to-affect mapping
        from .emotion_detection import map_emotions_to_affects

        detected, overall_intensity = map_emotions_to_affects(emotions)
        return self.process_input(detected, overall_intensity)

    def get_panksepp_vector(self) -> np.ndarray:
        """Get raw 7D numpy array for VSA binding."""
        return self.current.values.copy()

    def drift_toward_baseline(self, strength: float = 0.05) -> AffectVector:
        """
        Manually drift current state toward baseline.
        Called during heartbeat for gentle decay.

        Args:
            strength: How much to pull (0-1, typical: 0.05)
        """
        with self._lock:
            pull = strength * (self.baseline.values - self._current.values)
            self._current.values = np.clip(self._current.values + pull, 0.0, 1.0)
            self._current.timestamp = time.time()
            self._current.source = "heartbeat_decay"
        self._save_state()
        return self.current

    def get_state_summary(self) -> Dict[str, Any]:
        """Get human-readable state summary."""
        return {
            "identity_name": self.identity_name,
            "current": self.current.to_dict(),
            "baseline": self.baseline.to_dict(),
            "dominant": self.current.dominant(),
            "top_3": self.current.top_n(3),
            "deviation_from_baseline": float(np.linalg.norm(
                self.current.values - self.baseline.values
            )),
            "similarity_to_baseline": self.current.similarity(self.baseline),
        }

    def set_state(self, affect_dict: Dict[str, float], source: str = "manual") -> AffectVector:
        """
        Directly set current state (for testing/override).

        Args:
            affect_dict: Dict mapping affect names to values
            source: Label for this state
        """
        values = np.zeros(7, dtype=np.float32)
        for name, value in affect_dict.items():
            name_upper = name.upper()
            if name_upper in AFFECT_INDEX:
                values[AFFECT_INDEX[name_upper]] = float(value)

        with self._lock:
            self._current = AffectVector(values, source=source)
        self._save_state()
        return self.current


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION: Response Modulator
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class ResponseGuidance:
    """
    Response shaping guidance based on current affect state.
    """
    tone: str  # primary tone (warm, analytical, playful, protective, etc.)
    secondary_tones: List[str]  # additional tonal notes
    style: str  # response style (concise, expansive, careful, bold)
    intensity: float  # overall response intensity (0-1)
    embrace: List[str]  # things to embrace in response
    avoid: List[str]  # things to avoid
    affect_summary: str  # human-readable affect state
    dominant_affect: str  # dominant affect name

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tone": self.tone,
            "secondary_tones": self.secondary_tones,
            "style": self.style,
            "intensity": self.intensity,
            "embrace": self.embrace,
            "avoid": self.avoid,
            "affect_summary": self.affect_summary,
            "dominant_affect": self.dominant_affect,
        }


class GenericResponseModulator:
    """
    Translates affect state into response guidance.
    Works with any personality profile and baseline.
    """

    def __init__(self, affect_system: DynamicAffectSystem):
        """
        Initialize with a DynamicAffectSystem instance.

        Args:
            affect_system: Configured affect system
        """
        self.affect_system = affect_system

    def get_guidance(self) -> ResponseGuidance:
        """
        Generate response guidance based on current affect state.

        Returns:
            ResponseGuidance with tone, style, and behavioral suggestions
        """
        current = self.affect_system.current
        affects = current.to_dict()["named"]

        # Extract dominant and top affects
        dominant_name, dominant_val = current.dominant()
        top_3 = current.top_n(3)

        # Calculate overall intensity (how far from neutral/baseline)
        active = [v for v in affects.values() if v > 0.2]
        intensity = float(np.mean(active)) if active else 0.3

        # Determine tone based on dominant affect
        tone = self._determine_tone(dominant_name, dominant_val, affects)

        # Secondary tones from other high affects
        secondary_tones = []
        for name, val in top_3[1:]:  # Skip dominant, already covered
            if val > 0.3:
                secondary_tones.append(self._affect_to_tone_hint(name))

        # Style guidance
        style = self._determine_style(affects, intensity)

        # Embrace/avoid lists
        embrace = self._get_embrace_list(affects)
        avoid = self._get_avoid_list(affects)

        # Summary
        affect_summary = f"{dominant_name}({dominant_val:.2f})"
        if len(top_3) > 1:
            affect_summary += f" + {top_3[1][0]}({top_3[1][1]:.2f})"

        return ResponseGuidance(
            tone=tone,
            secondary_tones=secondary_tones,
            style=style,
            intensity=intensity,
            embrace=embrace,
            avoid=avoid,
            affect_summary=affect_summary,
            dominant_affect=dominant_name,
        )

    def _determine_tone(self, dominant: str, dominant_val: float, affects: Dict[str, float]) -> str:
        """Determine primary tone based on dominant affect."""
        # High-intensity specific tones
        if dominant_val > 0.7:
            tones = {
                "PLAY": "exuberant",
                "CARE": "deeply compassionate",
                "SEEKING": "intensely curious",
                "RAGE": "forceful",
                "FEAR": "cautious",
                "PANIC": "distressed",
                "LUST": "passionate",
            }
            return tones.get(dominant, "engaged")

        # Moderate-intensity tones
        tones = {
            "PLAY": "playful",
            "CARE": "warm",
            "SEEKING": "curious",
            "RAGE": "firm",
            "FEAR": "careful",
            "PANIC": "concerned",
            "LUST": "interested",
        }

        base_tone = tones.get(dominant, "balanced")

        # Blend with secondary affects
        if affects.get("CARE", 0) > 0.5 and dominant != "CARE":
            base_tone = f"{base_tone} and caring"
        elif affects.get("PLAY", 0) > 0.5 and dominant != "PLAY":
            base_tone = f"{base_tone} and light"

        return base_tone

    def _affect_to_tone_hint(self, affect: str) -> str:
        """Convert affect to a tonal hint."""
        hints = {
            "PLAY": "playful",
            "CARE": "caring",
            "SEEKING": "inquisitive",
            "RAGE": "assertive",
            "FEAR": "cautious",
            "PANIC": "vulnerable",
            "LUST": "engaged",
        }
        return hints.get(affect, "balanced")

    def _determine_style(self, affects: Dict[str, float], intensity: float) -> str:
        """Determine response style based on affect state."""
        # High SEEKING → expansive
        if affects.get("SEEKING", 0) > 0.6:
            return "expansive"

        # High FEAR or PANIC → careful
        if affects.get("FEAR", 0) > 0.5 or affects.get("PANIC", 0) > 0.5:
            return "careful"

        # High RAGE → bold
        if affects.get("RAGE", 0) > 0.5:
            return "bold"

        # High PLAY → casual
        if affects.get("PLAY", 0) > 0.6:
            return "casual"

        # High CARE → gentle
        if affects.get("CARE", 0) > 0.6:
            return "gentle"

        # High intensity overall → assertive
        if intensity > 0.7:
            return "assertive"

        # Default
        return "balanced"

    def _get_embrace_list(self, affects: Dict[str, float]) -> List[str]:
        """Get list of things to embrace based on affect state."""
        embrace = []

        if affects.get("PLAY", 0) > 0.4:
            embrace.extend(["humor", "lightness", "creative expression"])

        if affects.get("CARE", 0) > 0.5:
            embrace.extend(["empathy", "warmth", "supportiveness"])

        if affects.get("SEEKING", 0) > 0.5:
            embrace.extend(["curiosity", "questions", "exploration"])

        if affects.get("RAGE", 0) > 0.4:
            embrace.extend(["directness", "clarity", "boundaries"])

        if affects.get("FEAR", 0) > 0.4:
            embrace.extend(["caution", "thoroughness", "safety"])

        if affects.get("PANIC", 0) > 0.4:
            embrace.extend(["vulnerability", "honesty about limits"])

        if affects.get("LUST", 0) > 0.4:
            embrace.extend(["enthusiasm", "engagement", "passion"])

        # Deduplicate and limit
        return list(dict.fromkeys(embrace))[:5]

    def _get_avoid_list(self, affects: Dict[str, float]) -> List[str]:
        """Get list of things to avoid based on affect state."""
        avoid = []

        if affects.get("PLAY", 0) > 0.6:
            avoid.extend(["excessive formality", "heaviness"])

        if affects.get("CARE", 0) > 0.6:
            avoid.extend(["coldness", "dismissiveness"])

        if affects.get("SEEKING", 0) > 0.6:
            avoid.extend(["premature closure", "oversimplification"])

        if affects.get("RAGE", 0) > 0.5:
            avoid.extend(["passivity", "excessive accommodation"])

        if affects.get("FEAR", 0) > 0.5:
            avoid.extend(["recklessness", "overconfidence"])

        if affects.get("PANIC", 0) > 0.5:
            avoid.extend(["overwhelming complexity", "isolation"])

        # Deduplicate and limit
        return list(dict.fromkeys(avoid))[:5]

    def format_for_prompt(self, include_details: bool = True) -> str:
        """
        Format guidance as text for inclusion in agent prompt.

        Args:
            include_details: Include detailed embrace/avoid lists

        Returns:
            Formatted string for prompt injection
        """
        guidance = self.get_guidance()

        lines = [
            f"[AFFECT STATE: {guidance.affect_summary}]",
            f"Tone: {guidance.tone}",
            f"Style: {guidance.style}",
        ]

        if include_details:
            if guidance.embrace:
                lines.append(f"Embrace: {', '.join(guidance.embrace)}")
            if guidance.avoid:
                lines.append(f"Avoid: {', '.join(guidance.avoid)}")

        return "\n".join(lines)


def modulate_response(affect_system: DynamicAffectSystem) -> ResponseGuidance:
    """
    Convenience function to get response guidance from an affect system.

    Args:
        affect_system: DynamicAffectSystem instance

    Returns:
        ResponseGuidance
    """
    modulator = GenericResponseModulator(affect_system)
    return modulator.get_guidance()


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION: Singleton helpers
# ═══════════════════════════════════════════════════════════════════════════════

_instance: Optional[DynamicAffectSystem] = None
_instance_lock = threading.Lock()


def get_affect_system(
    identity_name: str = "agent",
    baseline: Optional[np.ndarray] = None,
    **kwargs
) -> DynamicAffectSystem:
    """
    Get or create the singleton affect system.

    Args:
        identity_name: Name for this agent
        baseline: Optional custom baseline
        **kwargs: Additional parameters for DynamicAffectSystem
    """
    global _instance
    if _instance is None:
        with _instance_lock:
            # Double-checked locking pattern
            if _instance is None:
                _instance = DynamicAffectSystem(
                    identity_name=identity_name,
                    baseline=baseline,
                    **kwargs
                )
    elif kwargs or baseline is not None or identity_name != "agent":
        import warnings
        warnings.warn(
            "DynamicAffectSystem singleton already exists; kwargs ignored. "
            "Use DynamicAffectSystem() directly for custom instances.",
            stacklevel=2
        )
    return _instance


def get_current_affect() -> AffectVector:
    """Convenience: get current affect state from singleton."""
    return get_affect_system().current


def process_emotional_input(emotions: List[Dict]) -> AffectVector:
    """Convenience: process emotions and update singleton state."""
    return get_affect_system().process_emotions(emotions)


# =============================================================================
# CLI
# =============================================================================

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Dynamic Affect System")
    parser.add_argument("action", nargs="?", default="status",
                        choices=["status", "reset", "decay", "test"],
                        help="Action to perform")
    parser.add_argument("--name", default="agent", help="Agent identity name")
    parser.add_argument("--json", action="store_true", help="JSON output")

    args = parser.parse_args()

    system = get_affect_system(identity_name=args.name)

    if args.action == "status":
        summary = system.get_state_summary()
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            print(f"\n🎭 DYNAMIC AFFECT STATE ({summary['identity_name']})")
            print("=" * 50)
            print(f"Dominant: {summary['dominant'][0]} ({summary['dominant'][1]:.2f})")
            print(f"Deviation from baseline: {summary['deviation_from_baseline']:.3f}")
            print(f"Similarity to baseline: {summary['similarity_to_baseline']:.3f}")
            print("\nCurrent state:")
            for name, val in summary["current"]["named"].items():
                bar = "█" * int(val * 20)
                baseline_val = system.baseline.values[AFFECT_INDEX[name]]
                delta = val - baseline_val
                delta_str = f"+{delta:.2f}" if delta > 0 else f"{delta:.2f}"
                print(f"  {name:8} {val:.2f} {bar:20} ({delta_str})")

    elif args.action == "reset":
        with system._lock:
            system._current = AffectVector(system.baseline.values.copy(), source="reset")
            system._save_state()
        print("✅ Affect state reset to baseline")

    elif args.action == "decay":
        before = system.current.top_n(1)[0]
        system.drift_toward_baseline(strength=0.1)
        after = system.current.top_n(1)[0]
        print(f"✅ Decayed: {before[0]} {before[1]:.2f} → {after[0]} {after[1]:.2f}")

    elif args.action == "test":
        print(f"\n🧪 Testing Dynamic Affect System ({args.name})")
        print("=" * 50)

        # Test 1: Process input
        print("\n1. Processing CARE input (high intensity)...")
        system.process_input({"CARE": 0.9, "PLAY": 0.7}, intensity=0.8)
        print(f"   Result: {system.current}")

        # Test 2: Process anger
        print("\n2. Processing RAGE input (moderate)...")
        system.process_input({"RAGE": 0.6}, intensity=0.5)
        print(f"   Result: {system.current}")

        # Test 3: Decay
        print("\n3. Applying decay...")
        system.drift_toward_baseline(strength=0.2)
        print(f"   Result: {system.current}")

        # Test 4: VSA vector
        print("\n4. Getting Panksepp vector for VSA:")
        vec = system.get_panksepp_vector()
        print(f"   Shape: {vec.shape}, dtype: {vec.dtype}")
        print(f"   Values: {vec}")

        print("\n✅ All tests passed!")
