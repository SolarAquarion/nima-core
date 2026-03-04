#!/usr/bin/env python3
"""
NIMA v3.3.0 — Idempotent schema migration.

Adds Bayesian confidence columns to memory_nodes (graph.sqlite),
creates ProtocolNode + governs tables in LadybugDB, and seeds default
protocols into the SQLite ProtocolStore (storage/protocol_store.py).

Run: NIMA_HOME=~/.nima python3 scripts/migrate_to_3_3_0.py

Safe to re-run: all operations check existence before altering.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

NIMA_HOME = Path(os.environ.get("NIMA_HOME", Path.home() / ".nima"))
SQLITE_PATH = NIMA_HOME / "memory" / "graph.sqlite"
LBUG_PATH = NIMA_HOME / "memory" / "ladybug.lbug"


# ─── SQLite: Bayesian columns ─────────────────────────────────────────────────

BAYESIAN_COLUMNS = [
    ("recall_successes", "INTEGER DEFAULT 0"),
    ("recall_total",     "INTEGER DEFAULT 0"),
    ("bayes_confidence", "REAL DEFAULT 0.5"),
]


def _sqlite_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Return the set of existing column names for a SQLite table."""
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def migrate_sqlite(db_path: Path) -> None:
    """Add Bayesian confidence columns to memory_nodes table (idempotent)."""
    if not db_path.exists():
        print(f"  ⚠  {db_path} not found — skipping SQLite migration")
        return

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")

        # Guard: skip if memory_nodes table doesn't exist yet
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        if "memory_nodes" not in tables:
            print("  ⚠  memory_nodes table not found — skipping column migration")
            return

        existing = _sqlite_columns(conn, "memory_nodes")

        added = 0
        for col, defn in BAYESIAN_COLUMNS:
            if col in existing:
                print(f"  ✅ {col} — already present")
            else:
                conn.execute(f"ALTER TABLE memory_nodes ADD COLUMN {col} {defn}")
                print(f"  ➕ {col} — added")
                added += 1

        conn.commit()
    print(f"  SQLite: {added} column(s) added to memory_nodes")


# ─── LadybugDB: ProtocolNode table ───────────────────────────────────────────

def migrate_ladybug(lbug_path: Path) -> None:
    """Create ProtocolNode and governs tables in LadybugDB (idempotent)."""
    if not lbug_path.exists():
        print(f"  ⚠  {lbug_path} not found — skipping LadybugDB migration")
        return
    try:
        import real_ladybug as kuzu
    except ImportError:
        print("  ⚠  real_ladybug not installed — skipping LadybugDB migration")
        return

    db = kuzu.Database(str(lbug_path))
    conn = kuzu.Connection(db)
    try:
        # Check existing tables
        df = conn.execute("CALL show_tables() RETURN *").get_as_df()
        tables = set(df["name"].tolist())

        if "ProtocolNode" not in tables:
            conn.execute("""
                CREATE NODE TABLE ProtocolNode (
                    id       STRING PRIMARY KEY,
                    name     STRING,
                    rule     STRING,
                    domain   STRING DEFAULT 'general',
                    priority INT64 DEFAULT 3,
                    trigger_keywords STRING DEFAULT '[]',
                    active   INT64   DEFAULT 1,
                    created_at STRING,
                    updated_at STRING
                )
            """)
            print("  ➕ ProtocolNode — created")
        else:
            print("  ✅ ProtocolNode — already present")

        if "governs" not in tables:
            if "MemoryNode" not in tables:
                print("  ⚠  governs skipped — MemoryNode table not present (run init_ladybug.py first)")
            else:
                conn.execute("""
                    CREATE REL TABLE governs (
                        FROM ProtocolNode TO MemoryNode
                    )
                """)
                print("  ➕ governs — created")
        else:
            print("  ✅ governs — already present")
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ─── Seed protocols ──────────────────────────────────────────────────────────

def seed_protocols() -> None:
    """Seed default protocols into ProtocolStore if not already present."""
    repo_root = Path(__file__).parent.parent
    sys.path.insert(0, str(repo_root))
    try:
        from storage.protocol_store import ProtocolStore, seed_protocols as _seed
        store = ProtocolStore()
        n = _seed(store)
        print(f"  🌱 Seeded {n} protocol(s)  |  total: {store.get_stats()['total']}")
    except ImportError as exc:
        print(f"  ⚠  Protocol seeding skipped (storage not importable): {exc}")
    except Exception as exc:
        import traceback
        print(f"  ✗  Protocol seeding FAILED: {exc}")
        traceback.print_exc()
        raise


# ─── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    """Run all v3.3.0 migrations: SQLite columns, LadybugDB schema, protocol seeds."""
    print(f"NIMA v3.3.0 migration  |  NIMA_HOME={NIMA_HOME}")
    print()

    print(f"[1/3] SQLite — {SQLITE_PATH}")
    migrate_sqlite(SQLITE_PATH)
    print()

    print(f"[2/3] LadybugDB — {LBUG_PATH}")
    migrate_ladybug(LBUG_PATH)
    print()

    print("[3/3] Seed protocols")
    seed_protocols()
    print()

    print("✅ Migration complete")


if __name__ == "__main__":
    main()
