"""AC-12: Dream vectors can be stored and queried."""

from __future__ import annotations

import os
import struct
import tempfile
import time
from pathlib import Path

import pytest


def test_dream_vectors_store_and_query():
    """Insert a dream vector, query it back, verify it matches."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.unified_db import get_unified_conn

        conn = get_unified_conn(db_path=tmp_path)

        # Verify dream_vectors table exists
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "dream_vectors" in tables, "dream_vectors table not created"

        # Insert a dream vector
        session_id = "test-session-001"
        vector_data = struct.pack("4f", 0.1, 0.2, 0.3, 0.4)
        now = int(time.time())

        conn.execute(
            "INSERT INTO dream_vectors (session_id, vector, created_at) VALUES (?, ?, ?)",
            (session_id, vector_data, now),
        )
        conn.commit()

        # Query it back
        row = conn.execute(
            "SELECT session_id, vector, created_at FROM dream_vectors WHERE session_id = ?",
            (session_id,),
        ).fetchone()

        assert row is not None, "Dream vector not found after insert"
        assert row[0] == session_id
        assert row[1] == vector_data
        assert row[2] == now

        conn.close()
    finally:
        Path(tmp_path).unlink(missing_ok=True)
