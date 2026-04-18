#!/usr/bin/env python3
"""Migration 004: NULL-out knowledge_relations.memory_id orphans.

knowledge_relations was written by the old ``_extract_and_persist_ner`` path
in server.py (removed in commit 238214c) with memory_id linking back to
memory_nodes.id. Memory pruning / namespace backfill have since deleted
many of those memories, leaving orphan rows where ``memory_id →
memory_nodes(id)`` is dangling.

The FK is declared ``ON DELETE CASCADE`` but was not enforced at write time,
so the orphans slipped through. Under ``PRAGMA foreign_keys = ON`` they
make ``PRAGMA foreign_key_check`` noisy.

The relation itself is still meaningful (the entity pair is real), only
its back-pointer to the source memory is broken. ``memory_id`` is
nullable, so the safe repair is to NULL it out — relation stays queryable
from the entity side, FK check stops complaining.

Idempotent via the ``idempotency_guard`` — also skips entirely when the
required tables don't exist (e.g. bootstrap against a brand-new nima.db),
so the runner is safe to invoke before schema init has fully populated.

Usage:
    python -m nima_core.storage.migrations.004_cleanup_orphans [--dry-run]
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional

from .nima_runner import nima_migration, run_migration_cli


_REQUIRED_TABLES = ("knowledge_relations", "memory_nodes")

_ORPHAN_QUERY = """
SELECT COUNT(*)
FROM knowledge_relations kr
WHERE kr.memory_id IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM memory_nodes m WHERE m.id = kr.memory_id
  )
"""


def _guard(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    # Required-tables guard: running this migration against a fresh or
    # partially initialized nima.db would otherwise crash on `no such
    # table` instead of no-opping.
    present = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name IN ('knowledge_relations','memory_nodes')"
        ).fetchall()
    }
    missing = set(_REQUIRED_TABLES) - present
    if missing:
        return {
            "skipped": True,
            "reason": f"required tables missing: {sorted(missing)}",
        }

    orphan_count = conn.execute(_ORPHAN_QUERY).fetchone()[0]
    if orphan_count == 0:
        return {"skipped": True, "reason": "no orphan memory_id refs"}
    return None


@nima_migration(
    version=4,
    name="cleanup_orphans",
    idempotency_guard=_guard,
)
def migrate(conn: sqlite3.Connection) -> Dict[str, Any]:
    """NULL out knowledge_relations.memory_id for rows whose memory was deleted."""
    orphan_count = conn.execute(_ORPHAN_QUERY).fetchone()[0]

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
    cleared = cur.rowcount

    # Scoped FK verification on the table we touched — inside the transaction
    # so any violation triggers ROLLBACK rather than leaving half-repaired state.
    remaining = conn.execute("PRAGMA foreign_key_check('knowledge_relations')").fetchall()
    mem_violations = [r for r in remaining if r[2] == "memory_nodes"]
    if mem_violations:
        raise RuntimeError(
            f"Orphan clear incomplete — still {len(mem_violations)} "
            f"memory_nodes refs dangling"
        )

    return {"orphans_found": orphan_count, "orphans_cleared": cleared}


if __name__ == "__main__":
    run_migration_cli(
        migrate,
        description="NULL out orphan memory_id refs in knowledge_relations",
    )
