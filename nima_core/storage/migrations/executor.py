#!/usr/bin/env python3
"""Migration Executor - Handles execution of SQL migrations with safety checks."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import List

from .definitions import Migration
from .helpers import SchemaHelpers


class MigrationExecutor:
    """Executes migrations with transaction safety and error handling."""

    def __init__(self, db_path: str):
        self.db_path = db_path

    def _get_connection(self) -> sqlite3.Connection:
        """Get database connection with FK enforcement."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.row_factory = sqlite3.Row
        return conn

    def execute_migration(
        self,
        migration: Migration,
        dry_run: bool = False,
    ) -> tuple[bool, int]:
        """
        Execute a single migration.

        Args:
            migration: Migration to execute
            dry_run: If True, don't actually execute

        Returns:
            Tuple of (success, execution_time_ms)
        """
        start_time = datetime.now()

        if dry_run:
            return True, 0

        with self._get_connection() as conn:
            try:
                self._execute_sql_safely(conn, migration.sql)

                execution_time = int(
                    (datetime.now() - start_time).total_seconds() * 1000
                )

                self._record_migration(conn, migration, execution_time, success=True)
                conn.commit()

                return True, execution_time

            except Exception:
                conn.rollback()
                self._record_migration(conn, migration, 0, success=False)
                conn.commit()
                raise

    def _execute_sql_safely(
        self,
        conn: sqlite3.Connection,
        sql: str,
    ) -> None:
        """Execute SQL with safety checks for ALTER TABLE operations."""
        helpers = SchemaHelpers(conn)
        statements = helpers.split_sql_statements(sql)

        for statement in statements:
            alter_info = helpers.is_alter_table_add_column(statement)
            if alter_info:
                table_name, column_name = alter_info
                if not helpers.table_exists(table_name):
                    continue
                if helpers.column_exists(table_name, column_name):
                    continue
            else:
                # Skip CREATE INDEX ON <table> when the table doesn't exist
                idx_table = helpers.get_create_index_table(statement)
                if idx_table and not helpers.table_exists(idx_table):
                    continue

            conn.execute(statement)

    def _record_migration(
        self,
        conn: sqlite3.Connection,
        migration: Migration,
        execution_time_ms: int,
        success: bool,
    ) -> None:
        """Record migration in schema_version table."""
        conn.execute(
            """
            INSERT OR REPLACE INTO schema_version
            (version, name, description, checksum, applied_at, execution_time_ms, success)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                migration.version,
                migration.name,
                migration.description,
                migration.checksum,
                datetime.now().isoformat(),
                execution_time_ms,
                1 if success else 0,
            ),
        )

    def rollback_migration(self, version: int) -> bool:
        """
        Mark a migration as rolled back.

        Note: This only updates the status, not the actual schema.
        Full rollback requires reverse SQL.
        """
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE schema_version SET success = 0 WHERE version = ?",
                (version,),
            )
            conn.commit()
            return True

    def get_applied_migrations(self) -> List[dict]:
        """Get list of successfully applied migrations."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                """
                SELECT version, name, description, checksum, applied_at, execution_time_ms
                FROM schema_version
                WHERE success = 1
                ORDER BY version
                """
            )
            return [dict(row) for row in cursor.fetchall()]

    def is_migration_applied(self, version: int) -> bool:
        """Check if a migration has been successfully applied."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT 1 FROM schema_version WHERE version = ? AND success = 1",
                (version,),
            )
            return cursor.fetchone() is not None

    def get_current_version(self) -> int:
        """Get current database version."""
        with self._get_connection() as conn:
            cursor = conn.execute(
                "SELECT MAX(version) FROM schema_version WHERE success = 1"
            )
            row = cursor.fetchone()
            return row[0] if row[0] else 0
