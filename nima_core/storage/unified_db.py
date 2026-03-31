"""Unified SQLite database for NIMA 2.0 — single file, all extensions."""

from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import sqlite_vec
import sqlean
import sqlean.extensions as _sqlean_ext

# NIMA 2.0: GraphQLite for native graph queries (optional, graceful fallback)
try:
    from graphqlite import Graph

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
        "memory_entities",
        "knowledge_relations",
        "memory_kernels",
    }
)

# GraphQLite graph labels for NIMA memory entities
_GRAPH_LABELS = frozenset({"Memory", "Entity", "Topic", "Turn"})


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
            bayes_confidence REAL DEFAULT 0.5,
            workspace_path TEXT  -- NIMA 2.0: Project/workspace location for "where is it?" queries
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

        -- Hebbian edge weights
        CREATE TABLE IF NOT EXISTS hebbian_edges (
            id INTEGER PRIMARY KEY,
            source_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            target_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            weight REAL DEFAULT 1.0,
            co_occurrences INTEGER DEFAULT 1,
            last_updated INTEGER  -- Unix epoch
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

        -- NIMA 2.0: Junction table for memory-entity relationships
        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            extraction_confidence REAL DEFAULT 1.0,
            extracted_at INTEGER,            -- timestamp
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
        CREATE INDEX IF NOT EXISTS idx_entities_workspace ON entities(workspace_path);
        CREATE INDEX IF NOT EXISTS idx_memory_entities_memory ON memory_entities(memory_id);
        CREATE INDEX IF NOT EXISTS idx_memory_entities_entity ON memory_entities(entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_source ON knowledge_relations(source_entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_target ON knowledge_relations(target_entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_relation ON knowledge_relations(relation);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_memory ON knowledge_relations(memory_id);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_type ON memory_kernels(memory_type);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_topic ON memory_kernels(topic);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_importance ON memory_kernels(importance_hint);
    """)

    # Vector table — created separately (sqlite-vec syntax)
    # memory_id corresponds to memory_nodes(id), enforced by application
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec
        USING vec0(memory_id INTEGER PRIMARY KEY, embedding float[768])
    """)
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
            except Exception:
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
            except Exception:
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
            except Exception:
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
            except Exception:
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
            except Exception:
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
            except Exception:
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
            except Exception:
                pass
        return self._sql_dijkstra(source, target)

    def close(self) -> None:
        """Close graph and database connections."""
        if self._graph is not None:
            try:
                self._graph.close()
            except Exception:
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
