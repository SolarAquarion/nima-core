#!/usr/bin/env python3
"""nima.db migration runner — registry + explicit application.

Standalone migrations under ``nima_core/storage/migrations/NNN_*.py`` each
expose a ``migrate(nima_db_path, dry_run)`` function. They are individually
idempotent, but historically each one had to be invoked manually via
``python -m ...``, with no record of which have been applied.

This module centralizes invocation:

  * Registry lists all nima.db migrations in version order.
  * Each successful run is recorded in ``nima_schema_version``.
  * ``get_pending()`` returns migrations whose version isn't recorded yet.
  * ``run()`` applies pending migrations in order and records outcomes.

The version table is created lazily on first touch. No bootstrap required.

Separate from ``manager.MigrationManager`` — that system is DEPRECATED and
targets the legacy graph.sqlite database. This runner targets nima.db and
uses per-migration ``migrate()`` functions rather than raw SQL strings.

Usage:
    from nima_core.storage.migrations.nima_runner import run, get_pending
    pending = get_pending()
    results = run(dry_run=False)
"""
from __future__ import annotations

import importlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

from nima_core.config import NIMA_DB_PATH as _NIMA_DB_PATH

logger = logging.getLogger("nima.migrations.nima_runner")

DEFAULT_DB_PATH = str(_NIMA_DB_PATH)


@dataclass(frozen=True)
class NimaMigration:
    """A standalone nima.db migration identified by version + module path."""

    version: int
    name: str
    module: str  # importable path, e.g. "nima_core.storage.migrations.003_reconcile_entities_schema"

    def load(self) -> Callable[..., Dict[str, Any]]:
        mod = importlib.import_module(self.module)
        return getattr(mod, "migrate")


# ---------------------------------------------------------------------------
# Registry — add new migrations here in version order.
# Numeric prefixes on module filenames require importlib.import_module;
# plain ``from nima_core.storage.migrations.003_... import migrate`` fails
# because ``003_...`` isn't a valid Python identifier.
# ---------------------------------------------------------------------------
_MIGRATIONS: List[NimaMigration] = [
    NimaMigration(
        version=2,
        name="dedup_entities",
        module="nima_core.storage.migrations.002_dedup_entities",
    ),
    NimaMigration(
        version=3,
        name="reconcile_entities_schema",
        module="nima_core.storage.migrations.003_reconcile_entities_schema",
    ),
    NimaMigration(
        version=4,
        name="cleanup_orphans",
        module="nima_core.storage.migrations.004_cleanup_orphans",
    ),
]


def _ensure_version_table(conn: sqlite3.Connection) -> None:
    """Create nima_schema_version if it doesn't exist. Idempotent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nima_schema_version (
            version     INTEGER PRIMARY KEY,
            name        TEXT NOT NULL,
            applied_at  TEXT NOT NULL,
            skipped     INTEGER NOT NULL DEFAULT 0,
            audit_json  TEXT
        )
        """
    )


def _applied_versions(conn: sqlite3.Connection) -> set[int]:
    _ensure_version_table(conn)
    rows = conn.execute("SELECT version FROM nima_schema_version").fetchall()
    return {r[0] for r in rows}


def get_pending(nima_db_path: str = DEFAULT_DB_PATH) -> List[NimaMigration]:
    """Return migrations that haven't been recorded as applied."""
    conn = sqlite3.connect(nima_db_path, timeout=30.0)
    try:
        done = _applied_versions(conn)
    finally:
        conn.close()
    return [m for m in _MIGRATIONS if m.version not in done]


def _record(
    conn: sqlite3.Connection,
    migration: NimaMigration,
    audit: Dict[str, Any],
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO nima_schema_version
        (version, name, applied_at, skipped, audit_json)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            migration.version,
            migration.name,
            datetime.now(timezone.utc).isoformat(),
            1 if audit.get("skipped") else 0,
            json.dumps(audit, default=str),
        ),
    )


def run(
    nima_db_path: str = DEFAULT_DB_PATH,
    dry_run: bool = False,
) -> List[Dict[str, Any]]:
    """
    Apply pending migrations in version order.

    Each migration's own idempotency guard remains authoritative — the version
    table is a speed-up + audit trail, not a replacement. If the version table
    doesn't have a record but the migration's internal guard says "skipped",
    the version table is updated to reflect reality.

    Halts on first exception so partial schema state is never hidden.
    Returns per-migration audit dicts (including ones that returned skipped).

    When dry_run=True, nothing is recorded in nima_schema_version (so a second
    dry-run re-reports the same pending set).
    """
    pending = get_pending(nima_db_path)
    results: List[Dict[str, Any]] = []

    if not pending:
        logger.info("nima.db migrations: up to date")
        return results

    logger.info("nima.db migrations: %d pending", len(pending))

    for migration in pending:
        logger.info(
            "Running migration %03d: %s (dry_run=%s)",
            migration.version,
            migration.name,
            dry_run,
        )
        try:
            audit = migration.load()(nima_db_path=nima_db_path, dry_run=dry_run)
        except Exception as exc:
            logger.error(
                "Migration %03d (%s) failed: %s",
                migration.version,
                migration.name,
                exc,
            )
            raise

        enriched = {"version": migration.version, "name": migration.name, **audit}
        results.append(enriched)

        if not dry_run:
            conn = sqlite3.connect(nima_db_path, timeout=30.0)
            try:
                _record(conn, migration, audit)
                conn.commit()
            finally:
                conn.close()

    return results


def has_pending(nima_db_path: str = DEFAULT_DB_PATH) -> bool:
    """Cheap check for pending migrations — used by connection-open warning."""
    try:
        return bool(get_pending(nima_db_path))
    except Exception:
        # If the DB is corrupt or locked, silently say no — the integrity
        # gate in get_unified_conn will surface the real problem.
        return False
