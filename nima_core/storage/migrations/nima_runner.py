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

import argparse
import functools
import importlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH as _NIMA_DB_PATH

logger = logging.getLogger("nima.migrations.nima_runner")

DEFAULT_DB_PATH = str(_NIMA_DB_PATH)


def _connect(nima_db_path: str, timeout: float = 30.0) -> sqlite3.Connection:
    """Open the nima.db connection used by the migration runner.

    Migrations bodies expect the same custom SQL functions the rest of
    nima_core registers — chiefly ``json_changed_fields`` (used by
    003_reconcile_entities_schema for change auditing). The runner used
    to call ``sqlite3.connect`` directly, which produced a connection
    without those functions and crashed migration 003 on any host
    where 003 hadn't already been applied:

        sqlite3.OperationalError: no such function: json_changed_fields

    Centralize connection-opening here so every migration site picks up
    the function registrations. Mirrors the registration block in
    ``nima_core.storage.open.open_nima_db``; we don't import the full
    ``open_nima_db`` because it pulls in unified_db and would cause an
    import cycle when the runner is invoked from ``api.server`` lifespan.
    """
    conn = sqlite3.connect(nima_db_path, timeout=timeout)
    try:
        from nima_core.storage.open import _json_changed_fields
        conn.create_function("json_changed_fields", 2, _json_changed_fields)
    except (ImportError, sqlite3.Error) as exc:
        # Fail fast. `json_changed_fields` is REQUIRED for any migration
        # whose body inserts/updates a row that fires a versioning
        # trigger (production triggers reference it directly). Silently
        # swallowing the failure here just defers the crash to the
        # migration body's first INSERT — which is exactly the opaque
        # cross-host divergence this helper was added to eliminate.
        # Close the half-set-up connection so the caller doesn't get a
        # connection in an inconsistent state.
        conn.close()
        raise RuntimeError(
            f"nima_runner._connect({nima_db_path!r}): failed to register "
            f"json_changed_fields"
        ) from exc
    return conn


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
    NimaMigration(
        version=5,
        name="federation_retry_columns",
        module="nima_core.storage.migrations.005_federation_retry_columns",
    ),
    NimaMigration(
        version=6,
        name="drop_knowledge_relations",
        module="nima_core.storage.migrations.006_drop_knowledge_relations",
    ),
    NimaMigration(
        version=7,
        name="merge_memory_graph",
        module="nima_core.storage.migrations.007_merge_memory_graph",
    ),
    NimaMigration(
        version=8,
        name="follow_up_items",
        module="nima_core.storage.migrations.008_follow_up_items",
    ),
    NimaMigration(
        version=9,
        name="normalize_extraction_status",
        module="nima_core.storage.migrations.009_normalize_extraction_status",
    ),
    # Versions 10 and 11 were bot-specific (migrate_lilu_to_pinky,
    # setup_agent_user_groups with hardcoded pinky↔claude-code grants).
    # Removed in favor of `scripts/setup_sibling_namespaces.py` which
    # configures these per-install for any bot.
    #
    # The version numbers stay PERMANENTLY RESERVED — do NOT reuse them
    # for new migrations. Existing DBs that ran 010/011 before they were
    # removed have rows in `nima_schema_version` for versions 10 and 11.
    # If a future migration claims one of those slots, `get_pending()`
    # will see version=N already in the version table and silently skip
    # it on every previously-seeded DB. The new migration would then run
    # on greenfield installs but never on pre-existing ones — a corruption
    # mode that would only surface when behavior diverges between old
    # and new deployments. New migrations must use version >= 13.
    NimaMigration(
        version=12,
        name="normalize_affective_tags_column",
        module="nima_core.storage.migrations.012_normalize_affective_tags_column",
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


def get_pending(
    nima_db_path: str = DEFAULT_DB_PATH,
    *,
    conn: Optional[Any] = None,
) -> List[NimaMigration]:
    """Return migrations that haven't been recorded as applied.

    Parameters
    ----------
    nima_db_path
        Path to nima.db. Ignored when *conn* is supplied.
    conn
        Optional existing database connection to reuse. When supplied,
        no new connection is opened, avoiding a secondary connection
        that would trigger a WAL checkpoint on close and corrupt the
        WAL write path of the primary connection.
    """
    if conn is not None:
        done = _applied_versions(conn)
        # Do NOT commit — caller owns the transaction boundary.
        return [m for m in _MIGRATIONS if m.version not in done]

    _conn = _connect(nima_db_path, timeout=30.0)
    try:
        done = _applied_versions(_conn)
        _conn.commit()
    finally:
        _conn.close()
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
            conn = _connect(nima_db_path, timeout=30.0)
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


# ---------------------------------------------------------------------------
# Decorator + CLI helper — scaffold factored out of NNN_*.py migration files.
# ---------------------------------------------------------------------------

IdempotencyGuard = Callable[[sqlite3.Connection], Optional[Dict[str, Any]]]
MigrationBody = Callable[[sqlite3.Connection], Optional[Dict[str, Any]]]


def nima_migration(
    *,
    version: int,
    name: str,
    idempotency_guard: Optional[IdempotencyGuard] = None,
) -> Callable[[MigrationBody], Callable[..., Dict[str, Any]]]:
    """Wrap a migration body with connection + transaction + dry-run scaffolding.

    The wrapped body receives an open connection already inside
    ``BEGIN IMMEDIATE`` with ``PRAGMA foreign_keys = ON``, and may return a
    partial audit dict that's merged into the final result. The decorator
    handles:

      * opening and closing the connection (timeout=30s, manual isolation),
      * the ``idempotency_guard`` — a function taking the connection and
        returning either ``None`` (proceed) or an audit dict (skip). The
        returned dict should include ``{"skipped": True, "reason": ...}``.
      * ``BEGIN IMMEDIATE`` → ``COMMIT`` on success, ``ROLLBACK`` on exception,
      * ``dry_run``: ``ROLLBACK`` instead of ``COMMIT``; sets ``committed=False``,
      * envelope keys (``dry_run``, ``committed``) in the audit dict.

    Usage::

        def _already_applied(conn):
            if _column_exists(conn, "entities", "created_at"):
                return {"skipped": True, "reason": "column already present"}
            return None

        @nima_migration(
            version=3,
            name="reconcile_entities_schema",
            idempotency_guard=_already_applied,
        )
        def migrate(conn):
            conn.execute("ALTER TABLE entities ADD COLUMN created_at TEXT")
            return {"columns_added": ["created_at"]}
    """
    def decorator(body: MigrationBody) -> Callable[..., Dict[str, Any]]:
        @functools.wraps(body)
        def migrate(
            nima_db_path: str = DEFAULT_DB_PATH,
            dry_run: bool = False,
        ) -> Dict[str, Any]:
            conn = _connect(nima_db_path, timeout=30.0)
            conn.isolation_level = None
            try:
                conn.execute("PRAGMA foreign_keys = ON")

                if idempotency_guard is not None:
                    guard_result = idempotency_guard(conn)
                    if guard_result:
                        return guard_result

                conn.execute("BEGIN IMMEDIATE")
                audit: Dict[str, Any] = {"dry_run": dry_run}
                try:
                    body_audit = body(conn) or {}
                    audit.update(body_audit)

                    if dry_run:
                        conn.execute("ROLLBACK")
                        audit["committed"] = False
                    else:
                        conn.execute("COMMIT")
                        audit["committed"] = True
                except Exception:
                    conn.execute("ROLLBACK")
                    raise

                return audit
            finally:
                conn.close()

        # Expose metadata for the registry + tests.
        migrate.nima_migration_version = version  # type: ignore[attr-defined]
        migrate.nima_migration_name = name  # type: ignore[attr-defined]
        return migrate

    return decorator


def run_migration_cli(
    migrate_fn: Callable[..., Dict[str, Any]],
    *,
    description: str,
) -> None:
    """Small CLI wrapper for a single migration module's ``__main__`` block.

    Replaces ~15 lines of argparse + print scaffolding per file with a
    2-line invocation::

        if __name__ == "__main__":
            run_migration_cli(migrate, description="Reconcile entities schema")
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to nima.db")
    parser.add_argument(
        "--dry-run", action="store_true", help="Preview without committing"
    )
    args = parser.parse_args()

    result = migrate_fn(nima_db_path=args.db, dry_run=args.dry_run)
    if result.get("skipped"):
        print(f"Skipped: {result.get('reason', 'already applied')}")
    else:
        prefix = "[DRY RUN] " if args.dry_run else ""
        print(f"{prefix}{result}")
