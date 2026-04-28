"""pg_with_sqlite_fallback — shared PG→SQLite degradation utility.

Centralises the try-PG / warn / open-unified-conn / call-sqlite pattern
that every hub endpoint repeats. New endpoints should use this instead
of inlining the pattern manually.

Usage (functional):

    rows = pg_with_sqlite_fallback(
        pg_fn=lambda: pg_storage.get_user_groups_pg(user_id),
        sqlite_fn=lambda conn: [
            r[0] for r in conn.execute(
                "SELECT group_namespace FROM user_groups WHERE user_id=?",
                (user_id,),
            ).fetchall()
        ],
        warn_label="groups",
    )

Usage (decorator):

    @pg_fallback(
        sqlite_fn=lambda conn, req, claims: _sqlite_retrieve(conn, req, claims),
        warn_label="retrieve",
    )
    def _retrieve_pg(req, claims):
        return pg_storage.retrieve_memories_pg(...)
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Callable, Optional, TypeVar

logger = logging.getLogger(__name__)

# Re-raise these exception types instead of silently degrading to SQLite.
# psycopg2.Error is the base class for all psycopg2 DB errors — adding it
# here ensures data-integrity failures (UniqueViolation, ForeignKeyViolation,
# etc.) propagate rather than being swallowed by the fallback path.
# The try/except guard handles leaf-only deployments where psycopg2 is absent.
_RERAISE_TYPES: tuple = (TypeError, ValueError, AssertionError)
try:
    import psycopg2
    _RERAISE_TYPES = _RERAISE_TYPES + (psycopg2.Error,)
except ImportError:
    pass  # psycopg2 not installed; hub-only code path

R = TypeVar("R")


def pg_with_sqlite_fallback(
    pg_fn: Callable[[], R],
    sqlite_fn: Callable[[Any], R],
    warn_label: str = "",
) -> R:
    """Call pg_fn(); on any exception open a unified conn and call sqlite_fn(conn).

    Args:
        pg_fn:       Zero-arg callable that performs the PG operation.
        sqlite_fn:   One-arg callable that receives an open unified conn
                     and performs the SQLite fallback operation.
        warn_label:  Short label for the warning log line (e.g. "groups").

    Returns:
        The return value of pg_fn on success, or sqlite_fn(conn) on failure.
    """
    try:
        return pg_fn()
    except Exception as exc:
        if isinstance(exc, _RERAISE_TYPES):
            raise
        logger.warning(
            "[%s] PG failed, falling back to SQLite: %s",
            warn_label or "pg_fallback",
            exc,
        )
        from nima_core.storage.unified_db import get_unified_conn
        from nima_core.config import NIMA_DB_PATH

        conn = get_unified_conn(str(NIMA_DB_PATH))
        try:
            return sqlite_fn(conn)
        finally:
            conn.close()


def pg_fallback(
    sqlite_fn: Callable[..., Any],
    warn_label: str = "",
) -> Callable:
    """Decorator factory: wrap a PG function with a SQLite fallback.

    The decorated function's args/kwargs are forwarded to both pg_fn
    and sqlite_fn. sqlite_fn receives a unified conn as its first
    argument, followed by the same args/kwargs.

    Example:

        @pg_fallback(sqlite_fn=_sqlite_groups, warn_label="groups")
        def _pg_groups(user_id: str) -> list:
            return pg_storage.get_user_groups_pg(user_id)

        def _sqlite_groups(conn, user_id: str) -> list:
            return [r[0] for r in conn.execute(..., (user_id,)).fetchall()]
    """
    def _decorator(pg_fn: Callable) -> Callable:
        label = warn_label or pg_fn.__name__

        @functools.wraps(pg_fn)
        def _wrapper(*args: Any, **kwargs: Any) -> Any:
            return pg_with_sqlite_fallback(
                pg_fn=lambda: pg_fn(*args, **kwargs),
                sqlite_fn=lambda conn: sqlite_fn(conn, *args, **kwargs),
                warn_label=label,
            )

        return _wrapper

    return _decorator
