"""Unified SQLite database for NIMA 2.0+ — CANONICAL SCHEMA.

This module creates and manages the canonical NIMA 3.2.0 database schema in nima.db.
Unlike the legacy migration system (nima_core/storage/migrations/), which managed
graph.sqlite with tables like 'entities' and 'edges', this module creates the
unified schema with tables like 'memory_nodes', 'memory_edges', 'knowledge_relations'.

CANONICAL TABLES (NIMA 3.2.0+):
    - memory_nodes: Core memory storage
    - memory_edges: Relationships between memories
    - memory_turns: Conversation turn structure
    - memory_fts: Full-text search (FTS5)
    - memories_vec: Vector embeddings (sqlite-vec)
    - entities: Extracted entities from memories
    - knowledge_relations: Entity-entity relationships
    - memory_kernels: Structured memory metadata
    - hebbian_edges: Co-activation patterns
    - bayes_scores: Confidence tracking
    - ...and more

LEGACY NOTE:
    The old migration system (migration_manager.py) managed graph.sqlite with tables
    like 'entities', 'edges', 'relationships'. That schema is DEPRECATED. New code
    should use this unified_db module exclusively.

    The _ALLOWED_TABLES set below includes both legacy and canonical tables for
    backwards compatibility during migration, but new development should only
    use canonical tables.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import struct
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import sqlite_vec
import sqlean
import sqlean.extensions as _sqlean_ext

# NIMA 2.0: GraphQLite for native graph queries (optional, graceful fallback)
try:
    from graphqlite import Graph  # type: ignore[import-not-found]

    HAS_GRAPHQLITE = True
except ImportError:
    HAS_GRAPHQLITE = False
    Graph = None

_NIMA_HOME = Path(os.environ.get("NIMA_HOME", Path.home() / ".nima"))
_DB_PATH = _NIMA_HOME / "memory" / "nima.db"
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
        "entities",
        "edges",
        "entity_versions",
        "memory_entities",
        "knowledge_relations",
        "memory_kernels",
        "ner_extraction_log",
        "entity_processing_log",
        # Affective Core tables
        "memory_affective_tags",
        "entity_affective_profiles",
        "response_patterns",
    }
)

# GraphQLite graph labels for NIMA memory entities
_GRAPH_LABELS = frozenset({"Memory", "Entity", "Topic", "Turn"})

_MEMORY_NODE_COLUMN_MIGRATIONS = (
    ("workspace_path", "TEXT"),
    ("core_fact", "TEXT"),
    ("extraction_status", "TEXT DEFAULT 'pending'"),
    ("topic", "TEXT"),
    ("affect_signal", "TEXT"),
    ("importance_hint", "REAL"),
    ("memory_type", "TEXT"),
    ("relationships", "TEXT"),
    ("entities", "TEXT"),
)

_ENTITY_COLUMN_MIGRATIONS = (
    ("attributes", "TEXT"),
    ("occurrence_count", "INTEGER DEFAULT 1"),
    ("workspace_path", "TEXT"),
    ("mention_count", "INTEGER DEFAULT 1"),
    ("extraction_method", "TEXT DEFAULT 'keyword'"),
    ("attributes_json", "TEXT"),
)

_EDGE_COLUMN_MIGRATIONS = (
    ("fact", "TEXT"),
    ("directed", "INTEGER DEFAULT 0"),
    ("ner_source", "INTEGER DEFAULT 0"),
    ("timestamp", "TEXT"),
)

_MEMORY_ENTITY_COLUMN_MIGRATIONS = (
    ("extraction_confidence", "REAL DEFAULT 1.0"),
    ("role", "TEXT"),
    ("extracted_at", "INTEGER"),
    ("enriched_at", "TEXT DEFAULT NULL"),
)

_NER_EXTRACTION_LOG_MIGRATIONS = (
    ("confidence_avg", "REAL DEFAULT 1.0"),
    ("person_count", "INTEGER DEFAULT 0"),
    ("org_count", "INTEGER DEFAULT 0"),
    ("location_count", "INTEGER DEFAULT 0"),
    ("source_type", "TEXT DEFAULT 'episodic'"),
)

_ENTITY_VERSIONING_DISABLED_VALUES = frozenset({"0", "false", "no", "off"})
_SQLITE_NOW_MS_EXPR = "CAST(strftime('%s', 'now') AS INTEGER) * 1000"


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
    return Path(os.environ.get("NIMA_DB_PATH", str(_DB_PATH)))


def _migrate_memory_node_columns(conn: Any) -> None:
    if not _table_exists(conn, "memory_nodes"):
        return

    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(memory_nodes)")}

    for col_name, column_sql in _MEMORY_NODE_COLUMN_MIGRATIONS:
        if col_name in existing_cols:
            continue
        conn.execute(f"ALTER TABLE memory_nodes ADD COLUMN {col_name} {column_sql}")


def _migrate_table_columns(
    conn: Any, table_name: str, column_migrations: Tuple[Tuple[str, str], ...]
) -> None:
    if not _table_exists(conn, table_name):
        return

    existing_cols = {  # noqa: S608
        row[1] for row in conn.execute(f"PRAGMA table_info({table_name})")
    }

    for column_name, definition in column_migrations:
        if column_name in existing_cols:
            continue
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")  # noqa: S608


def _ensure_column(
    conn: Any, table_name: str, column_name: str, definition: str
) -> None:
    existing_cols = {  # noqa: S608
        row[1] for row in conn.execute(f"PRAGMA table_info({table_name})")
    }
    if column_name not in existing_cols:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")  # noqa: S608


def _now_ms() -> int:
    return int(datetime.now().timestamp() * 1000)


def _entity_versioning_enabled() -> bool:
    value = os.environ.get("NIMA_ENTITY_VERSIONING_ENABLED", "1")
    return value.strip().lower() not in _ENTITY_VERSIONING_DISABLED_VALUES


def _load_json_object(value: Optional[str]) -> Dict[str, Any]:
    if not value:
        return {}

    try:
        loaded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}

    if isinstance(loaded, dict):
        return loaded
    return {}


def _load_json_array(value: Optional[str]) -> List[Any]:
    if not value:
        return []

    try:
        loaded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return []

    if isinstance(loaded, list):
        return loaded
    return []


def _normalize_entity_attribute_map(attributes: Any) -> Dict[str, Any]:
    if isinstance(attributes, dict):
        return attributes
    return {}


def _json_changed_fields(
    old_attributes: Optional[str], new_attributes: Optional[str]
) -> str:
    old_data = _load_json_object(old_attributes)
    new_data = _load_json_object(new_attributes)

    changed_fields = sorted(
        key
        for key in set(old_data) | set(new_data)
        if old_data.get(key) != new_data.get(key)
    )
    return json.dumps(changed_fields)


def _merge_entity_attributes(
    existing_attributes: Optional[str], new_attributes: Optional[Dict[str, Any]]
) -> Optional[str]:
    normalized_attributes = _normalize_entity_attribute_map(new_attributes)
    if not normalized_attributes:
        return existing_attributes

    existing_data = _load_json_object(existing_attributes)
    merged_data = dict(existing_data)
    merged_data.update(normalized_attributes)

    if merged_data == existing_data:
        return existing_attributes
    return json.dumps(merged_data, sort_keys=True)


def _register_sqlite_functions(conn: Any) -> bool:
    try:
        conn.create_function("json_changed_fields", 2, _json_changed_fields)
    except (AttributeError, sqlite3.Error, TypeError):
        return False
    return True


def _table_exists(conn: Any, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _column_exists(conn: Any, table_name: str, column_name: str) -> bool:
    """Check if a column exists in the given table (defensive for older schemas)."""
    try:
        for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall():
            if row[1] == column_name:
                return True
    except Exception:
        pass
    return False


def _bootstrap_entity_versions(conn: Any) -> None:
    if not _table_exists(conn, "entity_versions"):
        return
    if not _table_exists(conn, "entities"):
        return

    # On older schemas the entities table may be missing first_seen/last_seen.
    # Ensure they exist before bootstrapping version history.
    needs_migration = False
    for col in ("first_seen", "last_seen"):
        if not _column_exists(conn, "entities", col):
            needs_migration = True
            break
    if needs_migration:
        _migrate_table_columns(conn, "entities", _ENTITY_COLUMN_MIGRATIONS)

    # Pick the correct time-source column based on the actual schema.
    if _column_exists(conn, "entities", "first_seen"):
        time_col = "e.first_seen"
    elif _column_exists(conn, "entities", "last_seen"):
        time_col = "e.last_seen"
    else:
        time_col = "NULL"

    rows = conn.execute(
        """SELECT e.id, COALESCE(e.attributes, e.attributes_json),
                  COALESCE({time_col}, e.last_seen, ?) AS valid_from
           FROM entities e
           WHERE NOT EXISTS (
               SELECT 1 FROM entity_versions ev WHERE ev.entity_id = e.id
           )""".format(time_col=time_col),
        (_now_ms(),),
    ).fetchall()

    for entity_id, attributes, valid_from in rows:
        conn.execute(
            """INSERT INTO entity_versions
               (entity_id, version_number, attributes, changed_fields, valid_from)
               VALUES (?,?,?,?,?)""",
            (
                entity_id,
                1,
                attributes,
                _json_changed_fields(None, attributes),
                valid_from,
            ),
        )


def _configure_entity_versioning(conn: Any, has_json_changed_fields: bool) -> None:
    conn.executescript(
        """
        DROP TRIGGER IF EXISTS trg_entity_version;
        DROP TRIGGER IF EXISTS trg_entity_version_insert;
        """
    )

    if not _entity_versioning_enabled():
        return

    insert_changed_fields_sql = "json_changed_fields(NULL, NEW.attributes)"
    changed_fields_sql = "json_changed_fields(OLD.attributes, NEW.attributes)"
    if not has_json_changed_fields:
        insert_changed_fields_sql = "'[]'"
        changed_fields_sql = "'[]'"

    conn.executescript(
        f"""
        CREATE TRIGGER IF NOT EXISTS trg_entity_version_insert
        AFTER INSERT ON entities
        BEGIN
            INSERT INTO entity_versions (
                entity_id, version_number, attributes, changed_fields, valid_from
            )
            VALUES (
                NEW.id,
                1,
                NEW.attributes,
                {insert_changed_fields_sql},
                COALESCE(NEW.first_seen, NEW.last_seen, {_SQLITE_NOW_MS_EXPR})
            );
        END;

        CREATE TRIGGER IF NOT EXISTS trg_entity_version
        AFTER UPDATE OF attributes ON entities
        WHEN COALESCE(OLD.attributes, '') <> COALESCE(NEW.attributes, '')
        BEGIN
            UPDATE entity_versions
            SET valid_to = {_SQLITE_NOW_MS_EXPR}
            WHERE entity_id = NEW.id AND valid_to IS NULL;

            INSERT INTO entity_versions (
                entity_id, version_number, attributes, changed_fields, valid_from
            )
            SELECT
                NEW.id,
                COALESCE((
                    SELECT MAX(version_number)
                    FROM entity_versions
                    WHERE entity_id = NEW.id
                ), 0) + 1,
                NEW.attributes,
                {changed_fields_sql},
                {_SQLITE_NOW_MS_EXPR};
        END;
        """
    )

    _bootstrap_entity_versions(conn)


def get_unified_conn(db_path: str | Path | None = None) -> Any:
    """Return a sqlean connection with all NIMA extensions loaded."""
    path = Path(db_path) if db_path else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _sqlean_ext.enable_all()
    connect = getattr(sqlean, "connect")
    conn = connect(str(path))
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    has_json_changed_fields = _register_sqlite_functions(conn)
    _create_schema(conn, has_json_changed_fields)
    return conn


def _create_schema(conn: Any, has_json_changed_fields: bool = True) -> None:
    """Create all tables if they don't exist."""
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    _migrate_memory_node_columns(conn)
    _migrate_table_columns(conn, "entities", _ENTITY_COLUMN_MIGRATIONS)
    _migrate_table_columns(conn, "edges", _EDGE_COLUMN_MIGRATIONS)
    _migrate_table_columns(conn, "memory_entities", _MEMORY_ENTITY_COLUMN_MIGRATIONS)
    _migrate_table_columns(conn, "ner_extraction_log", _NER_EXTRACTION_LOG_MIGRATIONS)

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
            bayes_confidence REAL DEFAULT 0.5,
            workspace_path TEXT,  -- NIMA 2.0: Project/workspace location for "where is it?" queries
            core_fact TEXT,       -- Distilled one-sentence fact
            extraction_status TEXT DEFAULT 'pending',
            topic TEXT,
            affect_signal TEXT,
            importance_hint REAL,
            memory_type TEXT,
            relationships TEXT,   -- JSON cache of extracted relationships
            entities TEXT         -- JSON cache of extracted entities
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

        -- Hebbian edge weights (node_a, node_b for hebbian_updater compatibility)
        CREATE TABLE IF NOT EXISTS hebbian_edges (
            node_a INTEGER NOT NULL,
            node_b INTEGER NOT NULL,
            weight REAL NOT NULL DEFAULT 0.0,
            co_activations INTEGER NOT NULL DEFAULT 0,
            last_updated INTEGER,  -- Unix epoch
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
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            tool_name TEXT,
            tool_params TEXT,
            tool_result TEXT,
            success INTEGER DEFAULT 1,
            timestamp INTEGER,
            session_key TEXT,
            turn_id TEXT,
            created_at INTEGER  -- Unix epoch
        );

        -- NIMA 2.0: Knowledge Graph Entities (from KnowledgeMiner)
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,              -- "David", "NIMA", "AtlasDB"
            type TEXT NOT NULL,              -- "Person", "Project", "Concept", "File"
            attributes TEXT,                 -- JSON: {"role": "developer", "status": "active"}
            first_seen INTEGER,              -- timestamp (Unix epoch ms)
            last_seen INTEGER,               -- timestamp (Unix epoch ms)
            occurrence_count INTEGER DEFAULT 1,
            workspace_path TEXT              -- "where is it?" context
        );

        CREATE TABLE IF NOT EXISTS edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            target_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            relationship TEXT NOT NULL,
            weight REAL DEFAULT 1.0,
            fact TEXT,
            directed INTEGER DEFAULT 0,
            ner_source INTEGER DEFAULT 0,
            timestamp TEXT,
            UNIQUE(source_id, target_id, relationship)
        );

        -- NIMA 2.0: Temporal attribute history for entities
        CREATE TABLE IF NOT EXISTS entity_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            version_number INTEGER NOT NULL,
            attributes TEXT,                 -- JSON snapshot of attributes at this version
            changed_fields TEXT,             -- JSON array of field names that changed
            changed_by TEXT,
            change_reason TEXT,
            valid_from INTEGER NOT NULL,     -- Unix epoch ms
            valid_to INTEGER,                -- NULL = current version
            UNIQUE(entity_id, version_number)
        );

        -- NIMA 2.0: Junction table for memory-entity relationships
        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            extraction_confidence REAL DEFAULT 1.0,
            role TEXT,
            extracted_at INTEGER,            -- timestamp
            enriched_at TEXT DEFAULT NULL,
            PRIMARY KEY (memory_id, entity_id)
        );

        -- NIMA 2.0: Knowledge Relations (from KnowledgeMiner relationships)
        CREATE TABLE IF NOT EXISTS knowledge_relations (
            id INTEGER PRIMARY KEY,
            source_entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            target_entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            relation TEXT NOT NULL,          -- "works_for", "created", "part_of", "located_in"
            confidence REAL DEFAULT 1.0,
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            first_seen INTEGER,              -- timestamp
            occurrence_count INTEGER DEFAULT 1
        );

        -- NIMA 2.0: MemoryKernel structured data
        CREATE TABLE IF NOT EXISTS memory_kernels (
            memory_id INTEGER PRIMARY KEY REFERENCES memory_nodes(id) ON DELETE CASCADE,
            core_fact TEXT,                  -- "David fixed AtlasDB crash"
            memory_type TEXT,                -- "case", "semantic", "episodic", "skill"
            topic TEXT,                      -- "software/bugfix", "database/maintenance"
            importance_hint REAL,            -- 0.0-1.0
            affect_signal TEXT,              -- "neutral", "positive", "negative"
            entities_json TEXT,              -- JSON cache of extracted entities
            relations_json TEXT,             -- JSON cache of extracted relations
            extracted_at INTEGER,            -- when KnowledgeMiner ran
            extraction_latency_ms INTEGER    -- performance tracking
        );

        -- NIMA 2.0: NER extraction audit log
        CREATE TABLE IF NOT EXISTS ner_extraction_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id INTEGER,
            text_hash TEXT,
            entities_found INTEGER DEFAULT 0,
            relations_found INTEGER DEFAULT 0,
            model_used TEXT,
            latency_ms INTEGER,
            timestamp INTEGER,
            attempted_at INTEGER,
            status TEXT,
            error TEXT,
            entities_added INTEGER,
            relations_added INTEGER,
            confidence_avg REAL DEFAULT 1.0,
            person_count INTEGER DEFAULT 0,
            org_count INTEGER DEFAULT 0,
            location_count INTEGER DEFAULT 0,
            source_type TEXT DEFAULT 'episodic'
        );

        CREATE TABLE IF NOT EXISTS entity_processing_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            idempotent_key TEXT UNIQUE NOT NULL,
            entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            processed_at TEXT NOT NULL
        );

        -- Indexes
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_layer ON memory_nodes(layer);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_timestamp ON memory_nodes(timestamp);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_who ON memory_nodes(who);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_workspace ON memory_nodes(workspace_path);
        CREATE INDEX IF NOT EXISTS idx_memory_edges_source ON memory_edges(source_id);
        CREATE INDEX IF NOT EXISTS idx_memory_edges_target ON memory_edges(target_id);
        CREATE INDEX IF NOT EXISTS idx_tool_call_memories_turn ON tool_call_memories(turn_id);
        CREATE INDEX IF NOT EXISTS idx_tool_call_memories_tool ON tool_call_memories(tool_name);
        CREATE INDEX IF NOT EXISTS idx_embedding_cache_last_accessed ON embedding_cache(last_accessed);
        
        -- NIMA 2.0: Knowledge graph indexes
        CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);
        CREATE INDEX IF NOT EXISTS idx_entities_type ON entities(type);
        CREATE INDEX IF NOT EXISTS idx_entities_name_type ON entities(name, type);
        CREATE INDEX IF NOT EXISTS idx_entities_workspace ON entities(workspace_path);
        CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
        CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
        CREATE INDEX IF NOT EXISTS idx_edges_relationship ON edges(relationship);
        CREATE INDEX IF NOT EXISTS idx_edges_ner_source ON edges(ner_source);
        CREATE INDEX IF NOT EXISTS idx_edges_timestamp ON edges(timestamp);
        CREATE INDEX IF NOT EXISTS idx_entity_versions_entity ON entity_versions(entity_id);
        CREATE INDEX IF NOT EXISTS idx_entity_versions_valid ON entity_versions(valid_from, valid_to);
        CREATE INDEX IF NOT EXISTS idx_memory_entities_memory ON memory_entities(memory_id);
        CREATE INDEX IF NOT EXISTS idx_memory_entities_entity ON memory_entities(entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_source ON knowledge_relations(source_entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_target ON knowledge_relations(target_entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_relation ON knowledge_relations(relation);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_memory ON knowledge_relations(memory_id);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_type ON memory_kernels(memory_type);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_topic ON memory_kernels(topic);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_importance ON memory_kernels(importance_hint);
        CREATE INDEX IF NOT EXISTS idx_ner_log_timestamp ON ner_extraction_log(timestamp);
        CREATE INDEX IF NOT EXISTS idx_ner_log_memory_id ON ner_extraction_log(memory_id);
        CREATE INDEX IF NOT EXISTS idx_entity_processing_key ON entity_processing_log(idempotent_key);

        -- Affective Core: Memory affective tagging
        CREATE TABLE IF NOT EXISTS memory_affective_tags (
            memory_id INTEGER PRIMARY KEY REFERENCES memory_nodes(id) ON DELETE CASCADE,
            affect_vector TEXT NOT NULL,      -- JSON [7] floats (Panksepp 7 affects)
            dominant_affect TEXT,              -- "CARE", "RAGE", etc.
            intensity REAL,                   -- 0.0-1.0
            valence TEXT,                     -- "positive", "negative", "neutral"
            captured_at INTEGER               -- Unix timestamp
        );

        -- Affective Core: Entity affective profiles
        CREATE TABLE IF NOT EXISTS entity_affective_profiles (
            entity_id INTEGER PRIMARY KEY REFERENCES entities(id) ON DELETE CASCADE,
            affect_signature TEXT NOT NULL,    -- JSON [7] floats
            contextual_signatures TEXT,        -- JSON {"work": [7], "play": [7]}
            total_interactions INTEGER DEFAULT 0,
            positive_ratio REAL DEFAULT 0.5,
            last_interaction INTEGER,
            updated_at INTEGER
        );

        -- Affective Core: Hebbian response pattern learning
        CREATE TABLE IF NOT EXISTS response_patterns (
            id INTEGER PRIMARY KEY,
            pattern_key TEXT UNIQUE,           -- "SEEKING-0.8-to-CARE-0.6-bugs"
            user_affect_sig TEXT,              -- "SEEKING-0.8"
            response_affect_sig TEXT,        -- "CARE-0.6"
            context_topic TEXT,
            occurrence_count INTEGER DEFAULT 0,
            positive_count INTEGER DEFAULT 0,
            total_engagement REAL DEFAULT 0.0,
            first_seen INTEGER,
            last_seen INTEGER
        );

        -- Affective Core: Indexes
        CREATE INDEX IF NOT EXISTS idx_mem_affect_dominant ON memory_affective_tags(dominant_affect);
        CREATE INDEX IF NOT EXISTS idx_mem_affect_intensity ON memory_affective_tags(intensity);
        CREATE INDEX IF NOT EXISTS idx_mem_affect_valence ON memory_affective_tags(valence);
        CREATE INDEX IF NOT EXISTS idx_entity_affect_updated ON entity_affective_profiles(updated_at);
        CREATE INDEX IF NOT EXISTS idx_response_patterns_key ON response_patterns(pattern_key);
        CREATE INDEX IF NOT EXISTS idx_response_patterns_topic ON response_patterns(context_topic);

        -- Analytics views (SQLite does not support true materialized views)
        CREATE VIEW IF NOT EXISTS vw_top_entities AS
        SELECT
            e.id,
            e.name,
            e.type,
            COALESCE(e.occurrence_count, 0) AS occurrence_count,
            e.first_seen,
            e.last_seen
        FROM entities e
        ORDER BY COALESCE(e.occurrence_count, 0) DESC, COALESCE(e.last_seen, 0) DESC;

        CREATE VIEW IF NOT EXISTS vw_pattern_stats AS
        SELECT
            p.id,
            p.name,
            COALESCE(p.occurrences, 0) AS occurrence_count,
            COALESCE(p.strength, 0.0) AS strength,
            COALESCE(p.domains, '') AS domains,
            0.0 AS positive_ratio
        FROM nima_patterns p
        ORDER BY COALESCE(p.occurrences, 0) DESC, COALESCE(p.last_seen, 0) DESC;

        CREATE VIEW IF NOT EXISTS vw_entity_affect_summary AS
        SELECT
            e.name,
            e.type,
            COALESCE(eap.positive_ratio, 0.0) AS positive_ratio,
            COALESCE(eap.total_interactions, 0) AS total_interactions,
            eap.last_interaction
        FROM entities e
        LEFT JOIN entity_affective_profiles eap ON e.id = eap.entity_id
        ORDER BY COALESCE(eap.total_interactions, 0) DESC, COALESCE(eap.last_interaction, 0) DESC;

        CREATE VIEW IF NOT EXISTS vw_memory_extraction_summary AS
        SELECT
            mn.id,
            COALESCE(mn.text, '') AS text,
            mk.core_fact,
            mk.memory_type,
            mk.topic,
            mk.importance_hint,
            (
                SELECT COUNT(*)
                FROM memory_entities me
                WHERE me.memory_id = mn.id
            ) AS entity_count
        FROM memory_nodes mn
        LEFT JOIN memory_kernels mk ON mn.id = mk.memory_id
        ORDER BY
            CASE WHEN mk.importance_hint IS NULL THEN 1 ELSE 0 END,
            mk.importance_hint DESC,
            COALESCE(mn.timestamp, 0) DESC;
    """)

    _migrate_memory_node_columns(conn)
    _migrate_table_columns(conn, "entities", _ENTITY_COLUMN_MIGRATIONS)
    _migrate_table_columns(conn, "edges", _EDGE_COLUMN_MIGRATIONS)
    _migrate_table_columns(conn, "memory_entities", _MEMORY_ENTITY_COLUMN_MIGRATIONS)
    _migrate_table_columns(conn, "ner_extraction_log", _NER_EXTRACTION_LOG_MIGRATIONS)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_memory_entities_enriched ON memory_entities(enriched_at)"
    )

    # Vector table — created separately (sqlite-vec syntax)
    # memory_id corresponds to memory_nodes(id), enforced by application
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec
        USING vec0(memory_id INTEGER PRIMARY KEY, embedding float[768])
    """)
    _configure_entity_versioning(conn, has_json_changed_fields)
    conn.commit()


def unified_retrieve(
    conn: Any,
    query_text: str,
    query_vec: list[float] | None,
    limit: int = 7,
) -> list[dict]:
    """Reciprocal Rank Fusion retrieval: vector + FTS combined."""
    if query_vec is not None:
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
        # Escape FTS5 special characters (quotes, AND, OR, NOT)
        fts_query = query_text.replace("'", "''").replace('"', '""')
        try:
            fts_rows = conn.execute(
                """
                SELECT rowid, rank FROM memory_fts
                WHERE memory_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (fts_query, limit * 3),
            ).fetchall()
            fts_scores = {row[0]: row[1] for row in fts_rows}
        except Exception:
            # FTS5 error (e.g., syntax error) - fall back to empty
            fts_scores = {}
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

    top_ids = sorted(
        rrf_scores,
        key=lambda mid: rrf_scores.get(mid, 0.0) or 0.0,
        reverse=True,
    )[:limit]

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


def _normalize_graph_entity_type(entity_type: str) -> str:
    normalized = (entity_type or "").strip()
    type_map = {
        "person": "person",
        "Person": "person",
        "people": "person",
        "agent": "person",
        "Agent": "person",
        "topic": "topic",
        "Topic": "topic",
        "concept": "topic",
        "Concept": "topic",
        "project": "topic",
        "Project": "topic",
        "emotion": "emotion",
        "Emotion": "emotion",
        "feeling": "emotion",
        "event": "event",
        "Event": "event",
    }
    return type_map.get(normalized, normalized.lower())


def _now_iso() -> str:
    return datetime.now().isoformat()


def _get_graph_conn(
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> Tuple[Any, bool]:
    if conn is not None:
        return conn, False
    return get_unified_conn(db_path), True


def _begin_graph_transaction(conn: Any) -> bool:
    if getattr(conn, "in_transaction", False):
        return False
    conn.execute("BEGIN IMMEDIATE")
    return True


def _close_graph_conn(conn: Any, should_close: bool) -> None:
    if should_close:
        conn.close()


def upsert_entity(
    name: str,
    entity_type: str,
    extraction_method: str = "keyword",
    attributes: Optional[Dict[str, Any]] = None,
    idempotent_key: Optional[str] = None,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> Tuple[int, bool]:
    name_lower = name.lower().strip()
    normalized_type = _normalize_graph_entity_type(entity_type)
    if not name_lower:
        return -1, False

    db_conn, should_close = _get_graph_conn(conn, db_path)
    started_transaction = False
    attributes_json = json.dumps(attributes) if attributes else None

    try:
        started_transaction = _begin_graph_transaction(db_conn)

        if idempotent_key:
            existing = db_conn.execute(
                "SELECT entity_id FROM entity_processing_log WHERE idempotent_key = ?",
                (idempotent_key,),
            ).fetchone()
            if existing:
                if started_transaction:
                    db_conn.commit()
                return int(existing[0]), False

        existing = db_conn.execute(
            """
            SELECT id
            FROM entities
            WHERE LOWER(name) = ? AND LOWER(type) = ?
            ORDER BY id
            LIMIT 1
            """,
            (name_lower, normalized_type.lower()),
        ).fetchone()

        if existing:
            entity_id = int(existing[0])
            is_new = False
            db_conn.execute(
                """
                UPDATE entities
                SET name = ?,
                    type = ?,
                    last_seen = ?,
                    occurrence_count = COALESCE(occurrence_count, mention_count, 0) + 1,
                    mention_count = COALESCE(mention_count, occurrence_count, 0) + 1,
                    attributes = COALESCE(?, attributes),
                    attributes_json = COALESCE(?, attributes_json),
                    extraction_method = COALESCE(?, extraction_method)
                WHERE id = ?
                """,
                (
                    name_lower,
                    normalized_type,
                    _now_ms(),
                    attributes_json,
                    attributes_json,
                    extraction_method,
                    entity_id,
                ),
            )
        else:
            cursor = db_conn.execute(
                """
                INSERT INTO entities (
                    name,
                    type,
                    attributes,
                    attributes_json,
                    first_seen,
                    last_seen,
                    occurrence_count,
                    mention_count,
                    extraction_method
                )
                VALUES (?, ?, ?, ?, ?, ?, 1, 1, ?)
                """,
                (
                    name_lower,
                    normalized_type,
                    attributes_json,
                    attributes_json,
                    _now_ms(),
                    _now_ms(),
                    extraction_method,
                ),
            )
            entity_id = int(cursor.lastrowid)
            is_new = True

        if idempotent_key:
            db_conn.execute(
                """
                INSERT OR IGNORE INTO entity_processing_log (idempotent_key, entity_id, processed_at)
                VALUES (?, ?, ?)
                """,
                (idempotent_key, entity_id, _now_iso()),
            )

        if started_transaction:
            db_conn.commit()
        return entity_id, is_new
    except Exception:
        if started_transaction and getattr(db_conn, "in_transaction", False):
            db_conn.rollback()
        raise
    finally:
        _close_graph_conn(db_conn, should_close)


def upsert_edge(
    source_id: int,
    target_id: int,
    relationship: str,
    fact: Optional[str] = None,
    directed: bool = False,
    ner_source: Any = False,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> bool:
    if source_id <= 0 or target_id <= 0:
        return False

    relation = relationship.strip()
    if not relation:
        return False

    db_conn, should_close = _get_graph_conn(conn, db_path)
    started_transaction = False
    ner_source_value = (
        ner_source.strip() if isinstance(ner_source, str) else (1 if ner_source else 0)
    )

    try:
        started_transaction = _begin_graph_transaction(db_conn)
        existing = db_conn.execute(
            """
            SELECT id
            FROM edges
            WHERE source_id = ? AND target_id = ? AND relationship = ?
            ORDER BY id
            LIMIT 1
            """,
            (source_id, target_id, relation),
        ).fetchone()

        if existing:
            if isinstance(ner_source_value, str):
                db_conn.execute(
                    """
                    UPDATE edges
                    SET weight = COALESCE(weight, 0.0) + 1.0,
                        fact = COALESCE(?, fact),
                        directed = MAX(COALESCE(directed, 0), ?),
                        ner_source = ?,
                        timestamp = ?
                    WHERE id = ?
                    """,
                    (
                        fact or None,
                        1 if directed else 0,
                        ner_source_value,
                        _now_iso(),
                        int(existing[0]),
                    ),
                )
            else:
                db_conn.execute(
                    """
                    UPDATE edges
                    SET weight = COALESCE(weight, 0.0) + 1.0,
                        fact = COALESCE(?, fact),
                        directed = MAX(COALESCE(directed, 0), ?),
                        ner_source = MAX(COALESCE(ner_source, 0), ?),
                        timestamp = ?
                    WHERE id = ?
                    """,
                    (
                        fact or None,
                        1 if directed else 0,
                        ner_source_value,
                        _now_iso(),
                        int(existing[0]),
                    ),
                )
        else:
            db_conn.execute(
                """
                INSERT INTO edges (
                    source_id,
                    target_id,
                    relationship,
                    weight,
                    fact,
                    directed,
                    ner_source,
                    timestamp
                )
                VALUES (?, ?, ?, 1.0, ?, ?, ?, ?)
                """,
                (
                    source_id,
                    target_id,
                    relation,
                    fact or None,
                    1 if directed else 0,
                    ner_source_value,
                    _now_iso(),
                ),
            )

        if started_transaction:
            db_conn.commit()
        return True
    except Exception:
        if started_transaction and getattr(db_conn, "in_transaction", False):
            db_conn.rollback()
        raise
    finally:
        _close_graph_conn(db_conn, should_close)


def link_memory_to_entity(
    memory_id: int,
    entity_id: int,
    role: str,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> bool:
    if entity_id <= 0:
        return False

    db_conn, should_close = _get_graph_conn(conn, db_path)
    started_transaction = False

    try:
        started_transaction = _begin_graph_transaction(db_conn)
        db_conn.execute(
            """
            INSERT INTO memory_nodes (id, timestamp, layer, text, who, created_at)
            SELECT ?, ?, ?, ?, ?, ?
            WHERE NOT EXISTS (
                SELECT 1 FROM memory_nodes WHERE id = ?
            )
            """,
            (
                memory_id,
                _now_ms(),
                "graph",
                "",
                "graph_repository",
                _now_ms(),
                memory_id,
            ),
        )
        existing = db_conn.execute(
            """
            SELECT rowid, role, extracted_at
            FROM memory_entities
            WHERE memory_id = ? AND entity_id = ?
            ORDER BY rowid
            LIMIT 1
            """,
            (memory_id, entity_id),
        ).fetchone()

        if existing:
            db_conn.execute(
                """
                UPDATE memory_entities
                SET role = COALESCE(role, ?),
                    extracted_at = COALESCE(extracted_at, ?)
                WHERE rowid = ?
                """,
                (role.lower(), _now_ms(), int(existing[0])),
            )
        else:
            db_conn.execute(
                """
                INSERT INTO memory_entities (
                    memory_id,
                    entity_id,
                    role,
                    enriched_at,
                    extracted_at
                )
                VALUES (?, ?, ?, NULL, ?)
                """,
                (memory_id, entity_id, role.lower(), _now_ms()),
            )
        if started_transaction:
            db_conn.commit()
        return True
    except Exception:
        if started_transaction and getattr(db_conn, "in_transaction", False):
            db_conn.rollback()
        raise
    finally:
        _close_graph_conn(db_conn, should_close)


def mark_enriched(
    memory_id: int,
    entity_id: int,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> bool:
    db_conn, should_close = _get_graph_conn(conn, db_path)
    started_transaction = False

    try:
        started_transaction = _begin_graph_transaction(db_conn)
        cursor = db_conn.execute(
            """
            UPDATE memory_entities
            SET enriched_at = ?
            WHERE memory_id = ? AND entity_id = ? AND enriched_at IS NULL
            """,
            (_now_iso(), memory_id, entity_id),
        )
        if started_transaction:
            db_conn.commit()
        return cursor.rowcount > 0
    except Exception:
        if started_transaction and getattr(db_conn, "in_transaction", False):
            db_conn.rollback()
        raise
    finally:
        _close_graph_conn(db_conn, should_close)


def log_extraction(
    memory_id: int,
    text_hash: str,
    entities_found: int,
    relations_found: int,
    model_used: str,
    latency_ms: int,
    status: str = "success",
    error: Optional[str] = None,
    entities_added: int = 0,
    relations_added: int = 0,
    confidence_avg: float = 1.0,
    person_count: int = 0,
    org_count: int = 0,
    location_count: int = 0,
    source_type: str = "episodic",
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> None:
    db_conn, should_close = _get_graph_conn(conn, db_path)
    started_transaction = False

    try:
        started_transaction = _begin_graph_transaction(db_conn)
        now_ms = _now_ms()
        db_conn.execute(
            """
            INSERT INTO ner_extraction_log (
                memory_id,
                text_hash,
                entities_found,
                relations_found,
                model_used,
                latency_ms,
                timestamp,
                attempted_at,
                status,
                error,
                entities_added,
                relations_added,
                confidence_avg,
                person_count,
                org_count,
                location_count,
                source_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_id,
                text_hash,
                entities_found,
                relations_found,
                model_used,
                latency_ms,
                now_ms,
                now_ms,
                status,
                error,
                entities_added,
                relations_added,
                confidence_avg,
                person_count,
                org_count,
                location_count,
                source_type,
            ),
        )
        if started_transaction:
            db_conn.commit()
    except Exception:
        if started_transaction and getattr(db_conn, "in_transaction", False):
            db_conn.rollback()
        raise
    finally:
        _close_graph_conn(db_conn, should_close)


def clear_graph(
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> None:
    db_conn, should_close = _get_graph_conn(conn, db_path)
    started_transaction = False

    try:
        started_transaction = _begin_graph_transaction(db_conn)
        db_conn.execute("DELETE FROM entity_processing_log")
        db_conn.execute("DELETE FROM edges")
        db_conn.execute("DELETE FROM memory_entities")
        db_conn.execute("DELETE FROM ner_extraction_log")
        db_conn.execute("DELETE FROM entities")
        if started_transaction:
            db_conn.commit()
    except Exception:
        if started_transaction and getattr(db_conn, "in_transaction", False):
            db_conn.rollback()
        raise
    finally:
        _close_graph_conn(db_conn, should_close)


def get_graph_entity(
    name: str,
    entity_type: Optional[str] = None,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> Optional[Dict[str, Any]]:
    name_lower = name.lower().strip()
    if not name_lower:
        return None

    db_conn, should_close = _get_graph_conn(conn, db_path)

    try:
        if entity_type:
            row = db_conn.execute(
                """
                SELECT
                    id,
                    name,
                    type,
                    COALESCE(mention_count, occurrence_count, 0) AS mention_count,
                    first_seen,
                    last_seen,
                    COALESCE(attributes_json, attributes) AS attributes_json,
                    extraction_method,
                    attributes,
                    occurrence_count,
                    workspace_path
                FROM entities
                WHERE LOWER(name) = ? AND LOWER(type) = ?
                ORDER BY id
                LIMIT 1
                """,
                (name_lower, _normalize_graph_entity_type(entity_type).lower()),
            ).fetchone()
        else:
            row = db_conn.execute(
                """
                SELECT
                    id,
                    name,
                    type,
                    COALESCE(mention_count, occurrence_count, 0) AS mention_count,
                    first_seen,
                    last_seen,
                    COALESCE(attributes_json, attributes) AS attributes_json,
                    extraction_method,
                    attributes,
                    occurrence_count,
                    workspace_path
                FROM entities
                WHERE LOWER(name) = ?
                ORDER BY id
                LIMIT 1
                """,
                (name_lower,),
            ).fetchone()

        if not row:
            return None

        return {
            "id": row[0],
            "name": row[1],
            "type": row[2],
            "mention_count": row[3],
            "first_seen": row[4],
            "last_seen": row[5],
            "attributes_json": row[6],
            "extraction_method": row[7],
            "attributes": row[8],
            "occurrence_count": row[9],
            "workspace_path": row[10],
        }
    finally:
        _close_graph_conn(db_conn, should_close)


def get_connected_entities(
    entity_name: str,
    limit: int = 15,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> List[Dict[str, Any]]:
    entity = get_graph_entity(entity_name, conn=conn, db_path=db_path)
    if not entity:
        return []

    db_conn, should_close = _get_graph_conn(conn, db_path)

    try:
        rows = db_conn.execute(
            """
            SELECT
                e.id,
                e.name,
                e.type,
                COALESCE(e.mention_count, e.occurrence_count, 0) AS mention_count,
                e.first_seen,
                e.last_seen,
                COALESCE(e.attributes_json, e.attributes) AS attributes_json,
                e.extraction_method,
                e.attributes,
                e.occurrence_count,
                e.workspace_path,
                ed.relationship,
                ed.weight,
                ed.fact,
                ed.directed,
                ed.ner_source,
                ed.timestamp
            FROM edges ed
            JOIN entities e ON (
                (ed.source_id = e.id AND ed.target_id = ?)
                OR (ed.target_id = e.id AND ed.source_id = ?)
            )
            WHERE ed.source_id = ? OR ed.target_id = ?
            ORDER BY ed.weight DESC, ed.timestamp DESC
            LIMIT ?
            """,
            (entity["id"], entity["id"], entity["id"], entity["id"], limit),
        ).fetchall()
        return [
            {
                "id": row[0],
                "name": row[1],
                "type": row[2],
                "mention_count": row[3],
                "first_seen": row[4],
                "last_seen": row[5],
                "attributes_json": row[6],
                "extraction_method": row[7],
                "attributes": row[8],
                "occurrence_count": row[9],
                "workspace_path": row[10],
                "relationship": row[11],
                "weight": row[12],
                "fact": row[13],
                "directed": row[14],
                "ner_source": row[15],
                "timestamp": row[16],
            }
            for row in rows
        ]
    finally:
        _close_graph_conn(db_conn, should_close)


def get_unenriched_memory_entities(
    limit: int = 50,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> List[Tuple[int, int]]:
    db_conn, should_close = _get_graph_conn(conn, db_path)

    try:
        rows = db_conn.execute(
            """
            SELECT DISTINCT memory_id, entity_id
            FROM memory_entities
            WHERE enriched_at IS NULL
            ORDER BY memory_id
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [(int(row[0]), int(row[1])) for row in rows]
    finally:
        _close_graph_conn(db_conn, should_close)


def get_graph_stats(
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> Dict[str, int]:
    db_conn, should_close = _get_graph_conn(conn, db_path)

    try:
        entities = db_conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        edges = db_conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        memories = db_conn.execute(
            "SELECT COUNT(DISTINCT memory_id) FROM memory_entities"
        ).fetchone()[0]
        return {
            "entities": int(entities),
            "edges": int(edges),
            "memories_linked": int(memories),
        }
    finally:
        _close_graph_conn(db_conn, should_close)


def get_memory_text(
    memory_id: int,
    conn: Any | None = None,
    db_path: str | Path | None = None,
) -> Optional[str]:
    db_conn, should_close = _get_graph_conn(conn, db_path)

    try:
        row = db_conn.execute(
            "SELECT text FROM memory_nodes WHERE id = ?",
            (memory_id,),
        ).fetchone()
        if not row:
            return None
        return str(row[0]) if row[0] is not None else None
    finally:
        _close_graph_conn(db_conn, should_close)


# ═══════════════════════════════════════════════════════════════════════════════
# NIMA 2.0: GraphQLite Integration — Native Graph Queries
# ═══════════════════════════════════════════════════════════════════════════════


class UnifiedGraph:
    """GraphQLite wrapper for NIMA memory graph operations.

    Provides Cypher query support and graph algorithms (PageRank, Louvain,
    Dijkstra, BFS/DFS) directly on the unified SQLite database.

    Falls back gracefully to SQL-based traversal if GraphQLite is unavailable.
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        """Initialize GraphQLite on the unified database."""
        self._db_path = Path(db_path) if db_path else _db_path()
        self._graph: Any = None
        self._conn: Any = None

        if HAS_GRAPHQLITE and Graph is not None:
            try:
                self._graph = Graph(str(self._db_path))
            except (AttributeError, RuntimeError, TypeError, ValueError):
                self._graph = None

        # Always maintain SQL fallback connection
        self._conn = get_unified_conn(self._db_path)

    @property
    def has_native_graph(self) -> bool:
        """Return True if GraphQLite native graph is available."""
        return self._graph is not None

    def query(
        self, cypher: str, parameters: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Execute a Cypher query (native if available, SQL fallback otherwise)."""
        if self._graph is not None:
            try:
                return self._graph.query(cypher, parameters or {})
            except (TypeError, ValueError, RuntimeError):
                pass  # Fall through to SQL-based traversal
        return self._cypher_to_sql(cypher, parameters)

    def upsert_node(
        self,
        node_id: str,
        properties: Dict[str, Any],
        label: str = "Memory",
    ) -> bool:
        """Upsert a node into the graph."""
        if label not in _GRAPH_LABELS:
            label = "Memory"

        if self._graph is not None:
            try:
                self._graph.upsert_node(node_id, properties, label=label)
                return True
            except (AttributeError, RuntimeError, TypeError, ValueError):
                return False

        # SQL fallback: ensure node exists in memory_nodes
        import time as _time

        self._conn.execute(
            """INSERT OR REPLACE INTO memory_nodes (id, text, who, layer, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                node_id,
                properties.get("text", ""),
                properties.get("who", "unknown"),
                label.lower(),
                properties.get("created_at", int(_time.time())),
            ),
        )
        self._conn.commit()
        return True

    def upsert_edge(
        self,
        source_id: str,
        target_id: str,
        properties: Dict[str, Any],
        rel_type: str = "RELATED",
    ) -> bool:
        """Upsert an edge into the graph."""
        if self._graph is not None:
            try:
                self._graph.upsert_edge(
                    source_id, target_id, properties, rel_type=rel_type
                )
                return True
            except (AttributeError, RuntimeError, TypeError, ValueError):
                return False

        # SQL fallback: insert into memory_edges
        weight = properties.get("weight", 1.0)
        self._conn.execute(
            """INSERT OR REPLACE INTO memory_edges (source_id, target_id, relation, weight)
               VALUES (?, ?, ?, ?)""",
            (source_id, target_id, rel_type, weight),
        )
        self._conn.commit()
        return True

    def pagerank(self, iterations: int = 20, damping: float = 0.85) -> Dict[str, float]:
        """Calculate PageRank scores for memory nodes.

        PageRank measures node importance based on graph connectivity.
        Replaces custom importance_scorer.py connectedness scoring.
        """
        if self._graph is not None:
            try:
                return self._graph.pagerank(iterations=iterations, damping=damping)
            except (RuntimeError, TypeError, ValueError):
                pass
        return self._sql_pagerank(iterations, damping)

    def louvain(self) -> Dict[str, int]:
        """Run Louvain community detection.

        Groups related memories into clusters. Replaces Phase 9 cluster manager.
        Returns: {node_id: community_id}
        """
        if self._graph is not None:
            try:
                return self._graph.louvain()
            except (RuntimeError, TypeError, ValueError):
                pass
        return self._sql_louvain()

    def dijkstra(self, source: str, target: str) -> Optional[List[str]]:
        """Find shortest path between two memories.

        Replaces custom multi-hop traversal in graph_recall.py.
        Returns: List of node IDs from source to target, or None if no path.
        """
        if self._graph is not None:
            try:
                return self._graph.dijkstra(source, target)
            except (RuntimeError, TypeError, ValueError):
                pass
        return self._sql_dijkstra(source, target)

    def close(self) -> None:
        """Close graph and database connections."""
        if self._graph is not None:
            try:
                self._graph.close()
            except (OSError, RuntimeError, TypeError, ValueError):
                pass
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass

    # ═════════════════════════════════════════════════════════════════════════
    # SQL Fallback Implementations
    # ═════════════════════════════════════════════════════════════════════════

    def _cypher_to_sql(
        self, cypher: str, parameters: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Convert simple Cypher to SQL for fallback traversal."""
        # Handle MATCH (a:Memory)-[:r]->(b:Memory) RETURN a.text, b.text
        import re

        results: List[Dict[str, Any]] = []

        # Pattern for: MATCH (a)-[:RELATION]->(b) RETURN ...
        edge_pattern = re.compile(
            r"MATCH\s*\((\w+)\).*-\[:\s*(\w+)\s*\]->.*\((\w+)\).*RETURN\s+(.+)",
            re.IGNORECASE,
        )

        match = edge_pattern.search(cypher)
        if match:
            _, rel_type, _, return_clause = match.groups()
            # Simplified: get edges with relation type
            cursor = self._conn.execute(
                """SELECT mn1.text as a_text, mn2.text as b_text
                   FROM memory_edges me
                   JOIN memory_nodes mn1 ON me.source_id = mn1.id
                   JOIN memory_nodes mn2 ON me.target_id = mn2.id
                   WHERE me.relation = ?""",
                (rel_type,),
            )
            for row in cursor.fetchall():
                results.append({"a_text": row[0], "b_text": row[1]})

        return results

    def _sql_pagerank(self, iterations: int, damping: float) -> Dict[str, float]:
        """PageRank via SQL (iterative approximation)."""
        # Initialize all nodes with equal rank
        cursor = self._conn.execute("SELECT id FROM memory_nodes")
        nodes = [row[0] for row in cursor.fetchall()]
        if not nodes:
            return {}

        n = len(nodes)
        ranks = {node: 1.0 / n for node in nodes}

        for _ in range(iterations):
            new_ranks = {}
            for node in nodes:
                # Incoming edges and their sources
                cursor = self._conn.execute(
                    """SELECT source_id, weight FROM memory_edges WHERE target_id = ?""",
                    (node,),
                )
                incoming = cursor.fetchall()

                rank_sum = 0.0
                for source_id, weight in incoming:
                    # Outgoing count from source
                    cursor = self._conn.execute(
                        "SELECT COUNT(*) FROM memory_edges WHERE source_id = ?",
                        (source_id,),
                    )
                    out_count = cursor.fetchone()[0] or 1
                    rank_sum += (ranks.get(source_id, 0) / out_count) * weight

                new_ranks[node] = (1 - damping) / n + damping * rank_sum

            ranks = new_ranks

        return ranks

    def _sql_louvain(self) -> Dict[str, int]:
        """Simplified community detection via SQL (label propagation)."""
        cursor = self._conn.execute("SELECT id FROM memory_nodes")
        nodes = [row[0] for row in cursor.fetchall()]
        if not nodes:
            return {}

        # Initialize each node as its own community
        communities = {node: i for i, node in enumerate(nodes)}

        # Simple label propagation (simplified Louvain)
        for _ in range(10):  # Limited iterations
            for node in nodes:
                cursor = self._conn.execute(
                    """SELECT target_id, weight FROM memory_edges WHERE source_id = ?
                       UNION
                       SELECT source_id, weight FROM memory_edges WHERE target_id = ?""",
                    (node, node),
                )
                neighbors = cursor.fetchall()

                if neighbors:
                    # Vote weighted by edge weight
                    from collections import Counter

                    votes: Counter[int] = Counter()
                    for neighbor, weight in neighbors:
                        votes[communities.get(neighbor, 0)] += weight
                    if votes:
                        communities[node] = votes.most_common(1)[0][0]

        return communities

    def _sql_dijkstra(self, source: str, target: str) -> Optional[List[str]]:
        """Dijkstra shortest path via SQL."""
        import heapq

        # Priority queue: (distance, node, path)
        queue: List[Tuple[float, str, List[str]]] = [(0, source, [source])]
        visited: set = set()

        while queue:
            dist, current, path = heapq.heappop(queue)

            if current == target:
                return path

            if current in visited:
                continue
            visited.add(current)

            # Get neighbors
            cursor = self._conn.execute(
                """SELECT target_id, weight FROM memory_edges WHERE source_id = ?
                   UNION
                   SELECT source_id, weight FROM memory_edges WHERE target_id = ?""",
                (current, current),
            )
            for neighbor, weight in cursor.fetchall():
                if neighbor not in visited:
                    heapq.heappush(queue, (dist + weight, neighbor, path + [neighbor]))

        return None


def get_unified_graph(db_path: str | Path | None = None) -> UnifiedGraph:
    """Get a UnifiedGraph instance for the unified database.

    Example:
        graph = get_unified_graph()
        ranks = graph.pagerank()
        communities = graph.louvain()
        path = graph.dijkstra("mem_123", "mem_456")
        graph.close()
    """
    return UnifiedGraph(db_path)


# ═══════════════════════════════════════════════════════════════════════════════
# NIMA 2.0: Knowledge Graph Helper Functions
# ═══════════════════════════════════════════════════════════════════════════════


def get_memory_with_entities(conn: Any, memory_id: int) -> Optional[Dict[str, Any]]:
    """Get a memory with all its extracted entities and relations.

    Args:
        conn: Database connection from get_unified_conn()
        memory_id: The memory node ID

    Returns:
        Dictionary with memory, kernel, entities, and relations, or None if not found.
    """
    # Get memory node
    row = conn.execute(
        """SELECT id, text, summary, who, timestamp, workspace_path
           FROM memory_nodes WHERE id = ?""",
        (memory_id,),
    ).fetchone()
    if not row:
        return None

    result = {
        "id": row[0],
        "text": row[1],
        "summary": row[2],
        "who": row[3],
        "timestamp": row[4],
        "workspace_path": row[5],
        "kernel": None,
        "entities": [],
        "relations": [],
    }

    # Get MemoryKernel data
    kernel_row = conn.execute(
        """SELECT core_fact, memory_type, topic, importance_hint,
                  affect_signal, entities_json, relations_json, extracted_at
           FROM memory_kernels WHERE memory_id = ?""",
        (memory_id,),
    ).fetchone()
    if kernel_row:
        result["kernel"] = {
            "core_fact": kernel_row[0],
            "memory_type": kernel_row[1],
            "topic": kernel_row[2],
            "importance_hint": kernel_row[3],
            "affect_signal": kernel_row[4],
            "entities_json": kernel_row[5],
            "relations_json": kernel_row[6],
            "extracted_at": kernel_row[7],
        }

    # Get entities
    entity_rows = conn.execute(
        """SELECT e.id, e.name, e.type, e.attributes, e.workspace_path,
                  me.extraction_confidence
           FROM entities e
           JOIN memory_entities me ON me.entity_id = e.id
           WHERE me.memory_id = ?""",
        (memory_id,),
    ).fetchall()
    result["entities"] = [
        {
            "id": r[0],
            "name": r[1],
            "type": r[2],
            "attributes": r[3],
            "workspace_path": r[4],
            "confidence": r[5],
        }
        for r in entity_rows
    ]

    # Get knowledge relations
    relation_rows = conn.execute(
        """SELECT kr.id, kr.relation, kr.confidence,
                  se.name AS source_name, se.type AS source_type,
                  te.name AS target_name, te.type AS target_type
           FROM knowledge_relations kr
           JOIN entities se ON se.id = kr.source_entity_id
           JOIN entities te ON te.id = kr.target_entity_id
           WHERE kr.memory_id = ?""",
        (memory_id,),
    ).fetchall()
    result["relations"] = [
        {
            "id": r[0],
            "relation": r[1],
            "confidence": r[2],
            "source": {"name": r[3], "type": r[4]},
            "target": {"name": r[5], "type": r[6]},
        }
        for r in relation_rows
    ]

    return result


def get_memories_by_entity(
    conn: Any,
    entity_name: str,
    entity_type: Optional[str] = None,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Find all memories that mention a specific entity.

    Args:
        conn: Database connection
        entity_name: Name of the entity (e.g., "David", "NIMA")
        entity_type: Optional filter by type (e.g., "Person", "Project")
        limit: Maximum results

    Returns:
        List of memories with kernel data.
    """
    if entity_type:
        rows = conn.execute(
            """SELECT mn.id, mn.text, mn.who, mn.timestamp, mn.workspace_path,
                      mk.core_fact, mk.memory_type, mk.importance_hint
               FROM memory_nodes mn
               JOIN memory_entities me ON me.memory_id = mn.id
               JOIN entities e ON e.id = me.entity_id
               LEFT JOIN memory_kernels mk ON mk.memory_id = mn.id
               WHERE e.name = ? AND e.type = ? AND mn.is_ghost = 0
               ORDER BY mn.timestamp DESC
               LIMIT ?""",
            (entity_name, entity_type, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT mn.id, mn.text, mn.who, mn.timestamp, mn.workspace_path,
                      mk.core_fact, mk.memory_type, mk.importance_hint
               FROM memory_nodes mn
               JOIN memory_entities me ON me.memory_id = mn.id
               JOIN entities e ON e.id = me.entity_id
               LEFT JOIN memory_kernels mk ON mk.memory_id = mn.id
               WHERE e.name = ? AND mn.is_ghost = 0
               ORDER BY mn.timestamp DESC
               LIMIT ?""",
            (entity_name, limit),
        ).fetchall()

    return [
        {
            "id": r[0],
            "text": r[1],
            "who": r[2],
            "timestamp": r[3],
            "workspace_path": r[4],
            "core_fact": r[5],
            "memory_type": r[6],
            "importance_hint": r[7],
        }
        for r in rows
    ]


def get_entity_relationships(
    conn: Any,
    entity_name: str,
    relation_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Get all relationships for an entity (as source or target).

    Args:
        conn: Database connection
        entity_name: The entity to query
        relation_type: Optional filter by relation (e.g., "works_for")

    Returns:
        List of relationships with connected entities.
    """
    if relation_type:
        rows = conn.execute(
            """SELECT kr.relation, kr.confidence, kr.occurrence_count,
                      se.name AS source_name, se.type AS source_type,
                      te.name AS target_name, te.type AS target_type
               FROM knowledge_relations kr
               JOIN entities se ON se.id = kr.source_entity_id
               JOIN entities te ON te.id = kr.target_entity_id
               WHERE (se.name = ? OR te.name = ?) AND kr.relation = ?
               ORDER BY kr.confidence DESC, kr.occurrence_count DESC""",
            (entity_name, entity_name, relation_type),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT kr.relation, kr.confidence, kr.occurrence_count,
                      se.name AS source_name, se.type AS source_type,
                      te.name AS target_name, te.type AS target_type
               FROM knowledge_relations kr
               JOIN entities se ON se.id = kr.source_entity_id
               JOIN entities te ON te.id = kr.target_entity_id
               WHERE se.name = ? OR te.name = ?
               ORDER BY kr.confidence DESC, kr.occurrence_count DESC""",
            (entity_name, entity_name),
        ).fetchall()

    return [
        {
            "relation": r[0],
            "confidence": r[1],
            "occurrences": r[2],
            "source": {"name": r[3], "type": r[4]},
            "target": {"name": r[5], "type": r[6]},
            "direction": "outgoing" if r[3] == entity_name else "incoming",
        }
        for r in rows
    ]


def _serialize_entity_version_row(row: Any) -> Dict[str, Any]:
    return {
        "entity_id": row[0],
        "name": row[1],
        "type": row[2],
        "workspace_path": row[3],
        "version_number": row[4],
        "attributes": _load_json_object(row[5]),
        "changed_fields": _load_json_array(row[6]),
        "changed_by": row[7],
        "change_reason": row[8],
        "valid_from": row[9],
        "valid_to": row[10],
        "is_current": row[10] is None,
    }


def _get_entity_version_row(
    conn: Any, entity_id: int, version_number: int
) -> Optional[Dict[str, Any]]:
    if not _table_exists(conn, "entity_versions"):
        return None

    row = conn.execute(
        """SELECT e.id, e.name, e.type, e.workspace_path,
                  ev.version_number, ev.attributes, ev.changed_fields,
                  ev.changed_by, ev.change_reason, ev.valid_from, ev.valid_to
           FROM entity_versions ev
           JOIN entities e ON e.id = ev.entity_id
           WHERE ev.entity_id = ? AND ev.version_number = ?""",
        (entity_id, version_number),
    ).fetchone()
    if not row:
        return None
    return _serialize_entity_version_row(row)


def _diff_entity_attributes(
    attributes_a: Dict[str, Any], attributes_b: Dict[str, Any]
) -> Dict[str, Any]:
    added_fields = sorted(key for key in attributes_b if key not in attributes_a)
    removed_fields = sorted(key for key in attributes_a if key not in attributes_b)
    modified_fields = sorted(
        key
        for key in set(attributes_a) & set(attributes_b)
        if attributes_a[key] != attributes_b[key]
    )
    changed_fields = sorted(added_fields + removed_fields + modified_fields)

    return {
        "added_fields": added_fields,
        "removed_fields": removed_fields,
        "modified_fields": modified_fields,
        "changed_fields": changed_fields,
        "differences": {
            key: {"from": attributes_a.get(key), "to": attributes_b.get(key)}
            for key in changed_fields
        },
    }


def get_entity_version_history(
    conn: Any,
    entity_id: int,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    if limit <= 0 or not _table_exists(conn, "entity_versions"):
        return []

    rows = conn.execute(
        """SELECT e.id, e.name, e.type, e.workspace_path,
                  ev.version_number, ev.attributes, ev.changed_fields,
                  ev.changed_by, ev.change_reason, ev.valid_from, ev.valid_to
           FROM entity_versions ev
           JOIN entities e ON e.id = ev.entity_id
           WHERE ev.entity_id = ?
           ORDER BY ev.version_number DESC
           LIMIT ?""",
        (entity_id, limit),
    ).fetchall()

    return [_serialize_entity_version_row(row) for row in rows]


def get_entity_at_point_in_time(
    conn: Any,
    entity_id: int,
    timestamp: int,
) -> Optional[Dict[str, Any]]:
    if timestamp < 0 or not _table_exists(conn, "entity_versions"):
        return None

    row = conn.execute(
        """SELECT e.id, e.name, e.type, e.workspace_path,
                  ev.version_number, ev.attributes, ev.changed_fields,
                  ev.changed_by, ev.change_reason, ev.valid_from, ev.valid_to
           FROM entity_versions ev
           JOIN entities e ON e.id = ev.entity_id
           WHERE ev.entity_id = ?
             AND ev.valid_from <= ?
             AND (ev.valid_to IS NULL OR ev.valid_to > ?)
           ORDER BY ev.version_number DESC
           LIMIT 1""",
        (entity_id, timestamp, timestamp),
    ).fetchone()

    if not row:
        return None
    return _serialize_entity_version_row(row)


def compare_entity_versions(
    conn: Any,
    entity_id: int,
    version_a: int,
    version_b: int,
) -> Dict[str, Any]:
    record_a = _get_entity_version_row(conn, entity_id, version_a)
    record_b = _get_entity_version_row(conn, entity_id, version_b)

    if not record_a or not record_b:
        raise ValueError(
            f"Unable to compare entity {entity_id} versions {version_a} and {version_b}"
        )

    diff = _diff_entity_attributes(record_a["attributes"], record_b["attributes"])
    return {
        "entity_id": entity_id,
        "name": record_a["name"],
        "type": record_a["type"],
        "version_a": record_a,
        "version_b": record_b,
        **diff,
    }


def store_knowledge_extraction(
    conn: Any,
    memory_id: int,
    kernel: Dict[str, Any],
    entities: List[Dict[str, Any]],
    relations: List[Dict[str, Any]],
    extraction_latency_ms: int = 0,
    source_type: str = "episodic",
    text_hash: str = "",
) -> None:
    """Store KnowledgeMiner extraction results to unified DB.

    Args:
        conn: Database connection (should be in transaction)
        memory_id: The memory this extraction is for
        kernel: MemoryKernel dict with core_fact, memory_type, topic, etc.
        entities: List of entity dicts with name, type, attributes
        relations: List of relation dicts with source, target, relation
        extraction_latency_ms: Performance metric
        source_type: Pipeline source type ('episodic', 'dream', 'backfill') for auditing
        text_hash: Hash of source text for audit trail
    """
    now = int(datetime.now().timestamp() * 1000)

    # Guard against None arguments
    kernel_data = kernel or {}
    entities = entities or []
    relations = relations or []

    # Store MemoryKernel
    conn.execute(
        """INSERT OR REPLACE INTO memory_kernels
           (memory_id, core_fact, memory_type, topic, importance_hint,
            affect_signal, entities_json, relations_json, extracted_at, extraction_latency_ms)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            memory_id,
            kernel_data.get("core_fact"),
            kernel_data.get("memory_type"),
            kernel_data.get("topic"),
            kernel_data.get("importance_hint"),
            kernel_data.get("affect_signal"),
            kernel_data.get("entities_json"),
            kernel_data.get("relations_json"),
            now,
            extraction_latency_ms,
        ),
    )

    entity_ids: Dict[str, int] = {}

    # Store entities and create junctions
    for entity in entities:
        entity_name = str(entity.get("name", "")).strip()
        if not entity_name:
            continue

        entity_type = str(entity.get("type", "Entity")).strip() or "Entity"
        entity_attributes = _normalize_entity_attribute_map(entity.get("attributes"))

        existing = get_graph_entity(
            entity_name,
            entity_type,
            conn=conn,
        )

        merged_attributes = entity_attributes
        if existing:
            merged_attributes = _load_json_object(
                _merge_entity_attributes(
                    existing.get("attributes") or existing.get("attributes_json"),
                    entity_attributes,
                )
            )

        entity_id, _ = upsert_entity(
            name=entity_name,
            entity_type=entity_type,
            extraction_method=str(kernel_data.get("extraction_method") or "llm"),
            attributes=merged_attributes,
            conn=conn,
        )

        if entity.get("workspace_path"):
            conn.execute(
                """UPDATE entities
                   SET workspace_path = COALESCE(?, workspace_path)
                   WHERE id = ?""",
                (entity.get("workspace_path"), entity_id),
            )

        link_memory_to_entity(
            memory_id=memory_id,
            entity_id=entity_id,
            role=entity_type.lower(),
            conn=conn,
        )
        entity_ids[entity_name.lower()] = int(entity_id)

    # Store relations
    for rel in relations:
        source_name = str(rel.get("source", "")).strip()
        target_name = str(rel.get("target", "")).strip()

        source_id = entity_ids.get(source_name.lower())
        target_id = entity_ids.get(target_name.lower())

        if source_id is None and source_name:
            source_entity = get_graph_entity(source_name, conn=conn)
            if source_entity:
                source_id = int(source_entity["id"])

        if target_id is None and target_name:
            target_entity = get_graph_entity(target_name, conn=conn)
            if target_entity:
                target_id = int(target_entity["id"])

        if source_id is not None and target_id is not None:
            # Check if relation exists
            existing = conn.execute(
                """SELECT id, occurrence_count FROM knowledge_relations
                   WHERE source_entity_id = ? AND target_entity_id = ? AND relation = ?""",
                (source_id, target_id, rel["relation"]),
            ).fetchone()

            if existing:
                # Update occurrence count
                conn.execute(
                    """UPDATE knowledge_relations
                       SET occurrence_count = occurrence_count + 1,
                           confidence = MAX(confidence, ?)
                       WHERE id = ?""",
                    (rel.get("confidence", 1.0), existing[0]),
                )
            else:
                # Insert new relation
                conn.execute(
                    """INSERT INTO knowledge_relations
                       (source_entity_id, target_entity_id, relation, confidence, memory_id, first_seen)
                        VALUES (?,?,?,?,?,?)""",
                    (
                        source_id,
                        target_id,
                        rel["relation"],
                        rel.get("confidence", 1.0),
                        memory_id,
                        now,
                    ),
                )

    # Log NER extraction for audit (counts, confidence, source_type)
    text_hash_value = (
        text_hash or hashlib.sha256(str(memory_id).encode()).hexdigest()[:16]
    )
    confidence_vals = [e.get("confidence", 1.0) for e in entities]
    confidence_avg = (
        sum(confidence_vals) / len(confidence_vals) if confidence_vals else 1.0
    )
    person_count = sum(1 for e in entities if e.get("type") == "Person")
    org_count = sum(1 for e in entities if e.get("type") == "Organization")
    location_count = sum(1 for e in entities if e.get("type") == "Location")

    conn.execute(
        """INSERT INTO ner_extraction_log (
            memory_id, text_hash, entities_found, relations_found, model_used,
            latency_ms, timestamp, attempted_at, status, entities_added, relations_added,
            confidence_avg, person_count, org_count, location_count, source_type
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            memory_id,
            text_hash_value,
            len(entities),
            len(relations),
            str(kernel_data.get("extraction_method") or "llm"),
            extraction_latency_ms,
            now,
            now,
            "success",
            len(entities),
            len(relations),
            confidence_avg,
            person_count,
            org_count,
            location_count,
            source_type,
        ),
    )


def log_ner_extraction(
    conn: Any,
    memory_id: int,
    text_hash: str,
    entities_found: int,
    relations_found: int,
    model_used: str,
    latency_ms: int,
    status: str,
    error: Optional[str] = None,
    entities_added: int = 0,
    relations_added: int = 0,
) -> None:
    now = int(datetime.now().timestamp() * 1000)

    conn.execute(
        """INSERT INTO ner_extraction_log
           (memory_id, text_hash, entities_found, relations_found, model_used,
            latency_ms, timestamp, attempted_at, status, error, entities_added, relations_added)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            memory_id,
            text_hash,
            entities_found,
            relations_found,
            model_used,
            latency_ms,
            now,
            now,
            status,
            error,
            entities_added,
            relations_added,
        ),
    )


# ═══════════════════════════════════════════════════════════════════════════════
# AFFECTIVE CORE: Next-Generation Helper Functions
# ═══════════════════════════════════════════════════════════════════════════════


def store_memory_affective_tag(
    conn: Any,
    memory_id: int,
    affect_vector: List[float],
    valence: str = "neutral",
) -> None:
    """Store affective tag for a memory at capture time.

    Args:
        conn: Database connection
        memory_id: The memory to tag
        affect_vector: 7D Panksepp affect vector [SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]
        valence: "positive", "negative", or "neutral"
    """
    import json

    now = int(datetime.now().timestamp())

    # Determine dominant affect and intensity
    affects = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
    dominant_idx = int(max(range(7), key=lambda i: affect_vector[i]))
    dominant_affect = affects[dominant_idx]
    intensity = float(affect_vector[dominant_idx])

    conn.execute(
        """INSERT OR REPLACE INTO memory_affective_tags
           (memory_id, affect_vector, dominant_affect, intensity, valence, captured_at)
           VALUES (?,?,?,?,?,?)""",
        (
            memory_id,
            json.dumps(affect_vector),
            dominant_affect,
            intensity,
            valence,
            now,
        ),
    )


def get_memory_affective_tag(conn: Any, memory_id: int) -> Optional[Dict[str, Any]]:
    """Retrieve affective tag for a memory."""
    import json

    row = conn.execute(
        """SELECT affect_vector, dominant_affect, intensity, valence, captured_at
           FROM memory_affective_tags WHERE memory_id = ?""",
        (memory_id,),
    ).fetchone()

    if not row:
        return None

    return {
        "memory_id": memory_id,
        "affect_vector": json.loads(row[0]),
        "dominant_affect": row[1],
        "intensity": row[2],
        "valence": row[3],
        "captured_at": row[4],
    }


def get_entity_affective_profile(conn: Any, entity_id: int) -> Optional[Dict[str, Any]]:
    """Retrieve affective profile for an entity."""
    import json

    row = conn.execute(
        """SELECT affect_signature, contextual_signatures, total_interactions,
                  positive_ratio, last_interaction, updated_at
           FROM entity_affective_profiles WHERE entity_id = ?""",
        (entity_id,),
    ).fetchone()

    if not row:
        return None

    return {
        "entity_id": entity_id,
        "affect_signature": json.loads(row[0]),
        "contextual_signatures": json.loads(row[1]) if row[1] else {},
        "total_interactions": row[2],
        "positive_ratio": row[3],
        "last_interaction": row[4],
        "updated_at": row[5],
    }


def update_entity_affective_profile(
    conn: Any,
    entity_id: int,
    interaction_affect: List[float],
    outcome: str,
) -> None:
    """Update entity affective profile based on interaction (Hebbian learning)."""
    import json

    now = int(datetime.now().timestamp())

    # Learning rate based on outcome
    learning_rate = {"positive": 0.15, "neutral": 0.05, "negative": -0.10}.get(
        outcome, 0.05
    )

    # Get existing profile or create new
    existing = get_entity_affective_profile(conn, entity_id)

    if existing:
        # Update with moving average (pure Python, no numpy)
        old_sig = existing["affect_signature"]
        new_sig = [
            (1 - learning_rate) * old + learning_rate * new
            for old, new in zip(old_sig, interaction_affect)
        ]
        total = existing["total_interactions"] + 1

        # Update positive ratio
        if outcome == "positive":
            positive_ratio = (
                existing["total_interactions"] * existing["positive_ratio"] + 1
            ) / total
        elif outcome == "negative":
            positive_ratio = (
                existing["total_interactions"] * existing["positive_ratio"]
            ) / total
        else:
            positive_ratio = existing["positive_ratio"]

        conn.execute(
            """UPDATE entity_affective_profiles
               SET affect_signature = ?, total_interactions = ?, positive_ratio = ?,
                   last_interaction = ?, updated_at = ?
               WHERE entity_id = ?""",
            (
                json.dumps(new_sig),
                total,
                positive_ratio,
                now,
                now,
                entity_id,
            ),
        )
    else:
        # Create new profile
        total = 1
        positive_ratio = 1.0 if outcome == "positive" else 0.0

        conn.execute(
            """INSERT INTO entity_affective_profiles
               (entity_id, affect_signature, total_interactions, positive_ratio,
                last_interaction, updated_at)
               VALUES (?,?,?,?,?,?)""",
            (
                entity_id,
                json.dumps(interaction_affect),
                total,
                positive_ratio,
                now,
                now,
            ),
        )


def retrieve_affectively_resonant_memories(
    conn: Any,
    target_affect: List[float],
    top_k: int = 10,
    valence_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Retrieve memories that resonate with target affect (emotional similarity)."""
    import json

    # Get candidate memories
    query = """SELECT m.id, m.text, m.timestamp, m.who, mat.affect_vector
               FROM memory_nodes m
               JOIN memory_affective_tags mat ON m.id = mat.memory_id"""

    params = []
    if valence_filter:
        query += " WHERE mat.valence = ?"
        params.append(valence_filter)

    query += " ORDER BY m.timestamp DESC LIMIT 1000"

    rows = conn.execute(query, params).fetchall()

    scored = []

    # Pure Python cosine similarity (no numpy)
    target = target_affect
    target_norm = sum(x * x for x in target) ** 0.5

    for row in rows:
        memory_id, text, timestamp, who, affect_json = row
        memory_affect = json.loads(affect_json)

        # Cosine similarity
        dot_product = sum(t * m for t, m in zip(target, memory_affect))
        memory_norm = sum(x * x for x in memory_affect) ** 0.5
        similarity = dot_product / (target_norm * memory_norm + 1e-8)

        scored.append(
            {
                "id": memory_id,
                "text": text,
                "timestamp": timestamp,
                "who": who,
                "affect_match_score": float(similarity),
            }
        )

    scored.sort(key=lambda x: x["affect_match_score"], reverse=True)
    return scored[:top_k]


def record_response_pattern(
    conn: Any,
    user_affect_sig: str,
    response_affect_sig: str,
    context_topic: str,
    outcome: str,
    engagement_score: float,
) -> None:
    """Record a response pattern for Hebbian learning."""
    now = int(datetime.now().timestamp())
    pattern_key = f"{user_affect_sig}-to-{response_affect_sig}-{context_topic}"

    # Check if pattern exists
    existing = conn.execute(
        """SELECT id, occurrence_count, positive_count, total_engagement
           FROM response_patterns WHERE pattern_key = ?""",
        (pattern_key,),
    ).fetchone()

    if existing:
        pattern_id, count, positive_count, total_eng = existing
        new_count = count + 1
        new_positive = positive_count + (1 if outcome == "positive" else 0)
        new_engagement = total_eng + engagement_score

        conn.execute(
            """UPDATE response_patterns
               SET occurrence_count = ?, positive_count = ?,
                   total_engagement = ?, last_seen = ?
               WHERE id = ?""",
            (new_count, new_positive, new_engagement, now, pattern_id),
        )
    else:
        positive_count = 1 if outcome == "positive" else 0
        conn.execute(
            """INSERT INTO response_patterns
               (pattern_key, user_affect_sig, response_affect_sig, context_topic,
                occurrence_count, positive_count, total_engagement, first_seen, last_seen)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                pattern_key,
                user_affect_sig,
                response_affect_sig,
                context_topic,
                1,
                positive_count,
                engagement_score,
                now,
                now,
            ),
        )


def get_optimal_response_pattern(
    conn: Any, user_affect_sig: str, context_topic: str
) -> Optional[Dict[str, Any]]:
    """Get the optimal response affect pattern for given user state and context."""
    rows = conn.execute(
        """SELECT response_affect_sig, occurrence_count, positive_count, total_engagement
           FROM response_patterns
           WHERE user_affect_sig = ? AND context_topic = ?
           ORDER BY occurrence_count DESC""",
        (user_affect_sig, context_topic),
    ).fetchall()

    if not rows:
        return None

    # Score by success rate and engagement
    best = None
    best_score = -1

    for row in rows:
        response_sig, count, positive, total_eng = row
        if count > 0:
            success_rate = positive / count
            avg_engagement = total_eng / count
            score = success_rate * 0.6 + avg_engagement * 0.4

            if score > best_score:
                best_score = score
                best = {
                    "response_affect_sig": response_sig,
                    "occurrence_count": count,
                    "success_rate": success_rate,
                    "avg_engagement": avg_engagement,
                }

    return best


def get_memories_by_response_pattern(
    conn: Any,
    user_affect_sig: str,
    limit: int = 10,
) -> List[int]:
    pattern_rows = conn.execute(
        """SELECT response_affect_sig, context_topic, occurrence_count,
                  positive_count, total_engagement
           FROM response_patterns
           WHERE user_affect_sig = ?
           ORDER BY occurrence_count DESC, total_engagement DESC, last_seen DESC
           LIMIT ?""",
        (user_affect_sig, max(limit * 3, 10)),
    ).fetchall()

    if not pattern_rows:
        return []

    scored: Dict[int, Dict[str, float]] = {}
    candidate_limit = max(limit, 5)

    for response_sig, context_topic, count, positive, total_engagement in pattern_rows:
        if not response_sig or count <= 0:
            continue

        dominant_affect, _, intensity_text = response_sig.partition("-")
        if not dominant_affect:
            continue

        try:
            target_intensity = float(intensity_text or 0.0)
        except ValueError:
            target_intensity = 0.0

        success_rate = positive / count
        avg_engagement = total_engagement / count
        pattern_score = success_rate * 0.6 + avg_engagement * 0.4

        memory_rows = conn.execute(
            """SELECT mn.id,
                      mn.timestamp,
                      ABS(mat.intensity - ?) AS intensity_delta,
                      CASE
                          WHEN ? != '' AND LOWER(COALESCE(mk.topic, '')) = LOWER(?)
                          THEN 1
                          ELSE 0
                      END AS topic_match
               FROM memory_nodes mn
               JOIN memory_affective_tags mat ON mat.memory_id = mn.id
               LEFT JOIN memory_kernels mk ON mk.memory_id = mn.id
               WHERE mn.is_ghost = 0
                 AND (mn.layer = 'output' OR mn.who = 'self')
                 AND mat.dominant_affect = ?
               ORDER BY topic_match DESC, intensity_delta ASC, mn.timestamp DESC
               LIMIT ?""",
            (
                target_intensity,
                context_topic or "",
                context_topic or "",
                dominant_affect,
                candidate_limit,
            ),
        ).fetchall()

        for rank, (memory_id, timestamp, intensity_delta, topic_match) in enumerate(
            memory_rows
        ):
            intensity_bonus = max(0.0, 1.0 - float(intensity_delta)) * 0.2
            topic_bonus = 0.2 if topic_match else 0.0
            rank_bonus = 0.05 / (rank + 1)
            score = pattern_score + intensity_bonus + topic_bonus + rank_bonus

            existing = scored.get(memory_id)
            if existing is None or score > existing["score"]:
                scored[memory_id] = {
                    "score": score,
                    "timestamp": float(timestamp or 0),
                }

    ranked = sorted(
        scored.items(),
        key=lambda item: (item[1]["score"], item[1]["timestamp"]),
        reverse=True,
    )
    return [memory_id for memory_id, _ in ranked[:limit]]


def store_episodic_memory(
    db_path: str | Path | None = None,
    text: str = "",
    who: str = "capture",
    layer: str = "contemplation",
    timestamp: int | None = None,
    session_key: str | None = None,
    affect_json: str | None = None,
    importance: float = 0.5,
) -> int:
    """Store an episodic/contemplation memory directly to the database.

    Args:
        db_path: Path to the database (defaults to NIMA_DB_PATH)
        text: Memory content text
        who: Source of the memory
        layer: Memory layer/type (e.g., 'contemplation', 'episodic')
        timestamp: Unix timestamp in milliseconds (defaults to now)
        session_key: Optional session identifier
        affect_json: Optional affect/emotion data as JSON string
        importance: Importance score 0.0-1.0

    Returns:
        Memory ID (rowid) of the inserted memory
    """
    if timestamp is None:
        timestamp = int(datetime.now().timestamp() * 1000)

    clean_text = str(text or "")
    summary = " ".join(clean_text.split())[:300].strip()
    if not summary:
        summary = "[episodic distillate]"

    affect_payload = affect_json
    if affect_payload == "":
        affect_payload = "{}"

    conn = get_unified_conn(db_path)
    cursor = conn.execute(
        """INSERT INTO memory_nodes
           (timestamp, layer, text, summary, who, session_key, affect_json,
            created_at, importance_hint, is_ghost)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
        (
            timestamp,
            layer,
            clean_text,
            summary,
            who,
            session_key,
            affect_payload,
            int(datetime.now().timestamp()),
            importance,
        ),
    )
    conn.commit()
    memory_id = cursor.lastrowid
    return memory_id if memory_id is not None else -1
