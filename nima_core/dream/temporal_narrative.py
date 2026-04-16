"""Temporal Narrative Synthesis (re-export shim).

The canonical implementation has moved to nima_core/cognition/temporal_narrative.py
to satisfy the dream-sink architectural rule: no module outside nima_core/dream/ may
import from nima_core.dream.*.

External code must import directly from nima_core.cognition.temporal_narrative.
This shim exists so that nima_core/dream/__init__.py's relative import continues
to work without modification.
"""
# Re-export everything from the canonical location in cognition.
from nima_core.cognition.temporal_narrative import (  # noqa: F401
    TemporalNarrativeSynthesizer,
    NarrativeArc,
    NarrativeBeat,
    synthesize_temporal_narrative,
    lobe,
    lobes_for_domains,
    build_timeline,
    detect_arc_type,
    dominant_emotion,
    LOBE_MAP,
)

__all__ = [
    "TemporalNarrativeSynthesizer",
    "NarrativeArc",
    "NarrativeBeat",
    "synthesize_temporal_narrative",
    "lobe",
    "lobes_for_domains",
    "build_timeline",
    "detect_arc_type",
    "dominant_emotion",
    "LOBE_MAP",
]
