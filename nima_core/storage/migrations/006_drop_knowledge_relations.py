#!/usr/bin/env python3
"""Migration 006: drop the knowledge_relations table and its indexes.

``knowledge_relations`` was the write target of ``_extract_and_persist_ner``
in server.py (removed in a past commit). The NER pipeline now writes
equivalent entity-to-entity graph edges into the ``edges`` table
(source_id, target_id, relationship, fact). The table has been empty since
that writer was removed; all precognition code has been updated to query
``edges`` instead (see nima_core/precognition/miner.py).

This migration drops:
  * Table:  knowledge_relations
  * Indexes (if any remain): idx_knowledge_relations_source,
                              idx_knowledge_relations_target,
                              idx_knowledge_relations_relation,
                              idx_knowledge_relations_memory

Idempotent: the guard skips immediately when the table no longer exists.

Usage:
    python -m nima_core.storage.migrations.006_drop_knowledge_relations [--dry-run]
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional

from .nima_runner import nima_migration, run_migration_cli


_INDEXES_TO_DROP = (
    "idx_knowledge_relations_source",
    "idx_knowledge_relations_target",
    "idx_knowledge_relations_relation",
    "idx_knowledge_relations_memory",
)


def _guard(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    """Short-circuit when knowledge_relations is already gone."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_relations'"
    ).fetchone()
    if row is None:
        return {"skipped": True, "reason": "knowledge_relations table does not exist"}
    return None


@nima_migration(
    version=6,
    name="drop_knowledge_relations",
    idempotency_guard=_guard,
)
def migrate(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Drop knowledge_relations table and its indexes."""
    dropped_indexes = []
    for idx in _INDEXES_TO_DROP:
        conn.execute(f"DROP INDEX IF EXISTS {idx}")
        dropped_indexes.append(idx)

    conn.execute("DROP TABLE IF EXISTS knowledge_relations")

    return {
        "table_dropped": "knowledge_relations",
        "indexes_dropped": dropped_indexes,
    }


if __name__ == "__main__":
    run_migration_cli(
        migrate,
        description="Drop the empty knowledge_relations table and its indexes",
    )
