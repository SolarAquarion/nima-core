# nima_core/storage/migrations/007_merge_memory_graph.py
"""Migration 007: Merge memory_graph.db into nima.db.

Non-fatal — any exception is caught and logged. The .retired suffix on the
source file is the idempotency sentinel; once present, subsequent calls are
instant no-ops. Safe to call on every bot startup.

Auto-triggered by get_unified_conn via _try_merge_graph_db().
Manual retry: python -m nima_core.storage.migrations.007_merge_memory_graph
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger("nima.migrations.007_merge_memory_graph")

_TABLES = ("entities", "edges", "memory_entities", "ner_extraction_log")


def _resolve_source(nima_db_path: str) -> Path:
    env = os.environ.get("NIMA_MEMORY_GRAPH_PATH")
    if env:
        return Path(env).expanduser()
    return Path(nima_db_path).expanduser().parent / "memory_graph.db"


def run(nima_db_path: str, dry_run: bool = False) -> Dict[str, Any]:
    """Merge memory_graph.db into nima.db. Never raises."""
    source = _resolve_source(nima_db_path)
    retired = source.parent / (source.stem + ".db.retired")

    if not source.exists():
        logger.debug("007: no source at %s — skip", source)
        return {"skipped": "no_source_file", "source": str(source)}

    if retired.exists():
        logger.debug("007: .retired present — already migrated")
        return {"skipped": "already_migrated", "retired": str(retired)}

    try:
        # Validate source is a real SQLite file by checking its magic header bytes.
        # Avoids opening a separate connection that would lock the file before ATTACH.
        _SQLITE_MAGIC = b"SQLite format 3\x00"
        try:
            with open(str(source), "rb") as fh:
                header = fh.read(16)
        except OSError as exc:
            logger.warning("007: cannot read source header — skip. Error: %s", exc)
            return {"skipped": "corrupt_source", "error": str(exc), "source": str(source)}
        if header != _SQLITE_MAGIC:
            logger.warning("007: source failed magic-header check — skip")
            return {"skipped": "corrupt_source", "integrity": "bad_magic", "source": str(source)}

        conn = sqlite3.connect(str(Path(nima_db_path).expanduser()), timeout=30.0)
        try:
            conn.execute("ATTACH DATABASE ? AS mg", (str(source),))
            rows_merged: Dict[str, int] = {}
            for table in _TABLES:
                exists = conn.execute(
                    "SELECT name FROM mg.sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not exists:
                    rows_merged[table] = 0
                    continue
                # Copy only columns present in both schemas to survive schema drift.
                main_cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                src_cols = {row[1] for row in conn.execute(f"PRAGMA mg.table_info({table})")}
                common = [c for c in main_cols if c in src_cols]
                if not common:
                    rows_merged[table] = 0
                    continue
                cols_sql = ", ".join(common)
                before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                conn.execute(
                    f"INSERT OR IGNORE INTO {table} ({cols_sql}) "
                    f"SELECT {cols_sql} FROM mg.{table}"
                )
                after = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                rows_merged[table] = after - before
            if dry_run:
                conn.rollback()
            else:
                conn.commit()

            conn.execute("DETACH DATABASE mg")

            if not dry_run:
                source.rename(retired)
                audit = {
                    "merged_at": datetime.now(timezone.utc).isoformat(),
                    "source": str(source),
                    "retired": str(retired),
                    "rows_merged": rows_merged,
                    "outcome": "success",
                }
                (retired.parent / (retired.name + ".json")).write_text(json.dumps(audit, indent=2))
        finally:
            conn.close()

        logger.info("007: merged memory_graph.db → nima.db rows=%s dry_run=%s", rows_merged, dry_run)
        return {"merged": True, "rows_merged": rows_merged, "dry_run": dry_run}

    except Exception as exc:
        logger.warning(
            "007: merge failed — bot starts normally. "
            "Run `python -m nima_core.storage.migrations.007_merge_memory_graph` to retry. "
            "Error: %s",
            exc,
        )
        return {"skipped": "error", "error": str(exc)}


# Alias required by NimaMigration.load() which calls getattr(mod, "migrate")
migrate = run


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Merge memory_graph.db into nima.db")
    parser.add_argument("--db", default=None, help="Path to nima.db (default: from config)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.db is None:
        from nima_core.config import NIMA_DB_PATH
        args.db = str(NIMA_DB_PATH)

    outcome = run(args.db, dry_run=args.dry_run)
    print(json.dumps(outcome, indent=2))
