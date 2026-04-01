#!/usr/bin/env python3
"""Migration Definitions - Legacy schema for graph.sqlite.

DEPRECATED: This module defines the legacy graph.sqlite schema (entities, edges,
            relationships tables). This is NOT the canonical NIMA 3.2.0 schema.

For the current canonical schema, see nima_core/storage/unified_db.py which
            creates memory_nodes, memory_edges, knowledge_relations, etc.

These migrations are kept for backwards compatibility with existing graph.sqlite
            databases but new installations use unified_db.py exclusively.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import List


@dataclass
class Migration:
    """Represents a database migration."""

    version: int
    name: str
    description: str
    sql: str
    checksum: str = ""

    def __post_init__(self):
        if not self.checksum:
            self.checksum = hashlib.sha256(self.sql.encode()).hexdigest()[:16]


def get_default_migrations() -> List[Migration]:
    """Return the list of default migrations for NIMA Core."""
    migrations = []

    # Migration 1: Initial schema
    migrations.append(
        Migration(
            version=1,
            name="initial_schema",
            description="Create initial schema with foreign key support",
            sql="""
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                properties_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(name, type)
            );

            CREATE TABLE IF NOT EXISTS relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                properties_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(source_id) REFERENCES entities(id) ON DELETE CASCADE,
                FOREIGN KEY(target_id) REFERENCES entities(id) ON DELETE CASCADE
            );
        """,
        )
    )

    # Migration 2: Add composite indexes
    migrations.append(
        Migration(
            version=2,
            name="add_composite_indexes",
            description="Add composite indexes for common query patterns",
            sql="""
            CREATE INDEX IF NOT EXISTS idx_entities_name_type ON entities(name, type);
            CREATE INDEX IF NOT EXISTS idx_relationships_source ON relationships(source_id);
            CREATE INDEX IF NOT EXISTS idx_relationships_target ON relationships(target_id);
        """,
        )
    )

    # Migration 3: Add query limits tracking
    migrations.append(
        Migration(
            version=3,
            name="add_query_limits",
            description="Add table for tracking query limits and performance",
            sql="""
            CREATE TABLE IF NOT EXISTS query_limits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query_hash TEXT UNIQUE NOT NULL,
                query_pattern TEXT,
                max_results INTEGER DEFAULT 100,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """,
        )
    )

    # Migration 4: Add entity mentions tracking
    migrations.append(
        Migration(
            version=4,
            name="add_entity_mentions",
            description="Add mention_count tracking to entities table",
            sql="""
            PRAGMA foreign_keys = ON;
            ALTER TABLE entities ADD COLUMN mention_count INTEGER DEFAULT 0;
            ALTER TABLE entities ADD COLUMN extraction_method TEXT DEFAULT 'keyword';
            ALTER TABLE entities ADD COLUMN attributes_json TEXT DEFAULT NULL;
        """,
        )
    )

    # Migration 5: Add relationship metadata
    migrations.append(
        Migration(
            version=5,
            name="add_relationship_metadata",
            description="Add metadata fields to relationships table",
            sql="""
            PRAGMA foreign_keys = ON;
            ALTER TABLE relationships ADD COLUMN weight REAL DEFAULT 1.0;
            ALTER TABLE relationships ADD COLUMN fact TEXT DEFAULT NULL;
            ALTER TABLE relationships ADD COLUMN directed BOOLEAN DEFAULT 0;
            ALTER TABLE relationships ADD COLUMN ner_source BOOLEAN DEFAULT 0;
            ALTER TABLE relationships ADD COLUMN timestamp TEXT DEFAULT CURRENT_TIMESTAMP;

            CREATE INDEX IF NOT EXISTS idx_relationships_timestamp ON relationships(timestamp);
        """,
        )
    )

    # Migration 6: Create memory-entities link table
    migrations.append(
        Migration(
            version=6,
            name="create_memory_entities_table",
            description="Create table linking memories to entities",
            sql="""
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS memory_entities (
                memory_id INTEGER NOT NULL,
                entity_id INTEGER NOT NULL,
                role TEXT,
                enriched_at TEXT DEFAULT NULL,
                FOREIGN KEY (entity_id) REFERENCES entities(id),
                UNIQUE(memory_id, entity_id, role)
            );

            CREATE INDEX IF NOT EXISTS idx_mem_entity ON memory_entities(memory_id);
            CREATE INDEX IF NOT EXISTS idx_mem_entity_enriched ON memory_entities(enriched_at);
        """,
        )
    )

    # Migration 7: Rename relationships to edges
    migrations.append(
        Migration(
            version=7,
            name="rename_relationships_to_edges",
            description="Rename relationships table to edges for consistency",
            sql="""
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                relationship TEXT NOT NULL,
                weight REAL DEFAULT 1.0,
                fact TEXT DEFAULT NULL,
                directed BOOLEAN DEFAULT 0,
                ner_source BOOLEAN DEFAULT 0,
                timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(source_id) REFERENCES entities(id) ON DELETE CASCADE,
                FOREIGN KEY(target_id) REFERENCES entities(id) ON DELETE CASCADE,
                UNIQUE(source_id, target_id, relationship)
            );

            INSERT OR IGNORE INTO edges
                (id, source_id, target_id, relationship, weight, fact, directed, ner_source, timestamp)
            SELECT
                id, source_id, target_id, type,
                COALESCE(weight, 1.0),
                COALESCE(fact, properties_json),
                COALESCE(directed, 0),
                COALESCE(ner_source, 0),
                COALESCE(timestamp, created_at)
            FROM relationships WHERE type IS NOT NULL;

            DROP TABLE IF EXISTS relationships;

            CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
            CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
            CREATE INDEX IF NOT EXISTS idx_edges_timestamp ON edges(timestamp);
        """,
        )
    )

    # Migration 8: NER extraction log
    migrations.append(
        Migration(
            version=8,
            name="ner_extractor_schema",
            description="Add NER entity attributes, extraction metadata, and relation audit fields",
            sql="""
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS ner_extraction_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id INTEGER,
                text_hash TEXT NOT NULL,
                entities_found INTEGER DEFAULT 0,
                relations_found INTEGER DEFAULT 0,
                model_used TEXT,
                latency_ms INTEGER,
                timestamp TEXT NOT NULL,
                attempted_at TEXT,
                status TEXT,
                error TEXT,
                entities_added INTEGER,
                relations_added INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_ner_log_timestamp ON ner_extraction_log(timestamp);
            CREATE INDEX IF NOT EXISTS idx_ner_log_memory_id ON ner_extraction_log(memory_id);
        """,
        )
    )

    return migrations
