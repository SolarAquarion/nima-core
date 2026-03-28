"""Unified SQLite database for NIMA 2.0 — single file, all extensions."""
from __future__ import annotations

import os
from pathlib import Path

import sqlite_vec
import sqlean
import sqlean.extensions as _sqlean_ext

_NIMA_HOME = Path(os.environ.get("NIMA_HOME", Path.home() / ".nima"))
_DB_PATH = _NIMA_HOME / "memory" / "nima.db"


def _db_path() -> Path:
    return Path(os.environ.get("NIMA_DB_PATH", str(_DB_PATH)))


def get_unified_conn(db_path: str | Path | None = None) -> sqlean.Connection:
    """Return a sqlean connection with all NIMA extensions loaded."""
    path = Path(db_path) if db_path else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _sqlean_ext.enable_all()
    conn = sqlean.connect(str(path))
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    _create_schema(conn)
    return conn


def _create_schema(conn: sqlean.Connection) -> None:
    """Create all tables if they don't exist."""
    conn.executescript("""
        -- Core memory nodes
        CREATE TABLE IF NOT EXISTS memory_nodes (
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
            created_at TEXT,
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
            bayes_confidence REAL DEFAULT 0.5
        );

        -- Semantic edges between memories
        CREATE TABLE IF NOT EXISTS memory_edges (
            id INTEGER PRIMARY KEY,
            source_id INTEGER REFERENCES memory_nodes(id),
            target_id INTEGER REFERENCES memory_nodes(id),
            relation TEXT,
            weight REAL DEFAULT 1.0,
            created_at TEXT
        );

        -- Turn-level conversation structure
        CREATE TABLE IF NOT EXISTS memory_turns (
            id INTEGER PRIMARY KEY,
            turn_id TEXT UNIQUE,
            input_node_id INTEGER,
            contemplation_node_id INTEGER,
            output_node_id INTEGER,
            timestamp INTEGER,
            affect_json TEXT,
            created_at TEXT
        );

        -- Full-text search index
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            text, summary, who, layer,
            content=memory_nodes, content_rowid=id
        );

        -- Bayesian confidence scores
        CREATE TABLE IF NOT EXISTS bayes_scores (
            node_id INTEGER PRIMARY KEY REFERENCES memory_nodes(id),
            prior REAL DEFAULT 0.5,
            likelihood REAL DEFAULT 1.0,
            posterior REAL DEFAULT 0.5,
            updated_at TEXT
        );

        -- Hebbian edge weights
        CREATE TABLE IF NOT EXISTS hebbian_edges (
            id INTEGER PRIMARY KEY,
            source_id INTEGER,
            target_id INTEGER,
            weight REAL DEFAULT 1.0,
            co_occurrences INTEGER DEFAULT 1,
            last_updated TEXT
        );

        -- Embedding cache
        CREATE TABLE IF NOT EXISTS embedding_cache (
            text_hash TEXT PRIMARY KEY,
            embedding BLOB NOT NULL,
            text_preview TEXT,
            created_at INTEGER NOT NULL,
            last_accessed INTEGER NOT NULL,
            hit_count INTEGER DEFAULT 0
        );

        -- Dream run metadata
        CREATE TABLE IF NOT EXISTS nima_dream_runs (
            id INTEGER PRIMARY KEY,
            session_id TEXT,
            started_at TEXT,
            ended_at TEXT,
            hours REAL,
            memories_processed INTEGER,
            patterns_found INTEGER,
            insights_generated INTEGER,
            top_domains TEXT,
            dominant_emotion TEXT,
            narrative TEXT,
            bot_name TEXT,
            created_at TEXT
        );

        -- Insights from dream analysis
        CREATE TABLE IF NOT EXISTS nima_insights (
            id TEXT PRIMARY KEY,
            type TEXT,
            content TEXT,
            confidence REAL,
            sources TEXT,
            domains TEXT,
            timestamp TEXT,
            importance REAL,
            bot_name TEXT,
            validated INTEGER DEFAULT 0,
            created_at TEXT
        );

        -- Patterns from dream analysis
        CREATE TABLE IF NOT EXISTS nima_patterns (
            id TEXT PRIMARY KEY,
            name TEXT,
            description TEXT,
            occurrences INTEGER DEFAULT 1,
            domains TEXT,
            examples TEXT,
            first_seen TEXT,
            last_seen TEXT,
            strength REAL DEFAULT 1.0,
            bot_name TEXT,
            created_at TEXT
        );

        -- Memory suppression / distillation
        CREATE TABLE IF NOT EXISTS nima_suppressed_memories (
            memory_id TEXT PRIMARY KEY,
            suppressed_at TEXT,
            reason TEXT,
            distillate TEXT,
            expires TEXT
        );

        -- Pruner run tracking
        CREATE TABLE IF NOT EXISTS nima_pruner_runs (
            id INTEGER PRIMARY KEY,
            timestamp TEXT,
            suppressed INTEGER,
            distilled INTEGER,
            total_registry_size INTEGER,
            bot_name TEXT
        );

        -- Lucid moment surfacing
        CREATE TABLE IF NOT EXISTS nima_lucid_moments (
            id INTEGER PRIMARY KEY,
            memory_id INTEGER,
            surfaced_at TEXT,
            bot_name TEXT
        );

        -- User profiles
        CREATE TABLE IF NOT EXISTS profiles (
            id INTEGER PRIMARY KEY,
            user_id TEXT UNIQUE,
            data_json TEXT,
            created_at TEXT,
            updated_at TEXT
        );

        -- Tool call memories (Phase 3)
        CREATE TABLE IF NOT EXISTS tool_call_memories (
            id INTEGER PRIMARY KEY,
            turn_id TEXT,
            tool_name TEXT,
            input_json TEXT,
            output_json TEXT,
            timestamp INTEGER,
            session_key TEXT,
            created_at TEXT
        );

        -- Indexes
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_layer ON memory_nodes(layer);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_timestamp ON memory_nodes(timestamp);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_who ON memory_nodes(who);
        CREATE INDEX IF NOT EXISTS idx_memory_edges_source ON memory_edges(source_id);
        CREATE INDEX IF NOT EXISTS idx_memory_edges_target ON memory_edges(target_id);
        CREATE INDEX IF NOT EXISTS idx_tool_call_memories_turn ON tool_call_memories(turn_id);
        CREATE INDEX IF NOT EXISTS idx_tool_call_memories_tool ON tool_call_memories(tool_name);
        CREATE INDEX IF NOT EXISTS idx_embedding_cache_last_accessed ON embedding_cache(last_accessed);
    """)

    # Vector table — created separately (sqlite-vec syntax)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec
        USING vec0(memory_id INTEGER PRIMARY KEY, embedding float[1024])
    """)
    conn.commit()


def unified_retrieve(
    conn: sqlean.Connection,
    query_text: str,
    query_vec: list[float] | None,
    limit: int = 7,
) -> list[dict]:
    """Reciprocal Rank Fusion retrieval: vector + FTS combined."""
    if query_vec is not None:
        rows = conn.execute(
            """
            SELECT m.id, m.text, m.who, m.layer, m.fe_score,
                   v.distance AS vec_distance,
                   NULL AS text_rank
            FROM memory_nodes m
            LEFT JOIN memories_vec v ON m.id = v.memory_id
            WHERE v.distance IS NOT NULL
            ORDER BY (COALESCE(1.0/(60+v.distance), 0)) DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT m.id, m.text, m.who, m.layer, m.fe_score,
                   NULL AS vec_distance,
                   fts.rank AS text_rank
            FROM memory_nodes m
            LEFT JOIN memory_fts fts ON fts.rowid = m.id
                AND memory_fts MATCH ?
            WHERE fts.rank IS NOT NULL
            ORDER BY (-fts.rank/1000.0) DESC
            LIMIT ?
            """,
            (query_text, limit),
        ).fetchall()

    return [
        {
            "id": r[0],
            "text": r[1],
            "who": r[2],
            "layer": r[3],
            "fe_score": r[4],
            "vec_distance": r[5],
            "text_rank": r[6],
        }
        for r in rows
    ]
