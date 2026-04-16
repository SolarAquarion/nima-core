#!/usr/bin/env python3
"""
Migrate NIMA live data from graph.sqlite → nima.db (unified DB).

What migrates:
  - memory_nodes (text, metadata, timestamps, importance, affect — NOT embeddings)
  - memory_edges (relationships)
  - nima_sessions (if table exists in source)
  - nima_dream_runs (if table exists in source)
  - nima_pruner_runs (if table exists in source)

What does NOT migrate:
  - Old Voyage AI embeddings (wrong dimensions — will be re-embedded at 768D by backfill)
  - memories_vec virtual table (rebuilt by Migration 7 at float[768])

Safety:
  - Non-destructive: graph.sqlite is NEVER modified or deleted
  - Idempotent: INSERT OR IGNORE on memory_nodes(id)
  - Dry-run mode: --dry-run flag shows what would happen without writing
  - Progress: prints row counts per table
"""

from __future__ import annotations

import argparse
import importlib.util as _ilu
import os
import sqlite3
import sys
from pathlib import Path
from typing import Optional

# ── Resolve nima_core on path ─────────────────────────────────────────────────
_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPTS_DIR, ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nima_core.storage.migration_manager import run_all_migrations  # noqa: E402

# Import init_database to bootstrap the base schema (memory_nodes etc.)
# init_db lives in scripts/ — import via importlib (not a package)
_init_db_path = os.path.join(_SCRIPTS_DIR, "init_db.py")
_spec = _ilu.spec_from_file_location("init_db", _init_db_path)
_init_db_mod = _ilu.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(_init_db_mod)  # type: ignore[union-attr]
init_database = _init_db_mod.init_database

# ── Defaults ──────────────────────────────────────────────────────────────────
_NIMA_MEMORY_DIR = (
    Path(os.environ.get("NIMA_DATA_DIR", os.path.expanduser("~/.nima"))) / "memory"
)
DEFAULT_SOURCE_DB = str(_NIMA_MEMORY_DIR / "graph.sqlite")
DEFAULT_TARGET_DB = str(_NIMA_MEMORY_DIR / "nima.db")


# ── Helpers ───────────────────────────────────────────────────────────────────


def get_table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """Return list of column names for a table."""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [row[1] for row in rows]


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    """Return True if table exists in the database."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def migrate_table(
    src: sqlite3.Connection,
    dst: sqlite3.Connection,
    table: str,
    skip_cols: Optional[set[str]] = None,
    dry_run: bool = False,
) -> dict[str, int]:
    """
    Migrate all rows from src.table → dst.table.

    Uses INSERT OR IGNORE for idempotency.
    Columns in skip_cols are excluded (e.g. old-dim embeddings).

    Returns dict with keys: total, inserted, skipped, errors.
    """
    stats: dict[str, int] = {"total": 0, "inserted": 0, "skipped": 0, "errors": 0}

    if not table_exists(src, table):
        print(f"  ⚠️  Source has no '{table}' table — skipping.")
        return stats

    if not table_exists(dst, table):
        print(f"  ⚠️  Target has no '{table}' table — skipping (run migrations first).")
        return stats

    skip_cols = skip_cols or set()

    src_cols = get_table_columns(src, table)
    dst_cols = set(get_table_columns(dst, table))

    # Use columns present in both src and dst, minus skip_cols
    cols = [c for c in src_cols if c not in skip_cols and c in dst_cols]
    if not cols:
        print(f"  ⚠️  No compatible columns for '{table}' — skipping.")
        return stats

    col_list = ", ".join(cols)
    placeholders = ", ".join("?" * len(cols))
    insert_sql = f"INSERT OR IGNORE INTO {table} ({col_list}) VALUES ({placeholders})"

    rows = src.execute(f"SELECT {col_list} FROM {table}").fetchall()
    stats["total"] = len(rows)

    if dry_run:
        print(f"  [dry-run] Would insert up to {stats['total']} rows into '{table}'")
        return stats

    for row in rows:
        try:
            cursor = dst.execute(insert_sql, row)
            if cursor.rowcount == 1:
                stats["inserted"] += 1
            else:
                stats["skipped"] += 1
        except sqlite3.Error as exc:
            stats["errors"] += 1
            print(f"  ❌ Error on row in '{table}': {exc}")

    dst.commit()
    return stats


def migrate_entities(
    src: sqlite3.Connection,
    dst: sqlite3.Connection,
    dry_run: bool = False,
) -> dict[str, int]:
    """
    Migrate entities from legacy schema to canonical schema.

    Legacy schema: id, name, type, properties_json, created_at, updated_at
    Canonical schema: id, name, type, attributes, first_seen, last_seen,
                      occurrence_count, workspace_path
    """
    stats = {"total": 0, "inserted": 0, "skipped": 0, "errors": 0}

    if not table_exists(src, "entities"):
        print("  ⚠️  Source has no 'entities' table — skipping.")
        return stats

    if not table_exists(dst, "entities"):
        print("  ⚠️  Target has no 'entities' table — run init_db first.")
        return stats

    src_cols = get_table_columns(src, "entities")
    has_legacy_schema = "properties_json" in src_cols and "created_at" in src_cols
    _has_canonical_schema = "first_seen" in src_cols

    if not has_legacy_schema:
        print("  ⚠️  Source entities table not in expected legacy format — skipping.")
        return stats

    rows = src.execute(
        "SELECT id, name, type, properties_json, created_at, updated_at FROM entities"
    ).fetchall()
    stats["total"] = len(rows)

    if dry_run:
        print(f"  [dry-run] Would migrate {stats['total']} entities")
        return stats

    import time

    for row in rows:
        try:
            entity_id, name, entity_type, props_json, created_at, updated_at = row

            # Transform: properties_json -> attributes
            attributes = props_json if props_json else "{}"

            # Transform: created_at/updated_at (TEXT ISO) -> first_seen/last_seen (INTEGER epoch ms)
            def iso_to_epoch_ms(iso_str):
                if not iso_str:
                    return int(time.time() * 1000)
                try:
                    from datetime import datetime

                    dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
                    return int(dt.timestamp() * 1000)
                except Exception:
                    return int(time.time() * 1000)

            first_seen = iso_to_epoch_ms(created_at)
            last_seen = iso_to_epoch_ms(updated_at)

            # Insert into canonical schema
            dst.execute(
                """
                INSERT OR IGNORE INTO entities
                (id, name, type, attributes, first_seen, last_seen, occurrence_count, workspace_path)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entity_id,
                    name,
                    entity_type,
                    attributes,
                    first_seen,
                    last_seen,
                    1,
                    None,
                ),
            )
            stats["inserted"] += 1
        except Exception as exc:
            stats["errors"] += 1
            print(f"  ❌ Error migrating entity {row[0]}: {exc}")

    dst.commit()
    return stats


def migrate_hebbian_edges(
    src: sqlite3.Connection,
    dst: sqlite3.Connection,
    dry_run: bool = False,
) -> dict[str, int]:
    """Migrate hebbian_edges (co-activation patterns) if they exist."""
    stats = {"total": 0, "inserted": 0, "skipped": 0, "errors": 0}

    if not table_exists(src, "hebbian_edges"):
        print("  ⚠️  Source has no 'hebbian_edges' table — skipping.")
        return stats

    if not table_exists(dst, "hebbian_edges"):
        print("  ⚠️  Target has no 'hebbian_edges' table — skipping.")
        return stats

    return migrate_table(src, dst, "hebbian_edges", skip_cols=set(), dry_run=dry_run)


# ── Main ──────────────────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Migrate NIMA memory data from graph.sqlite → nima.db"
    )
    parser.add_argument(
        "--source",
        default=DEFAULT_SOURCE_DB,
        help=f"Source DB path (default: {DEFAULT_SOURCE_DB})",
    )
    parser.add_argument(
        "--target",
        default=DEFAULT_TARGET_DB,
        help=f"Target DB path (default: {DEFAULT_TARGET_DB})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would happen without writing to target DB",
    )
    args = parser.parse_args()

    source_path = Path(args.source)
    target_path = Path(args.target)

    # ── Validate source ───────────────────────────────────────────────────────
    if not source_path.exists():
        print(f"❌ Source DB not found: {source_path}")
        return 1

    print(f"📂 Source: {source_path}  ({source_path.stat().st_size // 1024}KB)")
    print(f"📂 Target: {target_path}")
    if args.dry_run:
        print("🔎 DRY-RUN mode — no data will be written\n")

    # ── Ensure target schema is up-to-date ───────────────────────────────────
    # Step 1: Bootstrap base schema (memory_nodes, memory_edges, etc.) via init_db
    print("⚙️  Bootstrapping base schema (init_db)...")
    try:
        init_database(target_path, verbose=False)
        print("   Base schema ready.")
    except Exception as exc:
        print(f"❌ init_database failed: {exc}")
        return 1

    # Step 2: Apply add-column migrations (idempotent ALTER TABLE passes)
    print("⚙️  Running add-column migrations...")
    try:
        applied = run_all_migrations(str(target_path))
        if applied:
            print(
                f"   Applied {len(applied)} migration(s): {[m.name for m in applied]}"
            )
        else:
            print("   Migrations already up-to-date.")
    except Exception as exc:
        # Migration failures on ALTER TABLE are often benign (column already exists)
        # Log and continue — schema may still be usable
        print(f"⚠️  Migration step error (non-fatal): {exc}")
    print()

    # ── Open connections ──────────────────────────────────────────────────────
    try:
        src = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        print(f"❌ Cannot open source DB: {exc}")
        return 1

    try:
        dst = sqlite3.connect(str(target_path))
    except sqlite3.OperationalError as exc:
        src.close()
        print(f"❌ Cannot open target DB: {exc}")
        return 1

    # ── Migration plan ────────────────────────────────────────────────────────
    # (table_name, skip_cols)
    migration_plan = [
        ("memory_nodes", {"embedding"}),  # skip old Voyage AI embeddings
        ("memory_edges", set()),
        ("nima_sessions", set()),  # optional — may not exist in source
        ("nima_dream_runs", set()),
        ("nima_pruner_runs", set()),
    ]

    all_stats: dict[str, dict[str, int]] = {}
    had_errors = False

    print("🚀 Starting migration...\n")
    for table, skip_cols in migration_plan:
        print(f"→ {table}")
        stats = migrate_table(
            src, dst, table, skip_cols=skip_cols, dry_run=args.dry_run
        )
        all_stats[table] = stats
        if not args.dry_run:
            print(
                f"   total={stats['total']}  "
                f"inserted={stats['inserted']}  "
                f"skipped={stats['skipped']}  "
                f"errors={stats['errors']}"
            )
        if stats["errors"] > 0:
            had_errors = True
        print()

    # ── Migrate entities with schema transformation ────────────────────────────
    print("→ entities (with schema transformation)")
    entity_stats = migrate_entities(src, dst, dry_run=args.dry_run)
    all_stats["entities"] = entity_stats
    if not args.dry_run:
        print(
            f"   total={entity_stats['total']}  "
            f"inserted={entity_stats['inserted']}  "
            f"skipped={entity_stats['skipped']}  "
            f"errors={entity_stats['errors']}"
        )
    print()

    # ── Migrate hebbian_edges (co-activation patterns) ────────────────────────
    print("→ hebbian_edges")
    hebbian_stats = migrate_hebbian_edges(src, dst, dry_run=args.dry_run)
    all_stats["hebbian_edges"] = hebbian_stats
    if not args.dry_run:
        print(
            f"   total={hebbian_stats['total']}  "
            f"inserted={hebbian_stats['inserted']}  "
            f"skipped={hebbian_stats['skipped']}  "
            f"errors={hebbian_stats['errors']}"
        )
    print()

    src.close()
    dst.close()

    # ── Summary ───────────────────────────────────────────────────────────────
    print("=" * 60)
    if args.dry_run:
        print("DRY-RUN SUMMARY")
    else:
        print("MIGRATION SUMMARY")
    print("=" * 60)
    total_inserted = 0
    total_skipped = 0
    for table, stats in all_stats.items():
        if stats["total"] > 0 or not args.dry_run:
            status = "✅" if stats["errors"] == 0 else "❌"
            if args.dry_run:
                print(f"  {status} {table}: {stats['total']} rows would migrate")
            else:
                print(
                    f"  {status} {table}: "
                    f"{stats['inserted']} inserted, "
                    f"{stats['skipped']} already existed, "
                    f"{stats['errors']} errors"
                )
            total_inserted += stats["inserted"]
            total_skipped += stats["skipped"]
    print()
    if not args.dry_run:
        print(f"  Total inserted : {total_inserted}")
        print(f"  Total skipped  : {total_skipped}")
        print()
        if had_errors:
            print("⚠️  Migration completed with errors — review output above.")
            return 1
        else:
            print(
                "✅ Migration complete. Run backfill_embeddings.py to re-embed at 768D."
            )
    else:
        print("✅ Dry-run complete — no changes made.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
