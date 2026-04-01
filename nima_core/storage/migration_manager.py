#!/usr/bin/env python3
"""Migration Manager - Backwards compatibility shim.

This module re-exports from nima_core.storage.migrations for backwards compatibility.

Old import (still works):
    from nima_core.storage.migration_manager import MigrationManager, Migration

New recommended import:
    from nima_core.storage.migrations import MigrationManager, Migration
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
