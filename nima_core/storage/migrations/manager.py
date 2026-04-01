#!/usr/bin/env python3
"""Migration Manager - Legacy migration system for graph.sqlite.

DEPRECATED: This migration system is for the legacy graph.sqlite database.
            It creates tables like entities, edges, relationships that are
            NOT the canonical NIMA 3.2.0 schema.

For NIMA 3.2.0+ unified database (nima.db), use unified_db.py instead.
            The unified_db module creates memory_nodes, memory_edges,
            knowledge_relations, etc. which is the current canonical schema.

This module is kept for backwards compatibility with existing graph.sqlite
            databases but new development should use unified_db._create_schema().

Canonical schema location: nima_core/storage/unified_db.py
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import List

from .definitions import Migration, get_default_migrations
from .executor import MigrationExecutor


class MigrationManager:
    """High-level migration manager with registration and execution."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._migrations: List[Migration] = []
        self._executor = MigrationExecutor(db_path)

    def _get_connection(self) -> sqlite3.Connection:
        """Get database connection with FK enforcement."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.row_factory = sqlite3.Row
        return conn

    def initialize(self) -> None:
        """Create schema_version table if it doesn't exist."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS schema_version (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version INTEGER UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT,
                    checksum TEXT,
                    applied_at TEXT NOT NULL,
                    execution_time_ms INTEGER,
                    success INTEGER NOT NULL DEFAULT 0
                )
            """)
            conn.commit()

    def register_migration(
        self,
        version: int,
        name: str,
        description: str,
        sql: str,
    ) -> None:
        """Register a migration to be applied."""
        migration = Migration(version, name, description, sql)
        self._migrations.append(migration)
        self._migrations.sort(key=lambda m: m.version)

    def run_migrations(self, dry_run: bool = False) -> List[Migration]:
        """Run all pending migrations."""
        current_version = self._executor.get_current_version()
        pending = [m for m in self._migrations if m.version > current_version]

        if not pending:
            print(f"Database up to date (version {current_version})")
            return []

        print(f"Found {len(pending)} pending migration(s)")
        print(f"  Current: {current_version}")
        print(f"  Target: {pending[-1].version}")
        print()

        applied = []

        for migration in pending:
            print(f"Migration {migration.version}: {migration.name}")

            if dry_run:
                print("  [DRY RUN]")
                continue

            try:
                success, elapsed = self._executor.execute_migration(migration)
                if success:
                    print(f"  Applied in {elapsed}ms")
                    applied.append(migration)
                else:
                    print("  Failed")
            except Exception as e:
                print(f"  Error: {e}")
                raise

        if applied:
            print(f"\nApplied {len(applied)} migration(s)")
            print(f"  Now at version {self._executor.get_current_version()}")

        return applied

    def is_migration_applied(self, version: int) -> bool:
        """Check if a specific migration has been applied."""
        return self._executor.is_migration_applied(version)

    def rollback_migration(self, version: int) -> bool:
        """Rollback a specific migration."""
        migration = next((m for m in self._migrations if m.version == version), None)
        if not migration:
            raise ValueError(f"Migration {version} not found")
        if not self.is_migration_applied(version):
            raise ValueError(f"Migration {version} is not applied")

        return self._executor.rollback_migration(version)

    def rollback_to_version(self, target_version: int) -> List[int]:
        """Rollback all migrations down to target version."""
        current = self._executor.get_current_version()
        if target_version >= current:
            return []

        to_rollback = [
            m.version
            for m in self._migrations
            if m.version > target_version and self.is_migration_applied(m.version)
        ]

        rolled_back = []
        for version in sorted(to_rollback, reverse=True):
            try:
                self.rollback_migration(version)
                rolled_back.append(version)
            except Exception as e:
                print(f"Failed to rollback {version}: {e}")
                break

        return rolled_back

    def get_applied_migrations(self) -> List[dict]:
        """Get list of applied migrations."""
        return self._executor.get_applied_migrations()

    def get_current_version(self) -> int:
        """Get current database version."""
        return self._executor.get_current_version()

    def verify_checksum(self, version: int, expected_sql: str) -> bool:
        """Verify migration checksum matches expected value."""
        expected = Migration(version, "", "", expected_sql).checksum

        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT checksum FROM schema_version WHERE version = ? AND success = 1",
                (version,),
            )
            row = cursor.fetchone()
            if not row:
                return False
            return row[0] == expected


def run_all_migrations(db_path: str) -> List[Migration]:
    """Convenience function to run all default migrations."""
    manager = MigrationManager(db_path)
    manager.initialize()

    for migration in get_default_migrations():
        manager.register_migration(
            version=migration.version,
            name=migration.name,
            description=migration.description,
            sql=migration.sql,
        )

    return manager.run_migrations()
