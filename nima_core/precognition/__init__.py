"""
NIMA Precognition — Proposal #4: Precognitive Memory Injection
==============================================================

Mine temporal patterns from memory, generate predictions via LLM,
and inject the most relevant precognitions into agent prompts.

v3.0: Refactored with:
- Lazy DB initialization (no eager side effects)
- Circuit breaker pattern for graceful degradation
- Separated context generation from mining logic
- Unified entry points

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
    from .engine import NimaPrecognition
    from .context_generator import ContextGenerator
    from .circuit_breaker import CircuitBreaker, CircuitState
except ImportError:
    from nima_core.precognition.engine import NimaPrecognition
    from nima_core.precognition.context_generator import ContextGenerator
    from nima_core.precognition.circuit_breaker import CircuitBreaker, CircuitState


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
    "NimaPrecognition",
    "ContextGenerator",
    "CircuitBreaker",
    "CircuitState",
    "mine",
    "inject",
]
