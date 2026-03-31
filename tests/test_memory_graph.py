"""Tests for MemoryGraph — Gate 2 audit fix verification."""

from __future__ import annotations

import os
import tempfile

import pytest


def make_graph(tmp_path: str):
    """Create a MemoryGraph backed by a temp DB."""
    from nima_core.storage.memory_graph import MemoryGraph

    return MemoryGraph(db_path=tmp_path)


def test_build_from_memories_stats_non_zero():
    """build_from_memories() must return non-zero entity/edge counts when given matching memories.

    This was broken: stats queries ran after the sqlite3 context manager closed
    the connection, so counts were never populated. The fix moves them inside the
    with block. This test asserts the fix is present and working.
    """
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        graph = make_graph(tmp_path)

        memories = [
            {
                "what": "David and Melissa talked about nima and memory consolidation.",
                "who": "david",
                "timestamp": "2026-03-01T10:00:00",
                "emotions": ["excited"],
            },
            {
                "what": "Lilu worked on openclaw and embeddings research.",
                "who": "lilu",
                "timestamp": "2026-03-02T12:00:00",
                "emotions": [],
            },
        ]

        stats = graph.build_from_memories(memories)

        assert stats["memories_processed"] == 2, (
            f"Expected 2 memories processed, got {stats['memories_processed']}"
        )
        assert stats["entities_created"] > 0, (
            f"entities_created should be > 0 but got {stats['entities_created']}. "
            "This indicates the context manager bug is still present."
        )
        assert stats["edges_created"] > 0, (
            f"edges_created should be > 0 but got {stats['edges_created']}. "
            "This indicates the context manager bug is still present."
        )
    finally:
        os.unlink(tmp_path)


def test_build_from_memories_empty_input():
    """build_from_memories() with empty list returns zero stats without error."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        graph = make_graph(tmp_path)
        stats = graph.build_from_memories([])

        assert stats["memories_processed"] == 0
        assert stats["entities_created"] == 0
        assert stats["edges_created"] == 0
    finally:
        os.unlink(tmp_path)
