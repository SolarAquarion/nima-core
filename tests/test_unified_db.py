"""Tests for NIMA 2.0 unified database (Phase 0)."""

from __future__ import annotations

import json
import os
import sqlite3
import struct
import tempfile
from pathlib import Path


def make_temp_conn():
    """Create a temp unified connection for testing."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    from nima_core.storage.unified_db import get_unified_conn

    conn = get_unified_conn(db_path=tmp_path)
    return conn, tmp_path


def test_schema_creation():
    """All core tables should exist after get_unified_conn()."""
    conn, path = make_temp_conn()
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    expected = {
        "memory_nodes",
        "memory_edges",
        "memory_turns",
        "embedding_cache",
        "tool_call_memories",
        "profiles",
        "nima_insights",
        "nima_patterns",
    }
    for table in expected:
        assert table in tables, f"Missing table: {table}"
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_insert_and_retrieve_memory_node():
    """Insert a memory_node and verify it exists."""
    conn, path = make_temp_conn()
    conn.execute(
        "INSERT INTO memory_nodes (id, text, layer, who) VALUES (1, 'hello world', 'episodic', 'test')"
    )
    conn.commit()
    row = conn.execute("SELECT text FROM memory_nodes WHERE id=1").fetchone()
    assert row is not None
    assert row[0] == "hello world"
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_memory_nodes_include_memcell_columns():
    conn, path = make_temp_conn()
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(memory_nodes)").fetchall()
    }
    expected = {
        "core_fact",
        "extraction_status",
        "topic",
        "affect_signal",
        "importance_hint",
        "memory_type",
        "relationships",
        "entities",
    }
    assert expected.issubset(columns)
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_memcell_columns_migrate_and_extraction_status_flows():
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    raw_conn = sqlite3.connect(tmp_path)
    raw_conn.execute(
        """CREATE TABLE memory_nodes (
               id INTEGER PRIMARY KEY,
               timestamp INTEGER,
               layer TEXT,
               text TEXT,
               summary TEXT,
               who TEXT,
               affect_json TEXT,
               session_key TEXT,
               conversation_id TEXT,
               turn_id TEXT,
               created_at INTEGER,
               embedding BLOB,
               fe_score REAL,
               strength REAL,
               decay_rate REAL,
               last_accessed INTEGER,
               is_ghost INTEGER DEFAULT 0,
               dismissal_count INTEGER DEFAULT 0,
               themes TEXT,
               recall_total INTEGER DEFAULT 0,
               recall_successes INTEGER DEFAULT 0,
               bayes_confidence REAL DEFAULT 0.5,
               workspace_path TEXT
           )"""
    )
    raw_conn.execute(
        "INSERT INTO memory_nodes (id, timestamp, layer, text, summary, who, fe_score) "
        "VALUES (1, 1000, 'input', 'Nova fixed the extractor', 'Nova fixed the extractor', 'user', 0.9)"
    )
    raw_conn.commit()
    raw_conn.close()

    from nima_core.cognition.memory_kernel_extractor import (
        MemoryKernel,
        MemoryKernelExtractor,
    )
    from nima_core.storage.unified_db import get_unified_conn

    conn = get_unified_conn(db_path=tmp_path)
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(memory_nodes)").fetchall()
    }
    assert {
        "core_fact",
        "extraction_status",
        "topic",
        "affect_signal",
        "importance_hint",
        "memory_type",
        "relationships",
        "entities",
    }.issubset(columns)
    status = conn.execute(
        "SELECT extraction_status FROM memory_nodes WHERE id = 1"
    ).fetchone()
    assert status is not None
    assert status[0] == "pending"
    conn.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
    conn.commit()
    conn.close()

    extractor = MemoryKernelExtractor(api_key="test-key", db_path=tmp_path)
    pending = extractor.get_pending_memories(limit=10)
    assert [row["id"] for row in pending] == [1]

    cell = MemoryKernel(
        core_fact="Nova fixed the extractor bug.",
        entities=["Nova", "MemCellExtractor"],
        topic="software",
        affect_signal="neutral",
        importance_hint=0.95,
        memory_type="case",
        relationships=[
            {
                "from": "Nova",
                "to": "MemCellExtractor",
                "relation": "fixed",
            }
        ],
    )

    assert extractor.persist_to_db(1, cell) is True

    conn = get_unified_conn(db_path=tmp_path)
    row = conn.execute(
        "SELECT core_fact, entities, topic, affect_signal, importance_hint, memory_type, relationships, extraction_status "
        "FROM memory_nodes WHERE id = 1"
    ).fetchone()
    assert row is not None
    assert row[0] == cell.core_fact
    assert json.loads(row[1]) == cell.entities
    assert row[2] == cell.topic
    assert row[3] == cell.affect_signal
    assert row[4] == cell.importance_hint
    assert row[5] == cell.memory_type
    assert json.loads(row[6]) == cell.relationships
    assert row[7] == "done"
    conn.close()

    assert extractor.get_pending_memories(limit=10) == []
    Path(tmp_path).unlink(missing_ok=True)


def test_memories_vec_virtual_table():
    """sqlite-vec virtual table should accept embeddings."""
    conn, path = make_temp_conn()

    embedding = [0.1] * 768
    conn.execute(
        "INSERT INTO memory_nodes (id, text, layer) VALUES (42, 'test vec', 'episodic')"
    )
    # sqlite-vec stores embeddings as JSON array or binary
    conn.execute(
        "INSERT INTO memories_vec(memory_id, embedding) VALUES (?, ?)",
        (42, json.dumps(embedding)),
    )
    conn.commit()
    row = conn.execute(
        "SELECT memory_id FROM memories_vec WHERE memory_id=42"
    ).fetchone()
    assert row is not None
    assert row[0] == 42
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_sqlean_uuid4():
    """sqlean should provide uuid4() function."""
    conn, path = make_temp_conn()
    row = conn.execute("SELECT uuid4()").fetchone()
    assert row is not None
    uuid_val = row[0]
    assert len(uuid_val) == 36  # UUID format: 8-4-4-4-12
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_fts_search():
    """Full-text search should find inserted memory."""
    conn, path = make_temp_conn()
    conn.execute(
        "INSERT INTO memory_nodes (id, text, layer, who) VALUES (10, 'quantum entanglement physics', 'semantic', 'nova')"
    )
    conn.commit()
    # Rebuild FTS index
    conn.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
    conn.commit()
    rows = conn.execute(
        "SELECT rowid FROM memory_fts WHERE memory_fts MATCH 'quantum'"
    ).fetchall()
    assert len(rows) > 0
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_unified_retrieve_fts():
    """unified_retrieve should return results via FTS."""
    conn, path = make_temp_conn()
    from nima_core.storage.unified_db import unified_retrieve

    conn.execute(
        "INSERT INTO memory_nodes (id, text, layer, who) VALUES (20, 'machine learning neural networks', 'episodic', 'nova')"
    )
    conn.commit()
    conn.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
    conn.commit()
    results = unified_retrieve(conn, "machine learning", None, limit=5)
    assert isinstance(results, list)
    assert len(results) > 0
    conn.close()
    Path(path).unlink(missing_ok=True)


def test_unified_retrieve_vec():
    """unified_retrieve should return results via vector search."""
    conn, path = make_temp_conn()
    from nima_core.storage.unified_db import unified_retrieve

    conn.execute(
        "INSERT INTO memory_nodes (id, text, layer, who) VALUES (30, 'vector search test', 'episodic', 'nova')"
    )
    conn.commit()
    embedding = [0.1] * 768
    vec_bytes = struct.pack(f"{len(embedding)}f", *embedding)
    conn.execute(
        "INSERT INTO memories_vec(memory_id, embedding) VALUES (?, ?)",
        (30, vec_bytes),
    )
    conn.commit()
    results = unified_retrieve(conn, "", embedding, limit=5)
    assert isinstance(results, list)
    assert len(results) > 0
    assert results[0]["id"] == 30
    conn.close()
    Path(path).unlink(missing_ok=True)
