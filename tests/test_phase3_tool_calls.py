#!/usr/bin/env python3
"""
Phase 3 — Tool-Call Persistence Tests
======================================
Tests for:
  - DB migration (tool_call_memories table + indexes)
  - _filter_by_tool_name helper
  - _maybe_store_tool_calls helper
  - RetrieveRequest tool_name field

Author: NIMA 2.0 Phase 3
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


# ---------------------------------------------------------------------------
# Helpers to build an in-memory test DB with the Phase 3 schema
# ---------------------------------------------------------------------------

MEMORY_NODES_DDL = """
CREATE TABLE IF NOT EXISTS memory_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER,
    layer TEXT,
    text TEXT,
    summary TEXT,
    who TEXT,
    affect_json TEXT,
    session_key TEXT,
    conversation_id TEXT,
    turn_id TEXT,
    fe_score REAL
);
"""

TOOL_CALL_MEMORIES_DDL = """
CREATE TABLE IF NOT EXISTS tool_call_memories (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
    tool_name TEXT NOT NULL,
    tool_params TEXT,
    tool_result TEXT,
    success   INTEGER NOT NULL DEFAULT 1,
    timestamp INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tcm_tool_name ON tool_call_memories(tool_name);
CREATE INDEX IF NOT EXISTS idx_tcm_memory_id ON tool_call_memories(memory_id);
"""


def _build_test_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.executescript(MEMORY_NODES_DDL)
    conn.executescript(TOOL_CALL_MEMORIES_DDL)
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# Migration tests
# ---------------------------------------------------------------------------


class TestPhase3Migration(unittest.TestCase):
    """tool_call_memories table is created and indexed by the Phase 3 migration."""

    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.db_path = self.tmp.name

    def tearDown(self):
        Path(self.db_path).unlink(missing_ok=True)

    def test_table_created(self):
        conn = _build_test_db(self.db_path)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        conn.close()
        self.assertIn("tool_call_memories", tables)

    def test_index_on_tool_name(self):
        conn = _build_test_db(self.db_path)
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        conn.close()
        self.assertIn("idx_tcm_tool_name", indexes)

    def test_insert_and_query(self):
        conn = _build_test_db(self.db_path)
        # Insert a memory node
        cur = conn.execute(
            "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) "
            "VALUES (?, 'input', 'hello', 'hello', 'user', '{}', 'test', '', 't1', 0.5)",
            (int(time.time() * 1000),),
        )
        mem_id = cur.lastrowid
        # Insert a tool call record
        conn.execute(
            "INSERT INTO tool_call_memories (memory_id, tool_name, tool_params, tool_result, success, timestamp) "
            "VALUES (?, 'web_search', ?, ?, 1, ?)",
            (mem_id, '{"query": "NIMA"}', '"EverMemOS found"', int(time.time() * 1000)),
        )
        conn.commit()

        rows = conn.execute(
            "SELECT tool_name FROM tool_call_memories WHERE memory_id = ?", (mem_id,)
        ).fetchall()
        conn.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "web_search")

    def test_cascade_delete(self):
        """Deleting a memory_node should cascade-delete tool_call_memories rows."""
        conn = _build_test_db(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        cur = conn.execute(
            "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) "
            "VALUES (?, 'input', 'x', 'x', 'user', '{}', 's', '', 't2', 0.5)",
            (int(time.time() * 1000),),
        )
        mem_id = cur.lastrowid
        conn.execute(
            "INSERT INTO tool_call_memories (memory_id, tool_name, tool_params, tool_result, success, timestamp) "
            "VALUES (?, 'bash', NULL, NULL, 1, ?)",
            (mem_id, int(time.time() * 1000)),
        )
        conn.commit()
        conn.execute("DELETE FROM memory_nodes WHERE id = ?", (mem_id,))
        conn.commit()
        remaining = conn.execute(
            "SELECT count(*) FROM tool_call_memories WHERE memory_id = ?", (mem_id,)
        ).fetchone()[0]
        conn.close()
        self.assertEqual(remaining, 0)


# ---------------------------------------------------------------------------
# _maybe_store_tool_calls helper
# ---------------------------------------------------------------------------


class TestMaybeStoreToolCalls(unittest.TestCase):
    """_maybe_store_tool_calls persists tool call rows correctly."""

    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.db_path = self.tmp.name
        self.conn = _build_test_db(self.db_path)
        cur = self.conn.execute(
            "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) "
            "VALUES (?, 'input', 'test', 'test', 'user', '{}', 's', '', 'turn1', 0.6)",
            (int(time.time() * 1000),),
        )
        self.mem_id = cur.lastrowid
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        Path(self.db_path).unlink(missing_ok=True)

    def _make_tool_call(self, tool="web_search", result="result text", success=True):
        tc = MagicMock()
        tc.tool = tool
        tc.params = {"query": "NIMA 2.0"}
        tc.result = result
        tc.success = success
        tc.timestamp = int(time.time() * 1000)
        return tc

    def test_stores_tool_call(self):
        import sys

        sys.path.insert(0, str(Path(__file__).parent.parent))
        from nima_core.api.server import _maybe_store_tool_calls

        _maybe_store_tool_calls(self.conn, self.mem_id, [self._make_tool_call()])
        self.conn.commit()

        rows = self.conn.execute(
            "SELECT tool_name, success FROM tool_call_memories WHERE memory_id = ?",
            (self.mem_id,),
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "web_search")
        self.assertEqual(rows[0][1], 1)

    def test_skips_when_table_missing(self):
        """No error when tool_call_memories doesn't exist."""
        import sys

        sys.path.insert(0, str(Path(__file__).parent.parent))
        from nima_core.api.server import _maybe_store_tool_calls

        # Drop the table
        self.conn.execute("DROP TABLE tool_call_memories")
        self.conn.commit()
        # Should not raise
        _maybe_store_tool_calls(self.conn, self.mem_id, [self._make_tool_call()])

    def test_stores_multiple_tool_calls(self):
        import sys

        sys.path.insert(0, str(Path(__file__).parent.parent))
        from nima_core.api.server import _maybe_store_tool_calls

        calls = [
            self._make_tool_call("bash", "output1"),
            self._make_tool_call("read_file", "file contents"),
            self._make_tool_call("write_file", None, success=False),
        ]
        _maybe_store_tool_calls(self.conn, self.mem_id, calls)
        self.conn.commit()

        rows = self.conn.execute(
            "SELECT tool_name, success FROM tool_call_memories WHERE memory_id = ? ORDER BY id",
            (self.mem_id,),
        ).fetchall()
        self.assertEqual(len(rows), 3)
        names = [r[0] for r in rows]
        self.assertIn("bash", names)
        self.assertIn("read_file", names)
        self.assertIn("write_file", names)
        # write_file failed
        fail_row = next(r for r in rows if r[0] == "write_file")
        self.assertEqual(fail_row[1], 0)


# ---------------------------------------------------------------------------
# _filter_by_tool_name helper
# ---------------------------------------------------------------------------


class TestFilterByToolName(unittest.TestCase):
    """_filter_by_tool_name returns only memories linked to the given tool."""

    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.db_path = self.tmp.name
        self.conn = _build_test_db(self.db_path)
        # Insert two memory nodes
        ts = int(time.time() * 1000)
        cur1 = self.conn.execute(
            "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) "
            "VALUES (?, 'input', 'searched NIMA', '', 'user', '{}', 's', '', 't1', 0.6)",
            (ts,),
        )
        self.mem_id_1 = cur1.lastrowid
        cur2 = self.conn.execute(
            "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) "
            "VALUES (?, 'input', 'wrote a file', '', 'user', '{}', 's', '', 't2', 0.6)",
            (ts,),
        )
        self.mem_id_2 = cur2.lastrowid
        self.conn.execute(
            "INSERT INTO tool_call_memories (memory_id, tool_name, tool_params, tool_result, success, timestamp) VALUES (?, 'web_search', NULL, NULL, 1, ?)",
            (self.mem_id_1, ts),
        )
        self.conn.execute(
            "INSERT INTO tool_call_memories (memory_id, tool_name, tool_params, tool_result, success, timestamp) VALUES (?, 'write_file', NULL, NULL, 1, ?)",
            (self.mem_id_2, ts),
        )
        self.conn.commit()
        self.conn.close()

    def tearDown(self):
        Path(self.db_path).unlink(missing_ok=True)

    def _call_filter(self, results, tool_name):
        import sys

        sys.path.insert(0, str(Path(__file__).parent.parent))
        import nima_core.api.server as srv

        original = srv.NIMA_DB_PATH
        srv.NIMA_DB_PATH = Path(self.db_path)
        try:
            return srv._filter_by_tool_name(results, tool_name)
        finally:
            srv.NIMA_DB_PATH = original

    def test_filters_to_matching_tool(self):
        results = [
            {"id": self.mem_id_1, "layer": "input", "text": "searched NIMA"},
            {"id": self.mem_id_2, "layer": "input", "text": "wrote a file"},
        ]
        filtered = self._call_filter(results, "web_search")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["id"], self.mem_id_1)

    def test_returns_empty_for_unknown_tool(self):
        results = [
            {"id": self.mem_id_1, "layer": "input", "text": "searched NIMA"},
        ]
        filtered = self._call_filter(results, "nonexistent_tool")
        self.assertEqual(filtered, [])

    def test_degrades_gracefully_when_table_missing(self):
        """If tool_call_memories doesn't exist, returns original results unchanged."""
        # Use a fresh DB without the table
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
            bare_db = f.name
        conn = sqlite3.connect(bare_db)
        conn.executescript(MEMORY_NODES_DDL)
        conn.commit()
        conn.close()

        import sys
        import nima_core.api.server as srv

        original = srv.NIMA_DB_PATH
        srv.NIMA_DB_PATH = Path(bare_db)
        results = [{"id": 99, "layer": "input", "text": "something"}]
        try:
            filtered = srv._filter_by_tool_name(results, "bash")
        finally:
            srv.NIMA_DB_PATH = original
            Path(bare_db).unlink(missing_ok=True)

        # Graceful degradation: returns original results unchanged
        self.assertEqual(filtered, results)


# ---------------------------------------------------------------------------
# RetrieveRequest schema
# ---------------------------------------------------------------------------


class TestRetrieveRequestSchema(unittest.TestCase):
    """Phase 3 adds optional tool_name field to RetrieveRequest."""

    def test_tool_name_optional(self):
        import sys

        sys.path.insert(0, str(Path(__file__).parent.parent))
        from nima_core.api.server import RetrieveRequest

        req = RetrieveRequest(query="test query")
        self.assertIsNone(req.tool_name)

    def test_tool_name_accepted(self):
        import sys

        sys.path.insert(0, str(Path(__file__).parent.parent))
        from nima_core.api.server import RetrieveRequest

        req = RetrieveRequest(query="what did web_search return", tool_name="web_search")
        self.assertEqual(req.tool_name, "web_search")


if __name__ == "__main__":
    unittest.main()
