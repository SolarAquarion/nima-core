"""Shared types for the diagnostics subsystem.

Diagnostics deliberately does not raise — every check returns a
:class:`CheckResult`. Errors caught while running a check are converted into
``status='error'`` results so callers always see a uniform aggregate, never a
partially-rendered traceback. That is the only way doctor.sh, the
``/diagnostics`` HTTP endpoint, and CI gates can share one decision surface.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Tuple


# Empty immutable mapping reused as the default for CheckResult.metadata —
# avoids per-instance dict allocation when checks have no metadata.
_EMPTY_METADATA: Mapping[str, Any] = MappingProxyType({})


class Status(str, Enum):
    """Check outcome.

    ``ok`` — the check passed. No operator action required.
    ``warn`` — degraded state but operational. Fix recommended, not blocking.
    ``error`` — broken. Blocks ``--strict`` runs and HTTP returns 503.
    ``skip`` — check did not apply (e.g. federation checks when role=disabled).
        Skipped checks are reported but never count toward the strict gate.
    """

    OK = "ok"
    WARN = "warn"
    ERROR = "error"
    SKIP = "skip"

    def is_failure(self) -> bool:
        """True for statuses that should fail a strict gate."""
        return self is Status.ERROR


@dataclass(frozen=True)
class CheckResult:
    """The result of running a single diagnostic check.

    Genuinely immutable: ``frozen=True`` blocks attribute reassignment, and
    ``metadata`` is normalized to a :class:`MappingProxyType` view in
    ``__post_init__`` so callers cannot mutate the underlying dict either.
    Concurrency: diagnostics may parallelize in future, and a "frozen" result
    that exposes a mutable dict is a footgun the caller doesn't expect.
    """

    name: str
    """Stable dotted identifier, e.g. ``db.integrity`` or ``env.required``."""

    category: str
    """Coarse grouping for presentation, e.g. ``database`` or ``environment``."""

    status: Status
    """Outcome — see :class:`Status`."""

    summary: str
    """Single-line human-readable headline (≤80 chars recommended)."""

    detail: Optional[str] = None
    """Multi-line explanation, surfaced when status != ok."""

    fix_hint: Optional[str] = None
    """Actionable next step. Shown verbatim by doctor under failures."""

    metadata: Mapping[str, Any] = field(default_factory=lambda: _EMPTY_METADATA)
    """Structured payload (pragma values, counts, etc.). Read-only view."""

    duration_ms: int = 0
    """Wall-clock duration of the check, for slow-check diagnosis."""

    def __post_init__(self) -> None:
        # Normalize metadata to a read-only view. Callers can pass a regular
        # dict for ergonomics; we copy it once and seal it so mutating the
        # original after construction does not also mutate the result.
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a JSON-safe dict."""
        return {
            "name": self.name,
            "category": self.category,
            "status": self.status.value,
            "summary": self.summary,
            "detail": self.detail,
            "fix_hint": self.fix_hint,
            "metadata": dict(self.metadata),
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True)
class DiagnosticsReport:
    """Aggregate of all checks run in one pass.

    The aggregate counts are computed once and frozen so consumers see a
    consistent view even if they iterate ``checks`` separately.
    """

    # Tuple instead of list — frozen=True alone leaves a list mutable, so a
    # caller could shrink/extend report.checks and make the cached counts
    # diverge from the actual contents. Using a tuple at construction time
    # is the cheapest way to actually enforce the immutability contract.
    checks: Tuple[CheckResult, ...]
    ok_count: int
    warn_count: int
    error_count: int
    skip_count: int
    duration_ms: int

    @classmethod
    def from_results(
        cls, results: List[CheckResult], duration_ms: int
    ) -> "DiagnosticsReport":
        """Build a report by tallying ``results``."""
        counts: Dict[Status, int] = {s: 0 for s in Status}
        for r in results:
            counts[r.status] += 1
        return cls(
            checks=tuple(results),
            ok_count=counts[Status.OK],
            warn_count=counts[Status.WARN],
            error_count=counts[Status.ERROR],
            skip_count=counts[Status.SKIP],
            duration_ms=duration_ms,
        )

    @property
    def has_errors(self) -> bool:
        """True iff any check returned ``error`` (the strict-gate predicate)."""
        return self.error_count > 0

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a stable JSON-safe shape (schema version 1)."""
        return {
            "version": 1,
            "ok": self.ok_count,
            "warn": self.warn_count,
            "error": self.error_count,
            "skip": self.skip_count,
            "duration_ms": self.duration_ms,
            "checks": [c.to_dict() for c in self.checks],
        }


__all__ = ["Status", "CheckResult", "DiagnosticsReport"]
