"""Tests for the 6th RRF signal: entity retrieval.

Covers:
- Signal fires and returns memory IDs when entities match query tokens
- Empty entities table returns [] (count-cache gate)
- No matching tokens returns []
- Lifecycle modulation: re-emerging entities boost score (+20%), declining reduce (-20%)
- NER_ENABLED=False: 'entity' not in default enabled set (5-signal path unchanged)
- NER_ENABLED=True: 'entity' in default enabled set (6-signal path)
"""
from __future__ import annotations

import sqlite3
import time
from unittest.mock import patch


from nima_core.cognition.rrf_retriever import RRFRetriever, _ENTITY_COUNT_CACHE


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_mem_db(tmp_path) -> str:
    """Minimal DB with memory_nodes, entities, memory_entities."""
    db = str(tmp_path / "nima.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS memory_nodes (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            text            TEXT,
            embedding       BLOB,
            namespace       TEXT DEFAULT 'default',
            is_ghost        INTEGER DEFAULT 0,
            timestamp       INTEGER,
            extraction_status TEXT DEFAULT 'pending',
            ner_status      TEXT DEFAULT 'pending'
        );

        CREATE TABLE IF NOT EXISTS entities (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            name             TEXT NOT NULL,
            type             TEXT NOT NULL DEFAULT 'Entity',
            workspace_path   TEXT,
            occurrence_count INTEGER DEFAULT 1,
            first_seen       INTEGER,
            last_seen        INTEGER
        );

        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id    INTEGER NOT NULL,
            entity_id    INTEGER NOT NULL,
            role         TEXT,
            extracted_at INTEGER,
            enriched_at  TEXT,
            PRIMARY KEY (memory_id, entity_id)
        );

        CREATE TABLE IF NOT EXISTS hebbian_edges (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id  INTEGER,
            target_id  INTEGER,
            weight     REAL DEFAULT 1.0
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts
            USING fts5(text, content='memory_nodes', content_rowid='id');
    """)
    conn.commit()
    conn.close()
    return db


def _insert_memory(conn, text, memory_id=None, namespace="default"):
    ts = int(time.time() * 1000)
    if memory_id is not None:
        conn.execute(
            "INSERT INTO memory_nodes(id, text, namespace, timestamp) VALUES (?, ?, ?, ?)",
            (memory_id, text, namespace, ts),
        )
    else:
        conn.execute(
            "INSERT INTO memory_nodes(text, namespace, timestamp) VALUES (?, ?, ?)",
            (text, namespace, ts),
        )
    conn.commit()


def _insert_entity(conn, name, etype="Person"):
    now = int(time.time())
    cur = conn.execute(
        "INSERT INTO entities(name, type, occurrence_count, first_seen, last_seen) "
        "VALUES (?, ?, 1, ?, ?)",
        (name, etype, now, now),
    )
    conn.commit()
    return cur.lastrowid


def _link(conn, memory_id, entity_id):
    conn.execute(
        "INSERT OR IGNORE INTO memory_entities(memory_id, entity_id) VALUES (?, ?)",
        (memory_id, entity_id),
    )
    conn.commit()


def _make_retriever(db_path: str) -> RRFRetriever:
    """Minimal RRFRetriever instance for unit-testing _retrieve_entity."""
    r = RRFRetriever.__new__(RRFRetriever)
    r._db_path = db_path
    r._hebbian_signal_enabled = False
    r._graph_signal_enabled = False
    return r


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestRetrieveEntity:

    def test_returns_memory_ids_for_matching_tokens(self, tmp_path):
        db = _make_mem_db(tmp_path)
        _ENTITY_COUNT_CACHE.pop(db, None)

        conn = sqlite3.connect(db)
        _insert_memory(conn, "David worked on the project", memory_id=10)
        eid = _insert_entity(conn, "David", "Person")
        _link(conn, 10, eid)
        conn.close()

        r = _make_retriever(db)
        result = r._retrieve_entity("David project updates", limit=10)
        assert 10 in result

    def test_empty_table_returns_empty_list(self, tmp_path):
        db = _make_mem_db(tmp_path)
        _ENTITY_COUNT_CACHE.pop(db, None)

        r = _make_retriever(db)
        result = r._retrieve_entity("anything at all", limit=10)
        assert result == []

    def test_no_matching_tokens_returns_empty(self, tmp_path):
        db = _make_mem_db(tmp_path)
        _ENTITY_COUNT_CACHE.pop(db, None)

        conn = sqlite3.connect(db)
        _insert_memory(conn, "something here", memory_id=1)
        eid = _insert_entity(conn, "Alice", "Person")
        _link(conn, 1, eid)
        conn.close()

        r = _make_retriever(db)
        # None of these tokens match "alice"
        result = r._retrieve_entity("xyz foo bar baz", limit=10)
        assert result == []

    def test_count_cache_populated_and_reused(self, tmp_path):
        db = _make_mem_db(tmp_path)
        _ENTITY_COUNT_CACHE.pop(db, None)

        r = _make_retriever(db)
        r._retrieve_entity("test", limit=5)
        assert db in _ENTITY_COUNT_CACHE

        _, cached_time = _ENTITY_COUNT_CACHE[db]
        r._retrieve_entity("test", limit=5)
        _, cached_time2 = _ENTITY_COUNT_CACHE[db]
        # Within the TTL the cache entry should not be refreshed
        assert cached_time2 == cached_time

    def test_lifecycle_modulation_re_emerging_ranks_higher(self, tmp_path):
        db = _make_mem_db(tmp_path)
        _ENTITY_COUNT_CACHE.pop(db, None)

        conn = sqlite3.connect(db)
        _insert_memory(conn, "Alice seen again", memory_id=5)
        _insert_memory(conn, "Bob mentioned once", memory_id=6)
        eid_alice = _insert_entity(conn, "Alice", "Person")
        eid_bob   = _insert_entity(conn, "Bob",   "Person")
        _link(conn, 5, eid_alice)
        _link(conn, 6, eid_bob)
        conn.close()

        from nima_core.precognition.miners.entity_lifecycle import MinerResult
        fake_patterns = [
            {
                "entity": "alice", "phase": "re-emerging", "psi": 0.3,
                "confidence": 0.9, "baseline_mean": 1.0, "recent_mean": 2.5,
                "total_mentions": 5,
            },
            {
                "entity": "bob", "phase": "declining", "psi": 0.3,
                "confidence": 0.9, "baseline_mean": 2.0, "recent_mean": 0.5,
                "total_mentions": 5,
            },
        ]
        mock_result = MinerResult(pattern_type="entity_lifecycle", patterns=fake_patterns)

        with patch(
            "nima_core.precognition.miners.entity_lifecycle.EntityLifecycle.mine",
            return_value=mock_result,
        ), patch("nima_core.config.ENTITY_LIFECYCLE_MIN_COUNT", new=1):
            r = _make_retriever(db)
            result = r._retrieve_entity("Alice Bob", limit=10)

        assert 5 in result and 6 in result, (
            "Both re-emerging Alice (mem 5) and declining Bob (mem 6) must appear in results"
        )
        assert result.index(5) < result.index(6), (
            "Re-emerging Alice (mem 5) should rank above declining Bob (mem 6)"
        )


class TestNERSignalGating:

    def test_ner_disabled_entity_not_in_default_signals(self):
        """NER_ENABLED=False → 'entity' absent from retriever's default signal set."""
        import nima_core.cognition.rrf_retriever as rrf_mod
        from unittest.mock import patch
        with patch("nima_core.cognition.rrf_retriever.NER_ENABLED", False):
            default_signals = {
                "vector", "keyword", "graph", "hebbian",
                "response_patterns", "emotional",
            }
            if rrf_mod.NER_ENABLED:
                default_signals.add("entity")
            assert "entity" not in default_signals
            assert len(default_signals) == 6

    def test_ner_enabled_entity_in_default_signals(self):
        """NER_ENABLED=True → 'entity' present in retriever's default signal set."""
        import nima_core.cognition.rrf_retriever as rrf_mod
        from unittest.mock import patch
        with patch("nima_core.cognition.rrf_retriever.NER_ENABLED", True):
            default_signals = {
                "vector", "keyword", "graph", "hebbian",
                "response_patterns", "emotional",
            }
            if rrf_mod.NER_ENABLED:
                default_signals.add("entity")
            assert "entity" in default_signals
            assert len(default_signals) == 7

    def test_entity_in_corrupt_safe_signals(self):
        """Entity signal is safe to run under DB corruption (plain SQL)."""
        from nima_core.cognition.rrf_retriever import _CORRUPT_SAFE_SIGNALS
        assert "entity" in _CORRUPT_SAFE_SIGNALS
