#!/usr/bin/env python3
"""Migration 003: Reconcile entities table with upsert_entity contract.

unified_db.upsert_entity writes to ``created_at`` and ``updated_at`` (ISO-8601
TEXT). Older DBs created before commit 2803449 lack these columns, so every
INSERT/UPDATE fails with ``no such column: created_at``. This migration adds
the missing columns and backfills them from first_seen/last_seen so historical
rows have sensible values.

Idempotent and self-healing via the ``idempotency_guard`` — skips only when
both columns exist AND every row has them populated. If either column has
NULL cells (e.g. a prior run was interrupted between ALTER and backfill, or
another writer inserted rows without timestamps), the migration re-enters
and backfills whatever is missing. Also skips cleanly when the ``entities``
table doesn't exist yet (brand-new DB).

Usage:
    python -m nima_core.storage.migrations.003_reconcile_entities_schema [--dry-run]
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .nima_runner import nima_migration, run_migration_cli

# Columns upsert_entity requires. Nullable — upsert_entity writes on every
# touch, and the backfill below covers historical rows.
_REQUIRED_COLUMNS = (
    ("created_at", "TEXT"),
    ("updated_at", "TEXT"),
)


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r[1] == column for r in rows)


def _guard(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    """Skip conditions, in order of precedence:
    1. entities table doesn't exist yet (brand-new DB) — nothing to do.
    2. Both columns exist AND are fully populated — fully done.
    Otherwise fall through so the migration body can ALTER and/or
    re-backfill — this is what makes it self-healing after a partial
    previous run."""
    entities_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities'"
    ).fetchone()
    if not entities_exists:
        return {"skipped": True, "reason": "entities table missing"}

    both_present = all(_column_exists(conn, "entities", c) for c, _ in _REQUIRED_COLUMNS)
    if not both_present:
        return None
    null_any = conn.execute(
        "SELECT COUNT(*) FROM entities "
        "WHERE created_at IS NULL OR updated_at IS NULL"
    ).fetchone()[0]
    if null_any == 0:
        return {"skipped": True, "reason": "created_at/updated_at already populated"}
    return None


# SQL expression: given an epoch INTEGER in seconds OR milliseconds, return
# ISO-8601 UTC text or NULL when input is NULL. 10**12 is a safe
# millisecond/second discriminator — 10**12 seconds is year 33658, so any
# value >= 10**12 must be milliseconds. The column stores a mix of units
# from different historical writers; this detects per-row.
_EPOCH_TO_ISO = (
    "strftime("
    "'%Y-%m-%dT%H:%M:%fZ', "
    "CASE WHEN {col} >= 1000000000000 "
    "THEN {col} / 1000.0 ELSE {col} END, "
    "'unixepoch')"
)


@nima_migration(
    version=3,
    name="reconcile_entities_schema",
    idempotency_guard=_guard,
)
def migrate(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Add created_at/updated_at and backfill from first_seen/last_seen."""
    missing = [
        (name, sql_type)
        for name, sql_type in _REQUIRED_COLUMNS
        if not _column_exists(conn, "entities", name)
    ]

    for name, sql_type in missing:
        conn.execute(f"ALTER TABLE entities ADD COLUMN {name} {sql_type}")

    # Match the SQL _EPOCH_TO_ISO format exactly (millisecond precision
    # + 'Z' suffix). isoformat() would emit microseconds + '+00:00',
    # producing a mixed-format column; strftime + slice is the cleanest
    # way to get the same shape Python-side.
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    # Run backfill unconditionally (not only for columns this run added) so
    # a partially-migrated DB with existing-but-NULL cells self-heals on
    # retry. COALESCE preserves any pre-existing value first.
    conn.execute(
        f"""
        UPDATE entities
        SET created_at = COALESCE(
            created_at,
            {_EPOCH_TO_ISO.format(col="first_seen")},
            ?
        )
        WHERE created_at IS NULL
        """,
        (now_iso,),
    )

    conn.execute(
        f"""
        UPDATE entities
        SET updated_at = COALESCE(
            updated_at,
            {_EPOCH_TO_ISO.format(col="last_seen")},
            {_EPOCH_TO_ISO.format(col="first_seen")},
            created_at,
            ?
        )
        WHERE updated_at IS NULL
        """,
        (now_iso,),
    )

    rows_backfilled = conn.execute(
        "SELECT COUNT(*) FROM entities WHERE created_at IS NOT NULL"
    ).fetchone()[0]

    # Post-migration checks — inside the transaction so any violation triggers
    # ROLLBACK rather than leaving the DB in a half-migrated state.
    null_created = conn.execute(
        "SELECT COUNT(*) FROM entities WHERE created_at IS NULL"
    ).fetchone()[0]
    null_updated = conn.execute(
        "SELECT COUNT(*) FROM entities WHERE updated_at IS NULL"
    ).fetchone()[0]
    if null_created or null_updated:
        raise RuntimeError(
            f"Backfill incomplete — NULL created_at: {null_created}, "
            f"NULL updated_at: {null_updated}"
        )

    # Smoke test: insert + delete a dummy row via the same column set
    # upsert_entity uses. Catches future schema/writer divergence. Delete
    # by lastrowid, never by (name, type), so a real entity that happens
    # to match our sentinel isn't collaterally damaged.
    cur = conn.execute(
        """
        INSERT INTO entities
        (name, type, attributes, first_seen, last_seen, occurrence_count,
         created_at, updated_at)
        VALUES (?, ?, NULL, ?, ?, 1, ?, ?)
        """,
        ("__migration_003_smoke__", "__smoke__", 0, 0, now_iso, now_iso),
    )
    conn.execute("DELETE FROM entities WHERE id = ?", (cur.lastrowid,))

    return {
        "columns_added": [n for n, _ in missing],
        "rows_backfilled": rows_backfilled,
    }


if __name__ == "__main__":
    run_migration_cli(
        migrate,
        description="Reconcile entities table with upsert_entity contract",
    )
