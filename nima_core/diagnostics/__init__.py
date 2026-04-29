"""nima_core.diagnostics — single source of truth for "is this install healthy".

Doctor.sh, the API server's ``/diagnostics`` endpoint, the install-time gate,
and CI all consume this module. There is exactly one place that decides what
healthy means; everything else renders.

Public API:

  * :class:`Status` and :class:`CheckResult` — uniform check return shape
    (see :mod:`nima_core.diagnostics.types`).
  * :func:`register` — register a check function. Checks self-register at
    import time via the ``@check`` decorator.
  * :func:`registered_checks` — enumerate registered checks (stable order:
    insertion order within category, categories alphabetical).
  * :func:`run_check` — run a single check by name.
  * :func:`run_all` — run every registered check, return a
    :class:`DiagnosticsReport`.

Checks must:

  * Use :func:`nima_core.storage.open_nima_db` for any DB access. Raw
    ``sqlite3.connect`` is forbidden by ``tests/storage/test_no_raw_sqlite_connect.py``.
  * Never raise — wrap with :func:`safe_check` or use the ``@check``
    decorator, which converts unexpected exceptions to ``status=error``.
  * Be idempotent and side-effect-free. A diagnostic that mutates state
    while reporting on it is a bug.
"""
from __future__ import annotations

import logging
import time
import traceback
from typing import Callable, Dict, List, Optional

from .types import CheckResult, DiagnosticsReport, Status

logger = logging.getLogger(__name__)

# Check function signature: takes nothing, returns CheckResult.
CheckFn = Callable[[], CheckResult]

# Registry preserves insertion order so categories appear in the order that
# their first check was registered. Within a category, checks appear in
# registration order.
_REGISTRY: Dict[str, CheckFn] = {}


def register(name: str, fn: CheckFn) -> None:
    """Register a check under a stable dotted ``name``.

    Re-registering an existing name replaces the previous function. This is
    useful for tests that monkeypatch a check; production code should never
    re-register at runtime.
    """
    if not name or "." not in name:
        raise ValueError(
            f"diagnostic name must be a dotted identifier (e.g. 'db.integrity'), got {name!r}"
        )
    _REGISTRY[name] = fn


def check(name: str) -> Callable[[CheckFn], CheckFn]:
    """Decorator: register the decorated function as a diagnostic check.

    The wrapped function still raises on its own bugs in tests, but
    :func:`run_check` and :func:`run_all` always go through :func:`safe_check`
    which converts any escaping exception into a ``status=error`` result.
    """

    def _decorator(fn: CheckFn) -> CheckFn:
        register(name, fn)
        return fn

    return _decorator


def registered_checks() -> List[str]:
    """Return all registered check names in registration order."""
    _ensure_autoregistered()
    return list(_REGISTRY.keys())


def safe_check(name: str, fn: CheckFn) -> CheckResult:
    """Invoke ``fn`` and convert any exception into a ``status=error`` result.

    A check that raises is itself a bug — but it must not take the whole
    diagnostics run down with it. Operators get a clear error result with the
    traceback in ``detail`` so they can file or fix the bug.
    """
    started = time.perf_counter()
    try:
        result = fn()
        elapsed = int((time.perf_counter() - started) * 1000)
        # Preserve the function's reported duration if it set one, otherwise
        # stamp our wall-clock timing on the returned result.
        if result.duration_ms == 0:
            return CheckResult(
                name=result.name,
                category=result.category,
                status=result.status,
                summary=result.summary,
                detail=result.detail,
                fix_hint=result.fix_hint,
                metadata=result.metadata,
                duration_ms=elapsed,
            )
        return result
    except Exception as exc:  # noqa: BLE001 — boundary, see docstring
        elapsed = int((time.perf_counter() - started) * 1000)
        tb = traceback.format_exc(limit=10)
        logger.error("diagnostics check %s raised: %s", name, exc)
        return CheckResult(
            name=name,
            category="diagnostics.internal",
            status=Status.ERROR,
            summary=f"check {name!r} raised {type(exc).__name__}: {exc}",
            detail=tb,
            fix_hint=(
                "This is a bug in the check itself — diagnostics functions "
                "must not raise. File against the diagnostics module."
            ),
            duration_ms=elapsed,
        )


def run_check(name: str) -> CheckResult:
    """Run a single registered check by name.

    Returns a ``status=error`` CheckResult if no such check exists rather
    than raising — keeps the caller's error path uniform.
    """
    _ensure_autoregistered()
    fn = _REGISTRY.get(name)
    if fn is None:
        return CheckResult(
            name=name,
            category="diagnostics.internal",
            status=Status.ERROR,
            summary=f"unknown check: {name!r}",
            detail=f"Registered: {', '.join(sorted(_REGISTRY)) or '(none)'}",
            fix_hint="Use one of the registered names above.",
        )
    return safe_check(name, fn)


def run_all(only: Optional[List[str]] = None) -> DiagnosticsReport:
    """Run every registered check and return a :class:`DiagnosticsReport`.

    ``only`` filters to a specific list of names — useful for running a
    subset from doctor or for quick health probes from the API.
    """
    _ensure_autoregistered()
    started = time.perf_counter()
    names = only if only is not None else registered_checks()
    results = [run_check(n) for n in names]
    elapsed = int((time.perf_counter() - started) * 1000)
    return DiagnosticsReport.from_results(results, duration_ms=elapsed)


# ---------------------------------------------------------------------------
# Lazy autoregistration of built-in check modules.
#
# Built-in checks are registered on first access (via registered_checks,
# run_check, or run_all). We do NOT register at import time because the
# check modules themselves import hard-required dependencies — sqlean,
# sqlite_vec, fastapi, etc. — and `scripts/setup.py` imports this package
# during phase 2 (env scaffolding) BEFORE phase 3 has a chance to install
# those deps. Eager autoregistration would break that bootstrap.
# ---------------------------------------------------------------------------
_AUTOREGISTERED = False


def _autoregister() -> None:
    """Import every built-in check module so its @check decorators run."""
    # Imports are side-effectful: each module's @check decorators populate
    # the registry. We import them here rather than at top level to keep the
    # import graph linear and avoid a cycle if a check ever needs to import
    # from this package.
    from . import db_checks  # noqa: F401
    from . import deps_checks  # noqa: F401
    from . import env_checks  # noqa: F401
    from . import config_checks  # noqa: F401
    from . import federation_checks  # noqa: F401
    from . import llm_checks  # noqa: F401


def _ensure_autoregistered() -> None:
    """Idempotent registration trigger — safe to call repeatedly."""
    global _AUTOREGISTERED
    if _AUTOREGISTERED:
        return
    _autoregister()
    _AUTOREGISTERED = True


__all__ = [
    "Status",
    "CheckResult",
    "DiagnosticsReport",
    "check",
    "register",
    "registered_checks",
    "run_check",
    "run_all",
    "safe_check",
]
