"""NIMA Precognition — Retrospective scanner that surfaces unresolved threads.

Usage:
    from nima_core.precognition import NimaPrecognition, mine, inject

    result = mine()                    # cron: scan + store follow-up items
    briefing = inject("")              # session start: get briefing string
"""
from __future__ import annotations

from typing import Any, Dict

from .circuit_breaker import CircuitBreaker, CircuitState
from .context_generator import ContextGenerator, get_session_briefing
from .engine import NimaPrecognition
from .retrospective_scanner import RetrospectiveScanner
from .storage import FollowUpStore, PrecognitionStorage


def mine(**kwargs: Any) -> Dict[str, Any]:
    """Run the retrospective scan cycle (cron entry point)."""
    with NimaPrecognition(**kwargs) as pc:
        return pc.run_mining_cycle()


def inject(task: str, **kwargs: Any) -> str:
    """Return session briefing + task, or task unchanged if nothing to surface."""
    with NimaPrecognition(**kwargs) as pc:
        return pc.inject(task)


__all__ = [
    "NimaPrecognition",
    "mine",
    "inject",
    "RetrospectiveScanner",
    "FollowUpStore",
    "PrecognitionStorage",
    "ContextGenerator",
    "get_session_briefing",
    "CircuitBreaker",
    "CircuitState",
]
