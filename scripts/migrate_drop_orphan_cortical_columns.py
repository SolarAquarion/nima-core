#!/usr/bin/env python3
"""
Migration: Drop orphan wing/room/hall columns from memory_nodes.

Also remaps any residual hall_* cortex values to canonical unprefixed names
(facts/events/discoveries/preferences/advice).

Usage:
    python3 scripts/migrate_drop_orphan_cortical_columns.py
"""

import os
import re
import sqlite3
import sys
from datetime import datetime


DB_PATH = os.path.expanduser("~/.nima/memory/nima.db")

# SQLite does not allow parameterized identifiers, so the migration
# interpolates table/column names directly. Constrain them to a strict
# identifier regex to keep static analyzers (and us) honest.
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _assert_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"unsafe SQL identifier: {name!r}")
    return name


def backup_db(db_path: str) -> str:
    """Create a consistent backup using SQLite's online backup API.

    `shutil.copy2` is unsafe for a live DB in WAL mode because pending
    transactions live in separate ``-wal`` / ``-shm`` files — a naive file
    copy can capture an inconsistent snapshot. ``sqlite3.Connection.backup``
    acquires the proper locks and produces a fully consistent copy.
    """
    stamp = datetime.now().strftime("%Y%m%d")
    backup_path = f"{db_path}.pre-cortical-cleanup-{stamp}"
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(backup_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    print(f"Backup created: {backup_path}")
    return backup_path


def remap_cortex_values(conn: sqlite3.Connection) -> dict:
    """Remap hall_* cortex values to unprefixed canonical names."""
    remappings = {
        "hall_facts": "facts",
        "hall_events": "events",
        "hall_discoveries": "discoveries",
        "hall_preferences": "preferences",
        "hall_advice": "advice",
    }
    counts = {}
    for old_val, new_val in remappings.items():
        cur = conn.execute(
            "UPDATE memory_nodes SET cortex = ? WHERE cortex = ?",
            (new_val, old_val),
        )
        counts[old_val] = cur.rowcount
        if cur.rowcount:
            print(f"  Remapped cortex '{old_val}' -> '{new_val}': {cur.rowcount} rows")
    return counts


def column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({_assert_ident(table)})").fetchall()
    return any(row[1] == column for row in rows)


def drop_columns_native(conn: sqlite3.Connection, columns: list) -> list:
    """Use ALTER TABLE DROP COLUMN (SQLite 3.35+). Returns list of dropped columns."""
    dropped = []
    for col in columns:
        if not column_exists(conn, "memory_nodes", col):
            print(f"  Column '{col}' does not exist -- skipping")
            continue
        try:
            conn.execute(f"ALTER TABLE memory_nodes DROP COLUMN {_assert_ident(col)}")
            dropped.append(col)
            print(f"  Dropped column: {col}")
        except sqlite3.OperationalError as e:
            print(f"  DROP COLUMN {col} failed: {e}")
            raise
    return dropped


def _require_native_drop_column() -> None:
    """
    Refuse to run on SQLite versions that lack native DROP COLUMN.

    A homegrown rebuild path would need to recreate the exact original
    schema (INTEGER PRIMARY KEY AUTOINCREMENT, every DEFAULT, every
    index, every trigger) from sqlite_master — getting any of that
    wrong silently corrupts memory_nodes. Since the production DB and
    every supported dev environment run SQLite ≥ 3.35 (Python 3.11+
    ships with 3.37+), we hard-fail instead of rebuilding.
    """
    raise RuntimeError(
        f"SQLite {sqlite3.sqlite_version} lacks native ALTER TABLE DROP "
        "COLUMN (requires 3.35+). Upgrade SQLite or copy ~/.nima/memory/"
        "nima.db to a host with a newer SQLite before re-running this "
        "migration."
    )


def integrity_check(conn: sqlite3.Connection) -> bool:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    results = [row[0] for row in rows]
    if results == ["ok"]:
        return True
    print("  INTEGRITY CHECK FAILED:")
    for r in results:
        print(f"    {r}")
    return False


def main() -> None:
    if not os.path.exists(DB_PATH):
        print(f"ERROR: Database not found at {DB_PATH}", file=sys.stderr)
        sys.exit(1)

    print(f"Database: {DB_PATH}")

    # Step 1: Backup
    backup_db(DB_PATH)

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")

    try:
        # Step 2: Remap cortex values inside a transaction
        print("\nStep 1: Remapping hall_* cortex values...")
        conn.execute("BEGIN")
        remap_counts = remap_cortex_values(conn)
        conn.execute("COMMIT")
        total_remapped = sum(remap_counts.values())
        print(f"  Total rows remapped: {total_remapped}")

        # Step 3: Drop orphan columns
        print("\nStep 2: Dropping orphan columns (wing, room, hall)...")
        orphan_cols = ["wing", "room", "hall"]

        # Check which actually exist first
        existing = [c for c in orphan_cols if column_exists(conn, "memory_nodes", c)]
        if not existing:
            print("  No orphan columns found -- nothing to drop")
            dropped = []
        else:
            print(f"  Found orphan columns: {existing}")
            # Require native DROP COLUMN (SQLite 3.35+). A homegrown
            # rebuild path risks silent schema corruption, so we refuse
            # to run on older versions instead.
            sqlite_ver = tuple(int(x) for x in sqlite3.sqlite_version.split("."))
            if sqlite_ver < (3, 35, 0):
                _require_native_drop_column()
            conn.execute("BEGIN")
            dropped = drop_columns_native(conn, existing)
            conn.execute("COMMIT")

        # Step 4: Integrity check
        print("\nStep 3: Running integrity check...")
        ok = integrity_check(conn)
        if not ok:
            print("ERROR: Integrity check failed -- database may be corrupt", file=sys.stderr)
            sys.exit(1)
        print("  Integrity check: ok")

        # Step 5: Summary
        print("\n" + "=" * 50)
        print("MIGRATION COMPLETE")
        print("=" * 50)
        print(f"Rows migrated (cortex remapped): {total_remapped}")
        print(f"Columns dropped: {dropped if dropped else 'none (already absent)'}")
        print("Integrity: ok")

        # Show current cortex values
        distinct = conn.execute(
            "SELECT DISTINCT cortex FROM memory_nodes WHERE cortex IS NOT NULL AND cortex != '' ORDER BY cortex"
        ).fetchall()
        if distinct:
            print(f"Current distinct cortex values: {[r[0] for r in distinct]}")

    except Exception as exc:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
