#!/usr/bin/env python3
"""Migration Manager - Backwards compatibility shim (LEGACY).

DEPRECATED: This module is a shim for the legacy migration system.

The migration system in nima_core/storage/migrations/ is for the OLD graph.sqlite
schema (entities, edges, relationships). This is NOT the canonical NIMA 3.2.0 schema.

For NIMA 3.2.0+ unified database (nima.db), use:
    from nima_core.storage.unified_db import get_unified_conn, _create_schema

The unified_db module creates the canonical tables:
    - memory_nodes (not entities)
    - memory_edges (not edges/relationships)
    - knowledge_relations
    - memory_kernels
    - etc.

This shim is kept for backwards compatibility but new code should NOT use it.
"""

from nima_core.storage.migrations import (
    Migration,
    MigrationManager,
    MigrationExecutor,
    SchemaHelpers,
    get_default_migrations,
    run_all_migrations,
)

__all__ = [
    "Migration",
    "MigrationManager",
    "MigrationExecutor",
    "SchemaHelpers",
    "get_default_migrations",
    "run_all_migrations",
]
