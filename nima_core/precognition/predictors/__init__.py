"""Predictors - Generate predictions from mined patterns.

V2 predictor registry and shared types.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

from .affect_trajectory import AffectTrajectory
from .cascade import CascadePredictor
from .hebbian_spreader import HebbianSpreader


@dataclass
class PredictionResult:
    """Output from a predictor."""

    source: str
    predictions: List[Dict[str, Any]] = field(default_factory=list)
    weight: float = 0.5


__all__ = [
    "PredictionResult",
    "CascadePredictor",
    "HebbianSpreader",
    "AffectTrajectory",
]
