"""Migration 008: add follow_up_items table for retrospective scanner.

Idempotent — skips if table already exists.

Usage:
    python -m nima_core.storage.migrations.008_follow_up_items [--dry-run]
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional

from .nima_runner import nima_migration, run_migration_cli


def _guard(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    """Skip migration when follow_up_items table already exists."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='follow_up_items'"
    ).fetchone()
    if row is not None:
        return {"skipped": True, "reason": "follow_up_items table already exists"}
    return None


@nima_migration(
    version=8,
    name="follow_up_items",
    idempotency_guard=_guard,
)
def migrate(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Create follow_up_items table and urgency index."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS follow_up_items (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            subject TEXT NOT NULL,
            summary TEXT NOT NULL,
            last_seen_ms INTEGER NOT NULL,
            urgency REAL NOT NULL,
            memory_ids TEXT,           -- JSON array of memory_node ids
            scanned_at_ms INTEGER NOT NULL,
            dismissed INTEGER DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_follow_up_urgency
            ON follow_up_items (dismissed, urgency DESC)
    """)
    return {"created": "follow_up_items"}


if __name__ == "__main__":
    run_migration_cli(
        migrate,
        description="Add follow_up_items table for retrospective scanner",
    )
