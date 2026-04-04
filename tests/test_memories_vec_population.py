"""AC-2: Storing a memory populates memories_vec."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest


def test_insert_memory_vec_populates_table():
    """insert_memory_vec should add a row to memories_vec matching the memory_nodes id."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.unified_db import (
            get_unified_conn,
            insert_memory_vec,
            _HAS_SQLITE_VEC,
        )

        if not _HAS_SQLITE_VEC:
            pytest.skip("sqlite_vec not installed — cannot test memories_vec")

        conn = get_unified_conn(db_path=tmp_path)

        # Insert a memory node
        conn.execute(
            "INSERT INTO memory_nodes (id, text, layer, who) "
            "VALUES (99, 'test memory', 'episodic', 'tester')"
        )
        conn.commit()

        # Count before
        before = conn.execute("SELECT count(*) FROM memories_vec").fetchone()[0]

        # Insert into memories_vec
        embedding = json.dumps([0.1] * 768)
        insert_memory_vec(conn, 99, embedding)
        conn.commit()

        # Count after
        after = conn.execute("SELECT count(*) FROM memories_vec").fetchone()[0]
        assert after == before + 1, f"Expected count to increase by 1, got {before} -> {after}"

        # Verify memory_id matches
        row = conn.execute(
            "SELECT memory_id FROM memories_vec WHERE memory_id = 99"
        ).fetchone()
        assert row is not None, "memory_id 99 not found in memories_vec"
        assert row[0] == 99

        conn.close()
    finally:
        Path(tmp_path).unlink(missing_ok=True)
