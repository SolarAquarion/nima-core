#!/usr/bin/env python3
"""Migration 002: Deduplicate entities table + add UNIQUE index.

Data-repair migration that:
  1. Collapses duplicate entities (same LOWER(name), type, workspace_path)
     into a single winner row (lowest id).
  2. Remaps all FK references in edges, knowledge_relations, and
     memory_entities to point at winners before deleting losers.
  3. Creates UNIQUE INDEX ux_entities_name_type_ws to prevent future
     duplicates (INSERT OR IGNORE semantics after migration).

Target database: NIMA_DB_PATH (~/.nima/memory/nima.db)
Does NOT touch memory_graph.db (legacy, left dormant).

Idempotent: if ux_entities_name_type_ws already exists the migration
returns {"skipped": True} without touching data. Safe to register in
run_all_migrations() — no-op after first successful run.

Usage:
    python -m nima_core.storage.migrations.002_dedup_entities [--dry-run]
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
from typing import Any, Dict

from nima_core.config import NIMA_DB_PATH as _NIMA_DB_PATH

logger = logging.getLogger("nima.migrations.002_dedup_entities")

DEFAULT_DB_PATH = str(_NIMA_DB_PATH)


def migrate(nima_db_path: str = DEFAULT_DB_PATH, dry_run: bool = False) -> Dict[str, Any]:
    """
    Idempotent entity dedup migration.

    Args:
        nima_db_path: Path to nima.db.
        dry_run: If True, runs the full transaction then ROLLBACK (safe preview).

    Returns:
        Audit dict with keys: skipped, losers, dry_run, committed.
    """
    conn = sqlite3.connect(nima_db_path, timeout=30.0)
    conn.isolation_level = None  # manual transaction control

    try:
        conn.execute("PRAGMA foreign_keys = ON")

        # ------------------------------------------------------------------
        # Idempotency guard: if the UNIQUE index already exists, we're done.
        # Prevents this migration from re-running on every MemoryGraph.__init__.
        # ------------------------------------------------------------------
        existing = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='index' AND name='ux_entities_name_type_ws'"
        ).fetchone()
        if existing:
            return {"skipped": True, "reason": "UNIQUE index already present"}

        conn.execute("BEGIN IMMEDIATE")
        audit: Dict[str, Any] = {"dry_run": dry_run}

        try:
            # ------------------------------------------------------------------
            # Quarantine: keep a 30-day rollback snapshot of rows we'll delete.
            # Restore: INSERT OR IGNORE INTO entities SELECT * FROM entities_quarantine_20260415
            # ------------------------------------------------------------------
            conn.execute("""
                CREATE TABLE IF NOT EXISTS entities_quarantine_20260415 AS
                SELECT * FROM entities WHERE 0
            """)

            # ------------------------------------------------------------------
            # Winners: keep the lowest id per (LOWER(TRIM(name)), type, workspace_path)
            # ------------------------------------------------------------------
            conn.execute("""
                CREATE TEMP TABLE _winners AS
                SELECT
                    MIN(id) AS win_id,
                    LOWER(TRIM(name))           AS k_name,
                    type                        AS k_type,
                    COALESCE(workspace_path,'') AS k_ws
                FROM entities
                GROUP BY LOWER(TRIM(name)), type, COALESCE(workspace_path,'')
            """)

            # ------------------------------------------------------------------
            # Losers: every row that isn't the winner for its key
            # ------------------------------------------------------------------
            conn.execute("""
                CREATE TEMP TABLE _losers AS
                SELECT e.id AS lose_id, w.win_id
                FROM entities e
                JOIN _winners w
                  ON  LOWER(TRIM(e.name)) = w.k_name
                 AND  e.type = w.k_type
                 AND  COALESCE(e.workspace_path,'') = w.k_ws
                WHERE e.id != w.win_id
            """)

            loser_ids = [r[0] for r in conn.execute("SELECT lose_id FROM _losers")]
            audit["losers"] = len(loser_ids)

            if loser_ids:
                # Quarantine losers before any delete
                conn.execute("""
                    INSERT OR IGNORE INTO entities_quarantine_20260415
                    SELECT e.* FROM entities e
                    JOIN _losers l ON e.id = l.lose_id
                """)

                # --------------------------------------------------------------
                # Remap edges.source_id
                # UPDATE OR IGNORE handles existing (winner, target, relationship);
                # DELETE cleans stragglers that couldn't be remapped.
                # --------------------------------------------------------------
                conn.execute("""
                    UPDATE OR IGNORE edges
                    SET source_id = (
                        SELECT win_id FROM _losers WHERE lose_id = edges.source_id
                    )
                    WHERE source_id IN (SELECT lose_id FROM _losers)
                """)
                conn.execute(
                    "DELETE FROM edges WHERE source_id IN (SELECT lose_id FROM _losers)"
                )

                # Remap edges.target_id
                conn.execute("""
                    UPDATE OR IGNORE edges
                    SET target_id = (
                        SELECT win_id FROM _losers WHERE lose_id = edges.target_id
                    )
                    WHERE target_id IN (SELECT lose_id FROM _losers)
                """)
                conn.execute(
                    "DELETE FROM edges WHERE target_id IN (SELECT lose_id FROM _losers)"
                )

                # Delete self-loops created by the remap
                conn.execute("DELETE FROM edges WHERE source_id = target_id")

                # --------------------------------------------------------------
                # Remap knowledge_relations — no UNIQUE constraint, plain UPDATE safe
                # --------------------------------------------------------------
                conn.execute("""
                    UPDATE knowledge_relations
                    SET source_entity_id = (
                        SELECT win_id FROM _losers
                        WHERE lose_id = knowledge_relations.source_entity_id
                    )
                    WHERE source_entity_id IN (SELECT lose_id FROM _losers)
                """)
                conn.execute("""
                    UPDATE knowledge_relations
                    SET target_entity_id = (
                        SELECT win_id FROM _losers
                        WHERE lose_id = knowledge_relations.target_entity_id
                    )
                    WHERE target_entity_id IN (SELECT lose_id FROM _losers)
                """)

                # --------------------------------------------------------------
                # Remap memory_entities — PK is (memory_id, entity_id).
                # Delete conflicts before updating so PK constraint isn't violated.
                # --------------------------------------------------------------
                conn.execute("""
                    DELETE FROM memory_entities
                    WHERE entity_id IN (SELECT lose_id FROM _losers)
                      AND memory_id IN (
                          SELECT me2.memory_id FROM memory_entities me2
                          JOIN _losers ll ON me2.entity_id = ll.win_id
                          WHERE ll.lose_id = memory_entities.entity_id
                      )
                """)
                conn.execute("""
                    UPDATE memory_entities
                    SET entity_id = (
                        SELECT win_id FROM _losers WHERE lose_id = memory_entities.entity_id
                    )
                    WHERE entity_id IN (SELECT lose_id FROM _losers)
                """)

                # --------------------------------------------------------------
                # Merge occurrence_count + date ranges onto winners
                # --------------------------------------------------------------
                conn.execute("""
                    UPDATE entities
                    SET
                        occurrence_count = occurrence_count + (
                            SELECT COALESCE(SUM(l2.occurrence_count), 0)
                            FROM entities l2
                            JOIN _losers ll ON l2.id = ll.lose_id
                            WHERE ll.win_id = entities.id
                        ),
                        first_seen = MIN(
                            COALESCE(first_seen, 9999999999),
                            COALESCE((
                                SELECT MIN(l2.first_seen)
                                FROM entities l2
                                JOIN _losers ll ON l2.id = ll.lose_id
                                WHERE ll.win_id = entities.id
                            ), 9999999999)
                        ),
                        last_seen = MAX(
                            COALESCE(last_seen, 0),
                            COALESCE((
                                SELECT MAX(l2.last_seen)
                                FROM entities l2
                                JOIN _losers ll ON l2.id = ll.lose_id
                                WHERE ll.win_id = entities.id
                            ), 0)
                        )
                    WHERE id IN (SELECT DISTINCT win_id FROM _losers)
                """)

                # Delete loser rows
                conn.execute(
                    "DELETE FROM entities WHERE id IN (SELECT lose_id FROM _losers)"
                )

            # ------------------------------------------------------------------
            # UNIQUE index — prevents new duplicates; INSERT OR IGNORE uses this
            # ------------------------------------------------------------------
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_entities_name_type_ws "
                "ON entities(LOWER(TRIM(name)), type, COALESCE(workspace_path,''))"
            )

            # ------------------------------------------------------------------
            # Post-migration integrity checks — INSIDE transaction so any violation
            # triggers ROLLBACK rather than leaving the DB in a bad state.
            # ------------------------------------------------------------------
            # Scope FK check to tables touched by entity dedup only.
            # knowledge_relations has pre-existing memory_id→memory_nodes
            # orphans that predate this migration and are unrelated to entity
            # dedup. A broad PRAGMA foreign_key_check would fail on those.
            _entity_fk_tables = ("edges", "memory_entities")
            fk_violations = []
            for _t in _entity_fk_tables:
                fk_violations.extend(
                    conn.execute(f"PRAGMA foreign_key_check('{_t}')").fetchall()
                )
            if fk_violations:
                raise RuntimeError(f"FK violations after dedup: {fk_violations}")

            orphan_edges = conn.execute("""
                SELECT COUNT(1) FROM edges
                WHERE source_id NOT IN (SELECT id FROM entities)
                   OR target_id NOT IN (SELECT id FROM entities)
            """).fetchone()[0]

            orphan_krel = conn.execute("""
                SELECT COUNT(1) FROM knowledge_relations
                WHERE source_entity_id NOT IN (SELECT id FROM entities)
                   OR target_entity_id NOT IN (SELECT id FROM entities)
            """).fetchone()[0]

            if orphan_edges or orphan_krel:
                raise RuntimeError(
                    f"Orphan references after dedup — edges: {orphan_edges}, "
                    f"krel: {orphan_krel}"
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
    parser = argparse.ArgumentParser(description="Dedup entities table in nima.db")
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
        print(f"{prefix}Dedup complete: {result}")


if __name__ == "__main__":
    main()
