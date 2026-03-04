"""
NIMA Core — Storage Layer
==========================

Provides cognitive memory primitives for ACT-R temporal decay and
Hebbian associative learning.

Modules
-------
temporal_decay
    ACT-R base-level activation scorer.  Tracks access history and
    computes activation scores using the formula B_i = ln(Σ t_j^(-d)).

hebbian_updater
    Hebbian edge-weight manager for the memory graph.  Strengthens
    associations between co-activated memories and decays unused edges.

Typical import::

    from storage.temporal_decay  import ACTRDecayScorer
    from storage.hebbian_updater import HebbianGraphUpdater
"""

from .temporal_decay  import ACTRDecayScorer
from .hebbian_updater import HebbianGraphUpdater

__all__ = ["ACTRDecayScorer", "HebbianGraphUpdater"]
