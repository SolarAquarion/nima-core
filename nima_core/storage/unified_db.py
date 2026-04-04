"""Unified SQLite database for NIMA 2.0 — single file, all extensions."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

import logging
import sqlite3 as _stdlib_sqlite3

logger = logging.getLogger(__name__)

try:
    import sqlean
    import sqlean.extensions as _sqlean_ext

    _HAS_SQLEAN = True
except ImportError:
    sqlean = None  # type: ignore[assignment]
    _sqlean_ext = None  # type: ignore[assignment]
    _HAS_SQLEAN = False

try:
    import sqlite_vec

    _HAS_SQLITE_VEC = True
except ImportError:
    sqlite_vec = None  # type: ignore[assignment]
    _HAS_SQLITE_VEC = False

from nima_core.config import NIMA_HOME as _CFG_NIMA_HOME, NIMA_DB_PATH as _CFG_DB_PATH

_log = logging.getLogger(__name__)

_NIMA_HOME = _CFG_NIMA_HOME
_DB_PATH = _CFG_DB_PATH
_ALLOWED_TABLES = frozenset(
    {
        "memory_nodes",
        "memory_edges",
        "memory_turns",
        "memory_fts",
        "bayes_scores",
        "hebbian_edges",
        "embedding_cache",
        "nima_dream_runs",
        "nima_insights",
        "nima_patterns",
        "nima_suppressed_memories",
        "nima_pruner_runs",
        "nima_lucid_moments",
        "profiles",
        "tool_call_memories",
        "memories_vec",
        "dream_vectors",
        "somni_consolidation_runs",
        "dream_memories",
    }
)


def _validate_table_name(table: str) -> str:
    """Validate that *table* is in the ``_ALLOWED_TABLES`` whitelist.

    Call this before any code path that accepts an externally-supplied table
    name to prevent SQL injection.  Currently all schema operations in this
    module use hard-coded table names, but this helper is retained for callers
    (e.g. dynamic query builders) that may accept user/plugin-supplied names.
    """
    if table not in _ALLOWED_TABLES:
        raise ValueError(f"Disallowed table name: {table}")
    return table


def _db_path() -> Path:
    return _DB_PATH


def get_unified_conn(db_path: str | Path | None = None) -> Any:
    """Return a database connection with NIMA extensions loaded when available.

    Falls back to stdlib ``sqlite3`` when *sqlean* is not installed and skips
    vector-table loading when *sqlite_vec* is absent.
    """
    path = Path(db_path) if db_path else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    if _HAS_SQLEAN:
        _sqlean_ext.enable_all()
        connect = getattr(sqlean, "connect")
        conn = connect(str(path))
    else:
        _log.warning(
            "sqlean not available — falling back to stdlib sqlite3 "
            "(FTS tokenizers and other extensions will be limited)"
        )
        conn = _stdlib_sqlite3.connect(str(path))

    if _HAS_SQLITE_VEC:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
    else:
        _log.warning(
            "sqlite_vec not available — vector similarity search disabled"
        )

    _create_schema(conn)
    return conn


def _create_schema(conn: Any) -> None:
    """Create all tables if they don't exist."""
    conn.execute("PRAGMA foreign_keys = ON")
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
            created_at INTEGER,  -- Unix epoch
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
            created_at INTEGER  -- Unix epoch
        );

        -- Turn-level conversation structure
        CREATE TABLE IF NOT EXISTS memory_turns (
            id INTEGER PRIMARY KEY,
            turn_id TEXT UNIQUE,
            input_node_id INTEGER REFERENCES memory_nodes(id) ON DELETE SET NULL,
            contemplation_node_id INTEGER REFERENCES memory_nodes(id) ON DELETE SET NULL,
            output_node_id INTEGER REFERENCES memory_nodes(id) ON DELETE SET NULL,
            timestamp INTEGER,
            affect_json TEXT,
            created_at INTEGER  -- Unix epoch
        );

        -- Full-text search index
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            text, who, layer,
            content=memory_nodes,
            content_rowid=id,
            tokenize='unicode61'
        );

        -- FTS5 sync triggers for memory_nodes (external content table)
        CREATE TRIGGER IF NOT EXISTS memory_fts_ai AFTER INSERT ON memory_nodes BEGIN
            INSERT INTO memory_fts(rowid, text, who, layer) VALUES (new.id, new.text, new.who, new.layer);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_fts_au AFTER UPDATE ON memory_nodes BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, text, who, layer) VALUES ('delete', old.id, old.text, old.who, old.layer);
            INSERT INTO memory_fts(rowid, text, who, layer) VALUES (new.id, new.text, new.who, new.layer);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_fts_ad AFTER DELETE ON memory_nodes BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, text, who, layer) VALUES ('delete', old.id, old.text, old.who, old.layer);
        END;

        -- Bayesian confidence scores
        CREATE TABLE IF NOT EXISTS bayes_scores (
            node_id INTEGER PRIMARY KEY REFERENCES memory_nodes(id),
            prior REAL DEFAULT 0.5,
            likelihood REAL DEFAULT 1.0,
            posterior REAL DEFAULT 0.5,
            updated_at INTEGER  -- Unix epoch
        );

        -- Hebbian edge weights (matches hebbian_updater.py canonical schema)
        CREATE TABLE IF NOT EXISTS hebbian_edges (
            node_a         INTEGER NOT NULL,
            node_b         INTEGER NOT NULL,
            weight         REAL    NOT NULL DEFAULT 0.0,
            co_activations INTEGER NOT NULL DEFAULT 0,
            last_updated   TEXT,
            PRIMARY KEY (node_a, node_b)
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
            started_at INTEGER,  -- Unix epoch
            ended_at INTEGER,    -- Unix epoch
            hours REAL,
            memories_processed INTEGER,
            patterns_found INTEGER,
            insights_generated INTEGER,
            top_domains TEXT,
            dominant_emotion TEXT,
            narrative TEXT,
            bot_name TEXT,
            created_at INTEGER   -- Unix epoch
        );

        -- Insights from dream analysis
        CREATE TABLE IF NOT EXISTS nima_insights (
            id TEXT PRIMARY KEY,
            type TEXT,
            content TEXT,
            confidence REAL,
            sources TEXT,
            domains TEXT,
            timestamp INTEGER,   -- Unix epoch
            importance REAL,
            bot_name TEXT,
            validated INTEGER DEFAULT 0,
            created_at INTEGER,  -- Unix epoch
            dream_run_id INTEGER REFERENCES nima_dream_runs(id) ON DELETE SET NULL
        );

        -- Patterns from dream analysis
        CREATE TABLE IF NOT EXISTS nima_patterns (
            id TEXT PRIMARY KEY,
            name TEXT,
            description TEXT,
            occurrences INTEGER DEFAULT 1,
            domains TEXT,
            examples TEXT,
            first_seen INTEGER,  -- Unix epoch
            last_seen INTEGER,   -- Unix epoch
            strength REAL DEFAULT 1.0,
            bot_name TEXT,
            created_at INTEGER,  -- Unix epoch
            dream_run_id INTEGER REFERENCES nima_dream_runs(id) ON DELETE SET NULL,
            source_insight_id TEXT REFERENCES nima_insights(id) ON DELETE SET NULL
        );

        -- Memory suppression / distillation
        CREATE TABLE IF NOT EXISTS nima_suppressed_memories (
            memory_id TEXT PRIMARY KEY,
            suppressed_at INTEGER,  -- Unix epoch
            reason TEXT,
            distillate TEXT,
            expires INTEGER          -- Unix epoch
        );

        -- Pruner run tracking
        CREATE TABLE IF NOT EXISTS nima_pruner_runs (
            id INTEGER PRIMARY KEY,
            timestamp INTEGER,  -- Unix epoch
            suppressed INTEGER,
            distilled INTEGER,
            total_registry_size INTEGER,
            bot_name TEXT
        );

        -- Lucid moment surfacing
        CREATE TABLE IF NOT EXISTS nima_lucid_moments (
            id INTEGER PRIMARY KEY,
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            surfaced_at INTEGER,  -- Unix epoch
            bot_name TEXT
        );

        -- User profiles
        CREATE TABLE IF NOT EXISTS profiles (
            id INTEGER PRIMARY KEY,
            user_id TEXT UNIQUE,
            data_json TEXT,
            created_at INTEGER,  -- Unix epoch
            updated_at INTEGER   -- Unix epoch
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
            created_at INTEGER  -- Unix epoch
        );

        -- Dream VSA vectors (AC-12)
        CREATE TABLE IF NOT EXISTS dream_vectors (
            session_id TEXT PRIMARY KEY,
            vector BLOB NOT NULL,
            created_at INTEGER NOT NULL
        );

        -- SOMNI consolidation run tracking
        CREATE TABLE IF NOT EXISTS somni_consolidation_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            phase TEXT NOT NULL,
            started_at INTEGER NOT NULL,
            ended_at INTEGER,
            memories_scored INTEGER DEFAULT 0,
            memories_selected INTEGER DEFAULT 0,
            memories_reactivated INTEGER DEFAULT 0,
            memories_integrated INTEGER DEFAULT 0,
            memories_stabilized INTEGER DEFAULT 0,
            uncertainty_threshold REAL,
            dream_memories_generated INTEGER DEFAULT 0,
            hebbian_edges_strengthened INTEGER DEFAULT 0,
            bot_name TEXT
        );

        -- Dream-generated memories
        CREATE TABLE IF NOT EXISTS dream_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_cluster TEXT NOT NULL,
            text TEXT NOT NULL,
            embedding BLOB,
            uncertainty REAL DEFAULT 0.3,
            layer TEXT DEFAULT 'dream',
            created_at INTEGER NOT NULL,
            consolidation_session TEXT,
            strength REAL DEFAULT 0.6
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
    # memory_id corresponds to memory_nodes(id), enforced by application
    if _HAS_SQLITE_VEC:
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec
            USING vec0(memory_id INTEGER PRIMARY KEY, embedding float[768])
        """)
    conn.commit()


def insert_memory_vec(conn: Any, memory_id: int, embedding_blob: bytes) -> None:
    """Insert or update the vector index entry for a memory node.

    Called at store time so that every memory with an embedding gets a
    corresponding row in the ``memories_vec`` virtual table.  Silently
    no-ops when *sqlite_vec* is not installed.
    """
    if not _HAS_SQLITE_VEC:
        return
    conn.execute(
        "INSERT OR REPLACE INTO memories_vec (memory_id, embedding) VALUES (?, ?)",
        (memory_id, embedding_blob),
    )


def query_dream_vectors(
    conn: Any,
    query_vec: list[float],
    top_k: int = 5,
) -> list[dict]:
    """Find dream sessions most similar to *query_vec* via cosine similarity (AC-12).

    Returns a list of ``{"session_id": str, "similarity": float, "created_at": int}``
    ordered by descending similarity.
    """
    rows = conn.execute(
        "SELECT session_id, vector, created_at FROM dream_vectors ORDER BY created_at DESC LIMIT 100"
    ).fetchall()
    if not rows:
        return []

    scored: list[tuple[float, str, int]] = []
    q_dot = sum(x * x for x in query_vec) ** 0.5
    if q_dot == 0:
        return []

    for session_id, blob, created_at in rows:
        n = len(blob) // 4
        vec = list(struct.unpack(f"{n}f", blob))
        if len(vec) != len(query_vec):
            logger.debug(
                "Skipping dream vector %s: dimension mismatch (%d vs %d)",
                session_id, len(vec), len(query_vec),
            )
            continue
        dot = sum(a * b for a, b in zip(query_vec, vec))
        norm_v = sum(x * x for x in vec) ** 0.5
        sim = dot / (q_dot * norm_v) if norm_v > 0 else 0.0
        scored.append((sim, session_id, created_at))

    scored.sort(key=lambda t: -t[0])
    return [
        {"session_id": sid, "similarity": round(sim, 4), "created_at": ts}
        for sim, sid, ts in scored[:top_k]
    ]


def unified_retrieve(
    conn: Any,
    query_text: str,
    query_vec: list[float] | None,
    limit: int = 7,
) -> list[dict]:
    """Reciprocal Rank Fusion retrieval: vector + FTS combined."""
    if query_vec is not None and _HAS_SQLITE_VEC:
        vec_bytes = struct.pack(f"{len(query_vec)}f", *query_vec)
        vec_rows = conn.execute(
            """
            SELECT memory_id, distance
            FROM memories_vec
            WHERE embedding MATCH ?
            ORDER BY distance
            LIMIT ?
            """,
            (vec_bytes, limit * 3),
        ).fetchall()
        vec_scores = {row[0]: row[1] for row in vec_rows}
    else:
        vec_scores = {}

    if query_text:
        fts_rows = conn.execute(
            """
            SELECT rowid, rank FROM memory_fts
            WHERE memory_fts MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (query_text, limit * 3),
        ).fetchall()
        fts_scores = {row[0]: row[1] for row in fts_rows}
    else:
        fts_scores = {}

    # RRF fusion
    all_ids = set(vec_scores.keys()) | set(fts_scores.keys())
    if not all_ids:
        return []

    rrf_scores: dict[int, float] = {}
    vec_ranked = sorted(vec_scores.items(), key=lambda x: x[1])
    fts_ranked = sorted(fts_scores.items(), key=lambda x: x[1], reverse=True)
    for rank, (mid, _) in enumerate(vec_ranked):
        rrf_scores[mid] = rrf_scores.get(mid, 0) + 1.0 / (60 + rank + 1)
    for rank, (mid, _) in enumerate(fts_ranked):
        rrf_scores[mid] = rrf_scores.get(mid, 0) + 1.0 / (60 + rank + 1)

    top_ids = sorted(rrf_scores, key=rrf_scores.get, reverse=True)[:limit]  # type: ignore[arg-type]

    if not top_ids:
        return []

    # Validate all IDs are integers before using in the parameterized IN clause.
    # Values come from database rowid results (always int), but we enforce this
    # explicitly to prevent any future code path from passing untrusted data.
    int_ids = [int(mid) for mid in top_ids]
    placeholders = ",".join("?" * len(int_ids))
    rows = conn.execute(
        f"SELECT id, text, who, layer, fe_score FROM memory_nodes WHERE id IN ({placeholders})",  # noqa: S608
        int_ids,
    ).fetchall()

    return [
        {
            "id": r[0],
            "text": r[1],
            "who": r[2],
            "layer": r[3],
            "fe_score": r[4],
            "rrf_score": rrf_scores.get(r[0], 0),
        }
        for r in rows
    ]
