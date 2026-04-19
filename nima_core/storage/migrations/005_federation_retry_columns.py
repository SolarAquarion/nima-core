#!/usr/bin/env python3
"""Migration 005: federation outbox retry columns on memory_nodes.

Adds three columns used by ``sync_daemon._run_push_phase`` to implement
exponential-backoff retry of failed hub pushes:

  * ``federation_retry_count``    — monotonic push-attempt counter.
  * ``federation_next_retry_at``  — unix-ms timestamp of the next eligible retry.
  * ``federation_last_error``     — truncated most-recent push error message.

SQLite does not support ``ALTER TABLE ... ADD COLUMN IF NOT EXISTS`` so we
catch ``OperationalError`` on each ALTER (the driver raises "duplicate
column name" when the column is already present). Combined with the
idempotency_guard short-circuit below, the migration is fully re-runnable.

Usage:
    python -m nima_core.storage.migrations.005_federation_retry_columns [--dry-run]
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional

from .nima_runner import nima_migration, run_migration_cli


_NEW_COLUMNS = (
    ("federation_retry_count", "INTEGER DEFAULT 0"),
    ("federation_next_retry_at", "INTEGER DEFAULT 0"),
    ("federation_last_error", "TEXT"),
)


def _existing_columns(conn: sqlite3.Connection) -> set:
    rows = conn.execute("PRAGMA table_info(memory_nodes)").fetchall()
    return {r[1] for r in rows}


def _guard(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    """Short-circuit when all three columns are already present.

    Intentionally does NOT short-circuit when ``memory_nodes`` is missing.
    That check now lives in ``migrate()`` so a brand-new DB doesn't have
    the version recorded prematurely — when the table is later created
    by ``unified_db._create_schema`` the columns are added there anyway.
    """
    existing = _existing_columns(conn)
    needed = {name for (name, _sql) in _NEW_COLUMNS}
    if needed.issubset(existing):
        return {"skipped": True, "reason": "all retry columns already present"}
    return None


@nima_migration(
    version=5,
    name="federation_retry_columns",
    idempotency_guard=_guard,
)
def migrate(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Add federation_retry_count / _next_retry_at / _last_error to memory_nodes."""
    tbl = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_nodes'"
    ).fetchone()
    if not tbl:
        # memory_nodes not yet created — unified_db._create_schema adds
        # these columns when the table is built, so there's nothing for
        # us to do here. Return skipped so the decorator doesn't raise
        # on an empty body.
        return {"skipped": True, "reason": "memory_nodes not yet created; columns added by schema init"}
    added: list = []
    existing = _existing_columns(conn)
    for col_name, col_sql in _NEW_COLUMNS:
        if col_name in existing:
            continue
        try:
            conn.execute(
                f"ALTER TABLE memory_nodes ADD COLUMN {col_name} {col_sql}"
            )
            added.append(col_name)
        except sqlite3.OperationalError as exc:
            # Only swallow "duplicate column name" — every other
            # OperationalError (lock, corruption, etc.) must surface.
            if "duplicate column" in str(exc).lower():
                pass
            else:
                raise
    return {"columns_added": added}


if __name__ == "__main__":
    run_migration_cli(
        migrate,
        description="Add federation outbox retry columns to memory_nodes",
    )
