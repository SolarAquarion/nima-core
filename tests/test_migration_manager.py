#!/usr/bin/env python3
"""Migration Manager Test Suite - LEGACY SCHEMA

Tests for the legacy graph.sqlite migration system.

IMPORTANT: These tests validate the OLD graph.sqlite schema (entities, edges,
relationships). This is NOT the canonical NIMA 3.2.0 schema.

For the current canonical schema tests, see test_unified_db.py which tests:
    - memory_nodes (not entities)
    - memory_edges (not edges)
    - knowledge_relations
    - etc.

These tests are kept for backwards compatibility with existing graph.sqlite
installations but new development should use unified_db.py.

Tests:
- Fresh install path
- Upgrade path (partial migrations)
- Partial failure scenarios
- Rerun scenarios
- Rollback support
"""

import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Generator

import pytest

from nima_core.storage.migration_manager import (
    Migration,
    MigrationManager,
    get_default_migrations,
    run_all_migrations,
)


@pytest.fixture
def temp_db() -> Generator[str, None, None]:
    """Create temporary database for testing."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    yield path
    os.unlink(path)


@pytest.fixture
def migration_manager(temp_db: str) -> MigrationManager:
    """Create initialized migration manager with default migrations registered."""
    mm = MigrationManager(temp_db)
    mm.initialize()
    for m in get_default_migrations():
        mm.register_migration(m.version, m.name, m.description, m.sql)
    return mm


class TestFreshInstall:
    """Tests for fresh database installation."""

    def test_fresh_install_applies_all_migrations(self, migration_manager):
        """Fresh database should apply all migrations from v0 to latest."""
        migrations = get_default_migrations()
        applied = migration_manager.run_migrations()

        assert len(applied) == len(migrations)
        assert migration_manager.get_current_version() == migrations[-1].version

    def test_fresh_install_schema_version_table_exists(self, migration_manager):
        """schema_version table should exist after initialization."""
        applied = migration_manager.run_migrations()

        with migration_manager._get_connection() as conn:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
            )
            assert cursor.fetchone() is not None

    def test_fresh_install_entities_table_exists(self, migration_manager):
        """entities table should exist after migrations."""
        migration_manager.run_migrations()

        with migration_manager._get_connection() as conn:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='entities'"
            )
            assert cursor.fetchone() is not None

    def test_fresh_install_edges_table_exists(self, migration_manager):
        """edges table should exist after migrations (v7 renames relationships)."""
        migration_manager.run_migrations()

        with migration_manager._get_connection() as conn:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='edges'"
            )
            assert cursor.fetchone() is not None

            # Old table should be gone
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='relationships'"
            )
            assert cursor.fetchone() is None

    def test_fresh_install_memory_entities_table_exists(self, migration_manager):
        """memory_entities table should exist after migrations."""
        migration_manager.run_migrations()

        with migration_manager._get_connection() as conn:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='memory_entities'"
            )
            assert cursor.fetchone() is not None

    def test_fresh_install_has_all_versioned_migrations(self, migration_manager):
        """All versioned migrations should be recorded."""
        migration_manager.run_migrations()
        applied = migration_manager.get_applied_migrations()

        versions = [m["version"] for m in applied]
        assert 1 in versions  # initial_schema
        assert 2 in versions  # add_composite_indexes
        assert 3 in versions  # add_query_limits
        assert 4 in versions  # add_entity_mentions
        assert 5 in versions  # add_relationship_metadata
        assert 6 in versions  # create_memory_entities_table
        assert 7 in versions  # rename_relationships_to_edges
        assert 8 in versions  # ner_extractor_schema
        assert 9 in versions  # embedding_dim_768
        assert 10 in versions  # unify_hebbian_edges_schema
        assert 11 in versions  # somni_uncertainty_columns


class TestUpgradePath:
    """Tests for upgrading existing databases."""

    def test_upgrade_from_v3_applies_remaining(self, temp_db):
        """Database at v3 should apply v4-v11."""
        # Create actual schema for v3 (simulate v1-v3 being applied)
        conn = sqlite3.connect(temp_db)
        # Create entities table from v1
        conn.execute("""
            CREATE TABLE entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                properties_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(name, type)
            )
        """)
        # Create relationships table from v1 (will be renamed to edges in v7)
        conn.execute("""
            CREATE TABLE relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                properties_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(source_id) REFERENCES entities(id) ON DELETE CASCADE,
                FOREIGN KEY(target_id) REFERENCES entities(id) ON DELETE CASCADE
            )
        """)
        # Create memory_nodes table (needed for v9-v11 ALTER TABLE)
        conn.execute("""
            CREATE TABLE memory_nodes (
                id INTEGER PRIMARY KEY,
                timestamp INTEGER,
                layer TEXT,
                text TEXT
            )
        """)
        # Create schema_version table
        conn.execute("""
            CREATE TABLE schema_version (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version INTEGER UNIQUE NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                checksum TEXT,
                applied_at TEXT NOT NULL,
                execution_time_ms INTEGER,
                success BOOLEAN NOT NULL DEFAULT 1
            )
        """)

        # Record v1, v2, v3 as applied
        for v in [1, 2, 3]:
            conn.execute(
                "INSERT INTO schema_version (version, name, applied_at, success) VALUES (?, ?, datetime('now'), 1)",
                (v, f"test_migration_{v}"),
            )
        conn.commit()
        conn.close()

        mm = MigrationManager(temp_db)
        for m in get_default_migrations():
            mm.register_migration(m.version, m.name, m.description, m.sql)
        applied = mm.run_migrations()

        applied_versions = [m.version for m in applied]
        assert 4 in applied_versions
        assert 5 in applied_versions
        assert 6 in applied_versions
        assert 7 in applied_versions
        assert 8 in applied_versions
        assert 9 in applied_versions
        assert 10 in applied_versions
        assert 11 in applied_versions
        assert mm.get_current_version() == 11

    def test_upgrade_no_duplicate_migrations(self, migration_manager):
        """Running migrations twice should be idempotent."""
        migration_manager.run_migrations()
        first_version = migration_manager.get_current_version()

        second_applied = migration_manager.run_migrations()
        second_version = migration_manager.get_current_version()

        assert len(second_applied) == 0
        assert first_version == second_version

    def test_upgrade_preserves_existing_data(self, temp_db):
        """Upgrades should preserve existing data."""
        # Create v1 schema manually with data
        conn = sqlite3.connect(temp_db)
        conn.execute("""
            CREATE TABLE entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                properties_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(name, type)
            )
        """)
        conn.execute(
            "INSERT INTO entities (name, type, created_at, updated_at) VALUES (?, ?, datetime('now'), datetime('now'))",
            ("test_entity", "test_type"),
        )
        conn.commit()
        conn.close()

        # Run migrations
        mm = MigrationManager(temp_db)
        mm.initialize()
        mm.run_migrations()

        # Verify data preserved
        with mm._get_connection() as conn:
            cursor = conn.execute("SELECT name FROM entities")
            row = cursor.fetchone()
            assert row["name"] == "test_entity"


class TestPartialFailure:
    """Tests for handling partial migration failures."""

    def test_failed_migration_recorded_as_failed(self, temp_db):
        """Failed migrations should be recorded with success=0."""
        mm = MigrationManager(temp_db)
        mm.initialize()

        # Register a migration that will fail
        mm.register_migration(
            version=999,
            name="failing_migration",
            description="This will fail",
            sql="INVALID SQL THAT WILL FAIL;",
        )

        with pytest.raises(Exception):
            mm.run_migrations()

        # Check it was recorded as failed
        with mm._get_connection() as conn:
            cursor = conn.execute(
                "SELECT success FROM schema_version WHERE version = 999"
            )
            row = cursor.fetchone()
            assert row["success"] == 0

    def test_failed_migration_blocks_subsequent(self, temp_db):
        """A failed migration should block subsequent migrations."""
        mm = MigrationManager(temp_db)
        mm.initialize()

        # Register migrations
        mm.register_migration(
            version=10,
            name="good_migration",
            description="This works",
            sql="CREATE TABLE test1 (id INTEGER);",
        )
        mm.register_migration(
            version=11,
            name="failing_migration",
            description="This fails",
            sql="INVALID SQL;",
        )
        mm.register_migration(
            version=12,
            name="skipped_migration",
            description="This should be skipped",
            sql="CREATE TABLE test2 (id INTEGER);",
        )

        with pytest.raises(Exception):
            mm.run_migrations()

        # v10 should be applied
        assert mm.is_migration_applied(10)
        # v11 should be marked failed
        with mm._get_connection() as conn:
            cursor = conn.execute(
                "SELECT success FROM schema_version WHERE version = 11"
            )
            row = cursor.fetchone()
            assert row["success"] == 0

    def test_rerun_after_failure_applies_remaining(self, temp_db):
        """Rerunning after fixing failure should apply remaining migrations."""
        mm = MigrationManager(temp_db)
        mm.initialize()

        # Register migrations that will fail then succeed
        mm.register_migration(
            version=20,
            name="step1",
            description="First step",
            sql="CREATE TABLE step1 (id INTEGER);",
        )
        mm.register_migration(
            version=21,
            name="failing_step",
            description="This will fail then be fixed",
            sql="INVALID SQL;",
        )

        # First run - fails
        with pytest.raises(Exception):
            mm.run_migrations()

        # Fix the migration by removing old one and registering fixed version
        mm._migrations = [m for m in mm._migrations if m.version != 21]
        # Also need to clear the failed migration from schema_version
        with mm._get_connection() as conn:
            conn.execute("DELETE FROM schema_version WHERE version = 21")
            conn.commit()
        mm.register_migration(
            version=21,
            name="fixed_step",
            description="Now fixed",
            sql="CREATE TABLE step2 (id INTEGER);",
        )

        # Rerun - should succeed
        applied = mm.run_migrations()
        applied_versions = [m.version for m in applied]

        # Should apply v20 (if not already) and v21
        assert 20 in applied_versions or mm.is_migration_applied(20)
        assert 21 in applied_versions


class TestRerunScenarios:
    """Tests for rerunning migrations."""

    def test_rerun_idempotent(self, migration_manager):
        """Multiple runs should be idempotent."""
        migration_manager.run_migrations()
        first_count = len(migration_manager.get_applied_migrations())

        migration_manager.run_migrations()
        migration_manager.run_migrations()
        second_count = len(migration_manager.get_applied_migrations())

        assert first_count == second_count

    def test_rerun_no_data_corruption(self, migration_manager):
        """Reruns should not corrupt data."""
        migration_manager.run_migrations()

        # Add test data
        with migration_manager._get_connection() as conn:
            conn.execute(
                "INSERT INTO entities (name, type, mention_count, created_at, updated_at) VALUES (?, ?, ?, datetime('now'), datetime('now'))",
                ("test", "person", 1),
            )
            conn.commit()

        # Rerun migrations
        migration_manager.run_migrations()
        migration_manager.run_migrations()

        # Verify data still exists
        with migration_manager._get_connection() as conn:
            cursor = conn.execute("SELECT name FROM entities WHERE name = 'test'")
            row = cursor.fetchone()
            assert row["name"] == "test"


class TestChecksumVerification:
    """Tests for migration checksum verification."""

    def test_checksum_recorded_on_apply(self, migration_manager):
        """Checksum should be recorded when migration is applied."""
        migration_manager.run_migrations()

        with migration_manager._get_connection() as conn:
            cursor = conn.execute(
                "SELECT checksum FROM schema_version WHERE version = 1"
            )
            row = cursor.fetchone()
            assert row["checksum"] is not None
            assert len(row["checksum"]) == 16

    def test_verify_checksum_detects_tampering(self, migration_manager):
        """Checksum verification should detect tampered migrations."""
        migration_manager.run_migrations()

        # Verify original checksum
        original = get_default_migrations()[0].sql
        assert migration_manager.verify_checksum(1, original)

        # Should fail with tampered SQL
        tampered = original + " -- tampered"
        assert not migration_manager.verify_checksum(1, tampered)


class TestVersionGap:
    """Tests for version gap filling (v4-v7)."""

    def test_no_version_gap_in_fresh_install(self, migration_manager):
        """Fresh install should have no version gaps."""
        migration_manager.run_migrations()
        applied = migration_manager.get_applied_migrations()

        versions = sorted([m["version"] for m in applied])

        # Should be contiguous
        for i, v in enumerate(versions[:-1]):
            assert versions[i + 1] == v + 1, f"Gap between {v} and {versions[i + 1]}"

    def test_all_versions_present(self, migration_manager):
        """All expected versions should be present."""
        migration_manager.run_migrations()
        applied = migration_manager.get_applied_migrations()

        versions = {m["version"] for m in applied}

        assert versions == {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11}


class TestRollbackSupport:
    """Tests for migration rollback functionality."""

    def test_rollback_single_migration(self, migration_manager):
        """Should be able to rollback a single migration."""
        migration_manager.run_migrations()

        assert migration_manager.is_migration_applied(11)

        migration_manager.rollback_migration(11)

        assert not migration_manager.is_migration_applied(11)

    def test_rollback_to_version(self, migration_manager):
        """Should rollback all migrations down to target version."""
        migration_manager.run_migrations()
        assert migration_manager.get_current_version() == 11

        rolled_back = migration_manager.rollback_to_version(8)

        assert 9 in rolled_back
        assert 10 in rolled_back
        assert 11 in rolled_back
        assert migration_manager.get_current_version() == 8

    def test_rollback_nonexistent_migration_fails(self, migration_manager):
        """Rolling back nonexistent migration should raise error."""
        migration_manager.run_migrations()

        with pytest.raises(ValueError):
            migration_manager.rollback_migration(999)

    def test_rollback_unapplied_migration_fails(self, migration_manager):
        """Rolling back unapplied migration should raise error."""
        migration_manager.run_migrations()

        # Mark v11 as failed
        with migration_manager._get_connection() as conn:
            conn.execute("UPDATE schema_version SET success = 0 WHERE version = 11")
            conn.commit()

        with pytest.raises(ValueError):
            migration_manager.rollback_migration(11)


class TestEdgeCases:
    """Tests for edge cases and corner cases."""

    def test_empty_migration_list(self, temp_db):
        """Empty migration list should be handled gracefully."""
        mm = MigrationManager(temp_db)
        mm.initialize()
        # Don't register any migrations

        applied = mm.run_migrations()
        assert len(applied) == 0
        assert mm.get_current_version() == 0

    def test_concurrent_initialization(self, temp_db):
        """Concurrent initialization should be safe."""
        # Simulate concurrent access
        mm1 = MigrationManager(temp_db)
        mm2 = MigrationManager(temp_db)

        # Both try to initialize
        mm1.initialize()
        mm2.initialize()  # Should not fail

        # Both should see initialized state
        assert mm1.get_current_version() == 0
        assert mm2.get_current_version() == 0

    def test_migration_with_special_characters(self, temp_db):
        """Migrations with special characters should work."""
        mm = MigrationManager(temp_db)
        mm.initialize()
        mm.register_migration(
            version=100,
            name="special_chars",
            description="Test with special chars: 'quotes' and \"double quotes\"",
            sql="CREATE TABLE special_test (id INTEGER, text TEXT);",
        )

        applied = mm.run_migrations()
        assert len(applied) == 1
        assert applied[0].version == 100


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
