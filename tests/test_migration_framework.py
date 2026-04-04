"""AC-4: MigrationManager tracks schema versions."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import pytest


def test_migration_manager_creates_schema_version_table():
    """MigrationManager.initialize() must create the schema_version table."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.migration_manager import MigrationManager

        mm = MigrationManager(tmp_path)
        mm.initialize()

        conn = sqlite3.connect(tmp_path)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "schema_version" in tables, "schema_version table not created"
        conn.close()
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_run_migrations_records_versions():
    """Running migrations should populate schema_version with entries."""
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.storage.migration_manager import MigrationManager, Migration

        mm = MigrationManager(tmp_path)
        mm.initialize()

        # Register a simple test migration
        mm.register_migration(
            version=1,
            name="test_migration",
            description="A test migration",
            sql="CREATE TABLE IF NOT EXISTS test_table (id INTEGER PRIMARY KEY);",
        )
        applied = mm.run_migrations()

        assert len(applied) == 1, f"Expected 1 applied migration, got {len(applied)}"

        conn = sqlite3.connect(tmp_path)
        rows = conn.execute(
            "SELECT version FROM schema_version WHERE success = 1"
        ).fetchall()
        versions = {row[0] for row in rows}
        conn.close()

        assert 1 in versions, "Migration version 1 not recorded in schema_version"
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def test_migration_v9_adds_embedding_dim_column():
    """Migration v9 SQL should add embedding_dim column to memory_nodes."""
    from nima_core.storage.migration_manager import get_default_migrations

    migrations = get_default_migrations()
    v9 = [m for m in migrations if m.version == 9]
    assert len(v9) == 1, "Migration v9 not found"

    sql = v9[0].sql
    assert "embedding_dim" in sql, "Migration v9 does not reference embedding_dim"
    assert "memory_nodes" in sql, "Migration v9 does not reference memory_nodes"
