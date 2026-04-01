"""
NIMA Precognition — Proposal #4: Precognitive Memory Injection
==============================================================

Mine temporal patterns from memory, generate predictions via LLM,
and inject the most relevant precognitions into agent prompts.

v4.0: Fully decoupled architecture with separated concerns:
- PatternMiner: Pattern extraction (DB reads only)
- PrecognitionPredictor: LLM generation (pure function)
- PrecognitionStorage: Persistence (writes only)
- ContextGenerator: Prompt formatting
- CircuitBreaker: Graceful degradation
- NimaPrecognition: Thin orchestration layer

Usage:
    from nima_core.precognition import NimaPrecognition, mine

    # Mine patterns and generate predictions (run daily/weekly)
    result = mine()  # Canonical entry point

    # Or use the class directly
    with NimaPrecognition() as pc:
        enriched_prompt = pc.inject("Write a research summary")
        print(enriched_prompt)
"""

from __future__ import annotations

from typing import Any, Dict

try:
    from .circuit_breaker import CircuitBreaker, CircuitState
    from .context_generator import ContextGenerator
    from .engine import NimaPrecognition
    from .miner import PatternMiner
    from .predictor import PrecognitionPredictor, filter_patterns
    from .storage import PrecognitionStorage
except ImportError:
    from nima_core.precognition.circuit_breaker import CircuitBreaker, CircuitState
    from nima_core.precognition.context_generator import ContextGenerator
    from nima_core.precognition.engine import NimaPrecognition
    from nima_core.precognition.miner import PatternMiner
    from nima_core.precognition.predictor import PrecognitionPredictor, filter_patterns
    from nima_core.precognition.storage import PrecognitionStorage


def mine(**kwargs: Any) -> Dict[str, Any]:
    """Run the precognition mining cycle for cron-style callers.

    This is the canonical external entry point. It handles
    initialization, execution, and cleanup automatically.

    Args:
        **kwargs: Passed to NimaPrecognition constructor

    Returns:
        Dict with status, patterns mined, predictions generated, etc.
    """
    with NimaPrecognition(**kwargs) as pc:
        return pc.run_mining_cycle()


def inject(task: str, **kwargs: Any) -> str:
    """Inject precognitive context into a task prompt.

    Convenience function for one-off injections without managing
    the precognition lifecycle.

    Args:
        task: The task/prompt to enrich
        **kwargs: Passed to NimaPrecognition constructor

    Returns:
        Enriched prompt with precognitive context
    """
    with NimaPrecognition(**kwargs) as pc:
        return pc.inject(task)


__all__ = [
    # Core orchestration
    "NimaPrecognition",
    # Entry points
    "mine",
    "inject",
    # Components (for advanced usage)
    "PatternMiner",
    "PrecognitionPredictor",
    "PrecognitionStorage",
    "ContextGenerator",
    "CircuitBreaker",
    "CircuitState",
    "filter_patterns",
]
