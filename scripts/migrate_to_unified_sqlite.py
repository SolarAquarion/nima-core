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
import struct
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

# Allowlist of valid table names — prevents SQL injection via table parameter.
_ALLOWED_TABLES: frozenset[str] = frozenset(
    GRAPH_TABLES + ["embedding_cache"]
)

# Expected embedding dimension for memories_vec (float[1024]).
# Source embeddings from graph.sqlite may be 512D (Voyage-3-lite) or 768D
# (nomic-embed-text).  Only 1024D passes directly; other sizes are skipped.
_VEC_DIM = 1024


def migrate_table(src_conn: sqlite3.Connection, dst_conn, table: str) -> int:
    """Copy all rows from src table to dst. Returns row count.

    *table* must be in _ALLOWED_TABLES — names are validated before use in SQL
    to prevent SQL-injection via the table-name parameter.
    """
    if table not in _ALLOWED_TABLES:
        raise ValueError(f"migrate_table: table '{table}' not in allowlist")
    try:
        rows = src_conn.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
    except Exception as exc:
        print(f"  [skip] {table}: {exc}")
        return 0
    if not rows:
        print(f"  [empty] {table}")
        return 0
    # Column names come from PRAGMA (trusted schema metadata, not user input).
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
            logger.warning("Row insert failed for table %s: %s", table, exc)
    dst_conn.commit()
    print(f"  [ok] {table}: {inserted}/{len(rows)} rows migrated")
    return inserted


def _decode_embedding(emb_blob: bytes) -> bytes | None:
    """Decode a source embedding BLOB into the format expected by vec0.

    Source format (set by embeddings.py ``encode_vector``):
        struct.pack(f'{n}f', *vector) — raw little-endian 32-bit floats.

    vec0 (sqlite-vec) accepts the same struct-packed bytes, but the declared
    column dimension must match (``float[1024]`` in memories_vec).  Embeddings
    from the legacy graph.sqlite were generated with Voyage-3-lite (512D) or
    nomic-embed-text (768D), so only blobs whose length matches ``_VEC_DIM``
    floats are accepted.

    Returns the blob ready for insertion, or None if the format is wrong.
    """
    if not emb_blob:
        return None
    n_floats, remainder = divmod(len(emb_blob), 4)
    if remainder != 0:
        logger.warning("Embedding BLOB length %d is not a multiple of 4 — skipping", len(emb_blob))
        return None
    if n_floats != _VEC_DIM:
        logger.warning(
            "Embedding dimension mismatch: expected %d floats, got %d — skipping",
            _VEC_DIM,
            n_floats,
        )
        return None
    # Validate that the bytes actually unpack as floats (catches corrupt data).
    try:
        struct.unpack(f"{n_floats}f", emb_blob)
    except struct.error as exc:
        logger.warning("Embedding BLOB failed to unpack as float32: %s — skipping", exc)
        return None
    return emb_blob


def migrate_embeddings(src_conn: sqlite3.Connection, dst_conn) -> int:
    """Migrate embeddings from memory_nodes into memories_vec virtual table.

    Each row is individually validated and decoded before insertion.  Rows with
    incompatible embedding formats are logged and skipped rather than silently
    inserted as garbage data.
    """
    rows = src_conn.execute(
        "SELECT id, embedding FROM memory_nodes WHERE embedding IS NOT NULL"
    ).fetchall()
    inserted = 0
    skipped = 0
    for node_id, emb_blob in rows:
        if emb_blob is None:
            continue
        try:
            vec_bytes = _decode_embedding(bytes(emb_blob))
            if vec_bytes is None:
                skipped += 1
                continue
            dst_conn.execute(
                "INSERT OR IGNORE INTO memories_vec(memory_id, embedding) VALUES (?, ?)",
                (node_id, vec_bytes),
            )
            inserted += 1
        except Exception as exc:
            logger.warning("memories_vec insert failed for node_id=%s: %s", node_id, exc)
            skipped += 1
    dst_conn.commit()
    print(f"  [ok] memories_vec: {inserted} embeddings migrated, {skipped} skipped (dim/format mismatch)")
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
