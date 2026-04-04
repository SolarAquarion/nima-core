"""AC-9: build_from_memories() is incremental."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest


def test_build_from_memories_incremental():
    """Calling build_from_memories twice should not wipe entities from the first call."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.memory_graph import MemoryGraph

        graph = MemoryGraph(db_path=tmp_path, ner_extractor=None)

        # First batch of memories
        batch1 = [
            {"what": "Alice loves programming in Python", "who": "alice"},
            {"what": "Bob enjoys hiking in the mountains", "who": "bob"},
        ]
        stats1 = graph.build_from_memories(batch1)
        assert stats1["memories_processed"] > 0, "First batch processed zero memories"

        # Count entities after first build
        import sqlite3

        conn = sqlite3.connect(tmp_path)
        count1 = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        conn.close()

        assert count1 > 0, "No entities created after first build"

        # Second batch: overlapping (same memories) + new
        batch2 = [
            {"what": "Alice loves programming in Python", "who": "alice"},  # overlap
            {"what": "Bob enjoys hiking in the mountains", "who": "bob"},  # overlap
            {"what": "Charlie studies machine learning", "who": "charlie"},  # new
        ]
        stats2 = graph.build_from_memories(batch2)

        # Overlapping memories should be skipped
        assert stats2["memories_skipped"] >= 2, (
            f"Expected at least 2 skipped (overlap), got {stats2['memories_skipped']}"
        )

        # Count entities after second build
        conn = sqlite3.connect(tmp_path)
        count2 = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        conn.close()

        # Original entities should still exist AND new ones added
        assert count2 >= count1, (
            f"Entities decreased: {count1} -> {count2} (not incremental)"
        )
    finally:
        Path(tmp_path).unlink(missing_ok=True)
