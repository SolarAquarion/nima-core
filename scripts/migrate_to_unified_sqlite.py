#!/usr/bin/env python3
"""Migrate existing NIMA databases into unified nima.db.

Sources:
  - ~/.nima/memory/graph.sqlite -> all tables
  - ~/.nima/memory/embedding_cache.db -> embedding_cache table

Does NOT delete source databases (kept as backup).
LadybugDB (ladybug.lbug) is NOT migrated -- embeddings regenerate on demand.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)

_NIMA_HOME = Path(os.environ.get("NIMA_HOME", Path.home() / ".nima"))
_MEM_DIR = _NIMA_HOME / "memory"

GRAPH_DB = _MEM_DIR / "graph.sqlite"
CACHE_DB = _MEM_DIR / "embedding_cache.db"
TARGET_DB = _MEM_DIR / "nima.db"

GRAPH_TABLES = [
    "memory_nodes",
    "memory_edges",
    "memory_turns",
    "nima_dream_runs",
    "nima_insights",
    "nima_patterns",
    "nima_suppressed_memories",
    "nima_pruner_runs",
    "nima_lucid_moments",
]


def migrate_table(src_conn: sqlite3.Connection, dst_conn, table: str) -> int:
    """Copy all rows from src table to dst. Returns row count."""
    try:
        rows = src_conn.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
    except Exception as exc:
        print(f"  [skip] {table}: {exc}")
        return 0
    if not rows:
        print(f"  [empty] {table}")
        return 0
    cols = [d[0] for d in src_conn.execute(f"PRAGMA table_info({table})").fetchall()]  # noqa: S608
    placeholders = ", ".join("?" for _ in cols)
    col_list = ", ".join(cols)
    inserted = 0
    for row in rows:
        try:
            dst_conn.execute(
                f"INSERT OR IGNORE INTO {table} ({col_list}) VALUES ({placeholders})",  # noqa: S608
                row,
            )
            inserted += 1
        except Exception as exc:
            logger.warning("Row insert failed: %s", exc)
    dst_conn.commit()
    print(f"  [ok] {table}: {inserted}/{len(rows)} rows migrated")
    return inserted


def migrate_embeddings(src_conn: sqlite3.Connection, dst_conn) -> int:
    """Migrate embeddings from memory_nodes into memories_vec virtual table."""
    rows = src_conn.execute(
        "SELECT id, embedding FROM memory_nodes WHERE embedding IS NOT NULL"
    ).fetchall()
    inserted = 0
    for node_id, emb_blob in rows:
        if emb_blob is None:
            continue
        try:
            dst_conn.execute(
                "INSERT OR IGNORE INTO memories_vec(memory_id, embedding) VALUES (?, ?)",
                (node_id, emb_blob),
            )
            inserted += 1
        except Exception as exc:
            logger.warning("Row insert failed: %s", exc)
    dst_conn.commit()
    print(f"  [ok] memories_vec: {inserted} embeddings migrated")
    return inserted


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    print(f"Target: {TARGET_DB}")
    if TARGET_DB.exists():
        print("[warn] nima.db already exists -- running incremental migration (INSERT OR IGNORE)")

    dst_conn = get_unified_conn(TARGET_DB)
    summary: dict[str, int] = {}

    # --- Migrate from graph.sqlite ---
    if GRAPH_DB.exists():
        print(f"\nMigrating from {GRAPH_DB} ...")
        with sqlite3.connect(str(GRAPH_DB)) as src_conn:
            for table in GRAPH_TABLES:
                summary[table] = migrate_table(src_conn, dst_conn, table)
            summary["memories_vec"] = migrate_embeddings(src_conn, dst_conn)
    else:
        print(f"[skip] {GRAPH_DB} not found")

    # --- Migrate embedding_cache ---
    if CACHE_DB.exists():
        print(f"\nMigrating from {CACHE_DB} ...")
        with sqlite3.connect(str(CACHE_DB)) as src_conn:
            summary["embedding_cache"] = migrate_table(src_conn, dst_conn, "embedding_cache")
    else:
        print(f"[skip] {CACHE_DB} not found")

    dst_conn.close()

    # Print summary
    print("\n=== Migration Summary ===")
    for table, count in summary.items():
        print(f"  {table}: {count} rows")
    size_mb = TARGET_DB.stat().st_size / 1024 / 1024
    print(f"\nFinal nima.db size: {size_mb:.1f} MB")
    print("Source databases NOT deleted (kept as backup).")
    print("LadybugDB NOT migrated -- embeddings will regenerate from Voyage API on demand.")


if __name__ == "__main__":
    main()
