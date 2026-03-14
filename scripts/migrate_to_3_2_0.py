#!/usr/bin/env python3
"""
NIMA Core — Migration to v3.2.0
=================================

Brings any v3.1.x SQLite database up to the v3.2.0 schema.

Safe to run multiple times (all operations use IF NOT EXISTS / 
ALTER TABLE … ADD COLUMN is guarded by existence check).

Changes applied:
  memory_nodes:
    + delta_score REAL DEFAULT NULL          (delta scorer feature)
    + strength REAL DEFAULT 1.0              (decay strength)
    + decay_rate REAL DEFAULT 0.01           (per-node forgetting rate)
    + is_ghost INTEGER DEFAULT 0             (soft-deleted flag)
    + dismissal_count INTEGER DEFAULT 0      (dismissal tracking)
  
  memory_nodes.last_accessed:
    already present; default stays NULL (live schema wins)

  New tables:
    + recent_recalls      (fast recent-query cache)
    + hebbian_edges       (Hebbian associative learning)
    + actr_accesses       (ACT-R temporal decay — separate DB optional)

  nima_insights:
    + validated INTEGER DEFAULT 0            (human-validated flag)
    + created_at TEXT DEFAULT (datetime('now'))

  nima_patterns, nima_dream_runs, nima_pruner_runs, nima_lucid_moments,
  nima_suppressed_memories:
    + created_at TEXT DEFAULT (datetime('now'))  (where missing)

  New indexes (all IF NOT EXISTS):
    idx_edges_source, idx_edges_target, idx_edges_relation
    idx_turns_turn_id, idx_turns_timestamp
    idx_insights_type, idx_insights_timestamp
    idx_patterns_strength
    idx_lucid_surfaced
    idx_suppressed_node
    idx_nodes_turn, idx_nodes_turn_layer_unique
    idx_hebb_a, idx_hebb_b
    idx_recent_recalls_memory_id

Usage:
    python scripts/migrate_to_3_2_0.py [--db PATH] [--dry-run]
"""

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import Set


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def table_columns(conn: sqlite3.Connection, table: str) -> Set[str]:
    """Return the set of column names for *table* (empty set if table absent)."""
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {row[1] for row in rows}
    except sqlite3.Error:
        return set()


def table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def index_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)
    ).fetchone()
    return row is not None


def add_column_if_missing(
    conn: sqlite3.Connection, table: str, column: str, definition: str,
    dry_run: bool = False
) -> bool:
    """ADD COLUMN to *table* if *column* is absent. Returns True if change made."""
    if column in table_columns(conn, table):
        return False
    sql = f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
    if dry_run:
        print(f"  [DRY-RUN] {sql}")
    else:
        conn.execute(sql)
        print(f"  + {table}.{column}")
    return True


def create_index_if_missing(
    conn: sqlite3.Connection, name: str, sql: str,
    dry_run: bool = False
) -> bool:
    if index_exists(conn, name):
        return False
    if dry_run:
        print(f"  [DRY-RUN] CREATE INDEX {name} …")
    else:
        conn.execute(sql)
        print(f"  + INDEX {name}")
    return True


# ---------------------------------------------------------------------------
# Main migration
# ---------------------------------------------------------------------------

def run_migration(db_path: Path, dry_run: bool = False) -> None:
    if not db_path.exists():
        print(f"⚠️  Database not found at {db_path} — skipping (nothing to migrate).")
        return

    print(f"🔄 Migrating: {db_path}")
    if dry_run:
        print("   (DRY-RUN — no changes will be committed)\n")

    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=OFF")  # Disable during schema changes

    changes = 0

    # ------------------------------------------------------------------
    # 1. memory_nodes — new columns
    # ------------------------------------------------------------------
    print("\n[1] memory_nodes columns")
    for col, defn in [
        ("delta_score",      "REAL DEFAULT NULL"),
        ("strength",         "REAL DEFAULT 1.0"),
        ("decay_rate",       "REAL DEFAULT 0.01"),
        ("is_ghost",         "INTEGER DEFAULT 0"),
        ("dismissal_count",  "INTEGER DEFAULT 0"),
    ]:
        if add_column_if_missing(conn, "memory_nodes", col, defn, dry_run):
            changes += 1

    # ------------------------------------------------------------------
    # 2. nima_insights — new columns
    # ------------------------------------------------------------------
    print("\n[2] nima_insights columns")
    for col, defn in [
        ("validated",   "INTEGER DEFAULT 0"),
        ("created_at",  "TEXT DEFAULT NULL"),
    ]:
        if add_column_if_missing(conn, "nima_insights", col, defn, dry_run):
            changes += 1

    # ------------------------------------------------------------------
    # 3. nima_patterns — created_at
    # ------------------------------------------------------------------
    print("\n[3] nima_patterns columns")
    if add_column_if_missing(conn, "nima_patterns", "created_at",
                              "TEXT DEFAULT NULL", dry_run):
        changes += 1

    # ------------------------------------------------------------------
    # 4. nima_dream_runs — created_at
    # ------------------------------------------------------------------
    print("\n[4] nima_dream_runs columns")
    if add_column_if_missing(conn, "nima_dream_runs", "created_at",
                              "TEXT DEFAULT NULL", dry_run):
        changes += 1

    # ------------------------------------------------------------------
    # 5. nima_pruner_runs — created_at
    # ------------------------------------------------------------------
    print("\n[5] nima_pruner_runs columns")
    if add_column_if_missing(conn, "nima_pruner_runs", "created_at",
                              "TEXT DEFAULT NULL", dry_run):
        changes += 1

    # ------------------------------------------------------------------
    # 6. nima_lucid_moments — created_at
    # ------------------------------------------------------------------
    print("\n[6] nima_lucid_moments columns")
    if add_column_if_missing(conn, "nima_lucid_moments", "created_at",
                              "TEXT DEFAULT NULL", dry_run):
        changes += 1

    # ------------------------------------------------------------------
    # 7. nima_suppressed_memories — created_at
    # ------------------------------------------------------------------
    print("\n[7] nima_suppressed_memories columns")
    if add_column_if_missing(conn, "nima_suppressed_memories", "created_at",
                              "TEXT DEFAULT NULL", dry_run):
        changes += 1

    # ------------------------------------------------------------------
    # 8. New table: recent_recalls
    # ------------------------------------------------------------------
    print("\n[8] recent_recalls table")
    if not table_exists(conn, "recent_recalls"):
        sql = """
            CREATE TABLE recent_recalls (
                memory_id INTEGER,
                timestamp INTEGER,
                FOREIGN KEY(memory_id) REFERENCES memory_nodes(id)
            )
        """
        if dry_run:
            print("  [DRY-RUN] CREATE TABLE recent_recalls")
        else:
            conn.execute(sql)
            print("  + TABLE recent_recalls")
        changes += 1
    else:
        print("  ✓ already exists")

    # ------------------------------------------------------------------
    # 9. New table: hebbian_edges
    # ------------------------------------------------------------------
    print("\n[9] hebbian_edges table")
    if not table_exists(conn, "hebbian_edges"):
        sql = """
            CREATE TABLE hebbian_edges (
                node_a         INTEGER NOT NULL,
                node_b         INTEGER NOT NULL,
                weight         REAL    NOT NULL DEFAULT 0.0,
                co_activations INTEGER NOT NULL DEFAULT 0,
                last_updated   INTEGER,
                PRIMARY KEY (node_a, node_b)
            )
        """
        if dry_run:
            print("  [DRY-RUN] CREATE TABLE hebbian_edges")
        else:
            conn.execute(sql)
            print("  + TABLE hebbian_edges")
        changes += 1
    else:
        print("  ✓ already exists")

    # ------------------------------------------------------------------
    # 10. New table: actr_accesses (stored separately in actr_state.db
    #     by default, but can be co-located — create here for convenience)
    # ------------------------------------------------------------------
    print("\n[10] actr_accesses table (optional co-location)")
    if not table_exists(conn, "actr_accesses"):
        sql = """
            CREATE TABLE IF NOT EXISTS actr_accesses (
                node_id     TEXT NOT NULL,
                access_time REAL NOT NULL
            )
        """
        if dry_run:
            print("  [DRY-RUN] CREATE TABLE actr_accesses (skipped — lives in actr_state.db)")
        else:
            # Note: ACTRDecayScorer uses its own actr_state.db by default.
            # We do NOT create this in graph.sqlite — it lives separately.
            print("  ✓ skipped (managed by ACTRDecayScorer in actr_state.db)")
    else:
        print("  ✓ already exists")

    # ------------------------------------------------------------------
    # 11. Indexes
    # ------------------------------------------------------------------
    print("\n[11] Indexes")

    index_defs = [
        ("idx_edges_source",
         "CREATE INDEX IF NOT EXISTS idx_edges_source ON memory_edges(source_id)"),
        ("idx_edges_target",
         "CREATE INDEX IF NOT EXISTS idx_edges_target ON memory_edges(target_id)"),
        ("idx_edges_relation",
         "CREATE INDEX IF NOT EXISTS idx_edges_relation ON memory_edges(relation)"),
        ("idx_turns_turn_id",
         "CREATE INDEX IF NOT EXISTS idx_turns_turn_id ON memory_turns(turn_id)"),
        ("idx_turns_timestamp",
         "CREATE INDEX IF NOT EXISTS idx_turns_timestamp ON memory_turns(timestamp)"),
        ("idx_insights_type",
         "CREATE INDEX IF NOT EXISTS idx_insights_type ON nima_insights(type)"),
        ("idx_insights_timestamp",
         "CREATE INDEX IF NOT EXISTS idx_insights_timestamp ON nima_insights(timestamp)"),
        ("idx_patterns_strength",
         "CREATE INDEX IF NOT EXISTS idx_patterns_strength ON nima_patterns(strength)"),
        ("idx_lucid_surfaced",
         "CREATE INDEX IF NOT EXISTS idx_lucid_surfaced ON nima_lucid_moments(surfaced_at)"),
        ("idx_suppressed_node",
         "CREATE INDEX IF NOT EXISTS idx_suppressed_node ON nima_suppressed_memories(memory_id)"),
        ("idx_nodes_turn",
         "CREATE INDEX IF NOT EXISTS idx_nodes_turn ON memory_nodes(turn_id)"),
        ("idx_hebb_a",
         "CREATE INDEX IF NOT EXISTS idx_hebb_a ON hebbian_edges(node_a)"),
        ("idx_hebb_b",
         "CREATE INDEX IF NOT EXISTS idx_hebb_b ON hebbian_edges(node_b)"),
        ("idx_recent_recalls_memory_id",
         "CREATE INDEX IF NOT EXISTS idx_recent_recalls_memory_id ON recent_recalls(memory_id)"),
        # Also ensure these base indexes from init_db.py are present
        ("idx_nodes_timestamp",
         "CREATE INDEX IF NOT EXISTS idx_nodes_timestamp ON memory_nodes(timestamp)"),
        ("idx_nodes_layer",
         "CREATE INDEX IF NOT EXISTS idx_nodes_layer ON memory_nodes(layer)"),
        ("idx_nodes_who",
         "CREATE INDEX IF NOT EXISTS idx_nodes_who ON memory_nodes(who)"),
        ("idx_nodes_session",
         "CREATE INDEX IF NOT EXISTS idx_nodes_session ON memory_nodes(session_key)"),
        ("idx_nodes_conversation",
         "CREATE INDEX IF NOT EXISTS idx_nodes_conversation ON memory_nodes(conversation_id)"),
        ("idx_nodes_fe_score",
         "CREATE INDEX IF NOT EXISTS idx_nodes_fe_score ON memory_nodes(fe_score)"),
    ]

    for name, sql in index_defs:
        if create_index_if_missing(conn, name, sql, dry_run):
            changes += 1

    # ------------------------------------------------------------------
    # Commit
    # ------------------------------------------------------------------
    print(f"\n{'─'*50}")
    if dry_run:
        print(f"DRY-RUN complete — {changes} change(s) would be applied")
    elif changes == 0:
        print("✅ Already up to date — no changes needed")
    else:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.commit()
        print(f"✅ Migration complete — {changes} change(s) applied")

    conn.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Migrate NIMA SQLite database to v3.2.0 schema"
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to graph.sqlite (default: $NIMA_HOME/memory/graph.sqlite)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without modifying the database",
    )
    args = parser.parse_args()

    if args.db:
        db_path = Path(args.db)
    else:
        nima_home = os.environ.get("NIMA_HOME", os.path.expanduser("~/.nima"))
        db_path = Path(nima_home) / "memory" / "graph.sqlite"

    run_migration(db_path, dry_run=args.dry_run)
