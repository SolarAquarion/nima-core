#!/usr/bin/env python3
"""Migration 003: Reconcile entities table with upsert_entity contract.

unified_db.upsert_entity writes to `created_at` and `updated_at` (ISO-8601
TEXT). Older DBs created before commit 2803449 lack these columns, so every
INSERT/UPDATE fails with ``no such column: created_at``. This migration adds
the missing columns and backfills them from first_seen/last_seen so historical
rows have sensible values.

Target database: NIMA_DB_PATH (~/.nima/memory/nima.db)
Does NOT touch memory_graph.db (legacy, left dormant).

Idempotent: checks pragma_table_info for `created_at`; returns
{"skipped": True} when the column is already present. Safe to register in the
nima_schema_version runner — no-op after first successful run.

Usage:
    python -m nima_core.storage.migrations.003_reconcile_entities_schema [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict

from nima_core.config import NIMA_DB_PATH as _NIMA_DB_PATH

logger = logging.getLogger("nima.migrations.003_reconcile_entities_schema")

DEFAULT_DB_PATH = str(_NIMA_DB_PATH)

# Columns upsert_entity requires. Keep nullable — upsert_entity writes on every
# touch, and backfill covers historical rows.
_REQUIRED_COLUMNS = (
    ("created_at", "TEXT"),
    ("updated_at", "TEXT"),
)


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r[1] == column for r in rows)


def migrate(nima_db_path: str = DEFAULT_DB_PATH, dry_run: bool = False) -> Dict[str, Any]:
    """
    Add created_at/updated_at to entities and backfill from first_seen/last_seen.

    Args:
        nima_db_path: Path to nima.db.
        dry_run: If True, runs the full transaction then ROLLBACK.

    Returns:
        Audit dict with keys: skipped, columns_added, rows_backfilled,
        dry_run, committed.
    """
    conn = sqlite3.connect(nima_db_path, timeout=30.0)
    conn.isolation_level = None

    try:
        conn.execute("PRAGMA foreign_keys = ON")

        # ------------------------------------------------------------------
        # Required-table guard — running against a fresh or partially
        # bootstrapped nima.db would otherwise fall through to
        # `ALTER TABLE entities` and crash on `no such table`. Mirrors the
        # same guard in migration 004.
        # ------------------------------------------------------------------
        entities_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities'"
        ).fetchone()
        if not entities_exists:
            return {"skipped": True, "reason": "entities table missing"}

        # ------------------------------------------------------------------
        # Idempotency guard — skip entirely only when both columns exist AND
        # have no NULL values. If either column has NULL rows (e.g. a prior
        # run was interrupted between ALTER and backfill, or another writer
        # inserted rows without timestamps), fall through and re-backfill so
        # the DB self-heals on retry.
        # ------------------------------------------------------------------
        missing = [
            (name, sql_type)
            for name, sql_type in _REQUIRED_COLUMNS
            if not _column_exists(conn, "entities", name)
        ]
        if not missing:
            null_any = conn.execute(
                "SELECT COUNT(*) FROM entities "
                "WHERE created_at IS NULL OR updated_at IS NULL"
            ).fetchone()[0]
            if null_any == 0:
                return {"skipped": True, "reason": "created_at/updated_at already populated"}

        conn.execute("BEGIN IMMEDIATE")
        audit: Dict[str, Any] = {
            "dry_run": dry_run,
            "columns_added": [name for name, _ in missing],
        }

        try:
            # ------------------------------------------------------------------
            # Add missing columns (nullable; backfill fills what we can)
            # ------------------------------------------------------------------
            for name, sql_type in missing:
                conn.execute(f"ALTER TABLE entities ADD COLUMN {name} {sql_type}")

            # ------------------------------------------------------------------
            # Backfill — convert first_seen/last_seen to ISO-8601 UTC text.
            # The column stores a mix of units (10-digit seconds and 13-digit
            # milliseconds) from different historical writers; detect and
            # normalize each row. Rows with NULL get a sentinel based on
            # current time so upsert_entity has something to COALESCE against.
            #
            # Run unconditionally (not only for columns this run added) so a
            # partially-migrated DB with existing-but-NULL cells self-heals.
            # ------------------------------------------------------------------
            # Match the SQL epoch_to_iso format exactly (millisecond precision
            # + 'Z' suffix): isoformat() would emit microseconds + '+00:00',
            # producing a mixed-format column that breaks downstream
            # equality/sort comparisons. strftime + slice is the cleanest way
            # to get the same shape Python-side.
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

            # SQL expression: given an epoch INTEGER in seconds OR milliseconds,
            # return ISO-8601 UTC text or NULL when input is NULL.
            # 10**12 is a safe millisecond/second discriminator: 10**12 seconds
            # is year 33658; any value >= 10**12 must be milliseconds.
            _epoch_to_iso = (
                "strftime("
                "'%Y-%m-%dT%H:%M:%fZ', "
                "CASE WHEN {col} >= 1000000000000 "
                "THEN {col} / 1000.0 ELSE {col} END, "
                "'unixepoch')"
            )

            conn.execute(
                f"""
                UPDATE entities
                SET created_at = COALESCE(
                    created_at,
                    {_epoch_to_iso.format(col="first_seen")},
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
                    {_epoch_to_iso.format(col="last_seen")},
                    {_epoch_to_iso.format(col="first_seen")},
                    created_at,
                    ?
                )
                WHERE updated_at IS NULL
                """,
                (now_iso,),
            )

            audit["rows_backfilled"] = conn.execute(
                "SELECT COUNT(*) FROM entities WHERE created_at IS NOT NULL"
            ).fetchone()[0]

            # ------------------------------------------------------------------
            # Post-migration integrity check — INSIDE transaction so any failure
            # triggers ROLLBACK rather than leaving the DB in a half-migrated state.
            # ------------------------------------------------------------------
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

            # Smoke test: insert and delete a dummy row via the same column set
            # upsert_entity uses. Catches future schema/writer divergence.
            # Delete by lastrowid, never by (name, type), so a real entity
            # that happens to match our sentinel isn't collaterally damaged.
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

            if dry_run:
                conn.execute("ROLLBACK")
                audit["committed"] = False
            else:
                conn.execute("COMMIT")
                audit["committed"] = True

        except Exception:
            conn.execute("ROLLBACK")
            raise

    finally:
        conn.close()

    return audit


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        description="Reconcile entities table with upsert_entity contract"
    )
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to nima.db")
    parser.add_argument(
        "--dry-run", action="store_true", help="Preview without committing"
    )
    args = parser.parse_args()

    result = migrate(nima_db_path=args.db, dry_run=args.dry_run)
    if result.get("skipped"):
        print(f"Skipped: {result['reason']}")
    else:
        prefix = "[DRY RUN] " if args.dry_run else ""
        print(f"{prefix}Reconcile complete: {result}")


if __name__ == "__main__":
    main()
