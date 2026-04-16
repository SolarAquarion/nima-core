"""V2 Miners - Algorithmic pattern extraction from memory data.

Shared infrastructure: MinerResult dataclass, BaseMiner ABC, session grouping utility.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class MinerResult:
    """Result returned by all miners."""

    pattern_type: str
    patterns: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseMiner(ABC):
    """Abstract base for V2 miners that read from the unified DB."""

    @abstractmethod
    def check_readiness(self, conn: Any) -> bool:
        """Return True if enough data exists for meaningful mining."""

    @abstractmethod
    def mine(self, conn: Any) -> MinerResult:
        """Extract patterns from memory data. Returns empty result on insufficient data."""


def group_into_sessions(
    rows: List[Any],
    gap_ms: int = 7_200_000,
    timestamp_index: int = 0,
) -> List[List[Any]]:
    """Split sorted rows into sessions using a gap boundary.

    Args:
        rows: Sorted rows where each row has a timestamp at timestamp_index.
        gap_ms: Maximum gap in milliseconds before starting a new session (default 2 hours).
        timestamp_index: Index of the timestamp field in each row.

    Returns:
        List of session groups (each a list of rows).
    """
    if not rows:
        return []

    sessions: List[List[Any]] = []
    current: List[Any] = [rows[0]]

    for row in rows[1:]:
        prev_ts = current[-1][timestamp_index]
        curr_ts = row[timestamp_index]
        if curr_ts - prev_ts > gap_ms:
            sessions.append(current)
            current = [row]
        else:
            current.append(row)

    sessions.append(current)
    return sessions


from nima_core.precognition.miners.temporal_markov import TemporalMarkov  # noqa: E402
from nima_core.precognition.miners.sequence_ngram import SequenceNGram  # noqa: E402
from nima_core.precognition.miners.entity_lifecycle import EntityLifecycle  # noqa: E402
from nima_core.precognition.miners.affect_dynamics import AffectDynamics  # noqa: E402

__all__ = [
    "MinerResult",
    "BaseMiner",
    "group_into_sessions",
    "TemporalMarkov",
    "SequenceNGram",
    "EntityLifecycle",
    "AffectDynamics",
]
