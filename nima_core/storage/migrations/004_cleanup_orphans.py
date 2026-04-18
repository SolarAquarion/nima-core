#!/usr/bin/env python3
"""Migration 004: NULL-out knowledge_relations.memory_id orphans.

knowledge_relations was written by the old ``_extract_and_persist_ner`` path
in server.py (removed in commit 238214c) with memory_id linking back to
memory_nodes.id. Memory pruning / namespace backfill have since deleted
many of those memories, leaving ~948 orphan rows where
``memory_id → memory_nodes(id)`` is dangling.

The FK is declared ``ON DELETE CASCADE`` but was not enforced (FK pragma
off at the time, or inserts bypassed the constraint). Now that
``PRAGMA foreign_keys = ON`` is set on every connection, those orphan
rows make ``PRAGMA foreign_key_check`` noisy.

The relation itself is still meaningful (the entity pair is real), only
its back-pointer to the source memory is broken. ``memory_id`` is
nullable, so the safe repair is to NULL it out — relation stays queryable
from the entity side, FK check stops complaining.

Target database: NIMA_DB_PATH (~/.nima/memory/nima.db)

Idempotent: checks for orphans first; returns {"skipped": True} when
there are none. Safe to register in the migration runner.

Usage:
    python -m nima_core.storage.migrations.004_cleanup_orphans [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
from typing import Any, Dict

from nima_core.config import NIMA_DB_PATH as _NIMA_DB_PATH

logger = logging.getLogger("nima.migrations.004_cleanup_orphans")

DEFAULT_DB_PATH = str(_NIMA_DB_PATH)


def migrate(nima_db_path: str = DEFAULT_DB_PATH, dry_run: bool = False) -> Dict[str, Any]:
    """
    NULL-out knowledge_relations.memory_id for rows whose memory was deleted.

    Args:
        nima_db_path: Path to nima.db.
        dry_run: If True, runs the full transaction then ROLLBACK.

    Returns:
        Audit dict: skipped, orphans_found, orphans_cleared, dry_run, committed.
    """
    conn = sqlite3.connect(nima_db_path, timeout=30.0)
    conn.isolation_level = None

    try:
        conn.execute("PRAGMA foreign_keys = ON")

        # ------------------------------------------------------------------
        # Required-tables guard. Running this migration against a fresh or
        # partially initialized nima.db (e.g. bootstrap in a test) would
        # otherwise crash on `no such table` instead of no-opping.
        # ------------------------------------------------------------------
        _required = {"knowledge_relations", "memory_nodes"}
        _present = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name IN ('knowledge_relations','memory_nodes')"
            ).fetchall()
        }
        if not _required.issubset(_present):
            return {
                "skipped": True,
                "reason": f"required tables missing: {sorted(_required - _present)}",
            }

        # ------------------------------------------------------------------
        # Count orphans before acquiring the write lock — if there are none,
        # skip the whole transaction.
        # ------------------------------------------------------------------
        orphan_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM knowledge_relations kr
            WHERE kr.memory_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM memory_nodes m WHERE m.id = kr.memory_id
              )
            """
        ).fetchone()[0]

        if orphan_count == 0:
            return {"skipped": True, "reason": "no orphan memory_id refs"}

        conn.execute("BEGIN IMMEDIATE")
        audit: Dict[str, Any] = {
            "dry_run": dry_run,
            "orphans_found": orphan_count,
        }

        try:
            cur = conn.execute(
                """
                UPDATE knowledge_relations
                SET memory_id = NULL
                WHERE memory_id IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM memory_nodes m WHERE m.id = knowledge_relations.memory_id
                  )
                """
            )
            audit["orphans_cleared"] = cur.rowcount

            # ------------------------------------------------------------------
            # Post-check — scoped FK verification on the table we touched.
            # ------------------------------------------------------------------
            remaining = conn.execute(
                "PRAGMA foreign_key_check('knowledge_relations')"
            ).fetchall()
            # Filter to memory_nodes refs only; entities refs are handled by 002.
            mem_violations = [r for r in remaining if r[2] == "memory_nodes"]
            if mem_violations:
                raise RuntimeError(
                    f"Orphan clear incomplete — still {len(mem_violations)} "
                    f"memory_nodes refs dangling"
                )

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
        description="NULL out orphan memory_id refs in knowledge_relations"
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
        print(f"{prefix}Orphan cleanup complete: {result}")


if __name__ == "__main__":
    main()
