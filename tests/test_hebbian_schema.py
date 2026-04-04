"""AC-1: unified_db and hebbian_updater create hebbian_edges with identical schemas."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest


def _get_columns(conn, table: str) -> list[str]:
    """Return column names for a table."""
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [row[1] for row in rows]


def test_hebbian_edges_schema_matches():
    """Both unified_db and hebbian_updater must create hebbian_edges with the same columns."""
    fd1, path1 = tempfile.mkstemp(suffix=".db")
    os.close(fd1)
    fd2, path2 = tempfile.mkstemp(suffix=".db")
    os.close(fd2)

    try:
        # Schema from unified_db
        from nima_core.storage.unified_db import get_unified_conn

        conn1 = get_unified_conn(db_path=path1)
        cols_unified = _get_columns(conn1, "hebbian_edges")
        conn1.close()

        # Schema from hebbian_updater
        from nima_core.storage.hebbian_updater import HebbianGraphUpdater

        updater = HebbianGraphUpdater(db_path=path2)
        import sqlite3

        conn2 = sqlite3.connect(path2)
        cols_hebbian = _get_columns(conn2, "hebbian_edges")
        conn2.close()

        assert cols_unified == cols_hebbian, (
            f"Schema mismatch: unified_db={cols_unified}, hebbian_updater={cols_hebbian}"
        )

        expected = {"node_a", "node_b", "weight", "co_activations", "last_updated"}
        assert set(cols_unified) == expected, f"Unexpected columns: {cols_unified}"
    finally:
        Path(path1).unlink(missing_ok=True)
        Path(path2).unlink(missing_ok=True)
