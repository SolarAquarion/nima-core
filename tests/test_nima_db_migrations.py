"""End-to-end: fresh nima.db goes through _create_schema + migrations and is
functional enough for the canonical entity write path.

Three things we actually want to lock in:
  1. A fresh DB created by get_unified_conn() satisfies upsert_entity without
     requiring any migration. (unified_db.py's CREATE and upsert_entity's
     INSERT must agree on columns.)
  2. An old DB that predates created_at/updated_at, after running the nima
     migration runner, also satisfies upsert_entity.
  3. The runner is idempotent and records versions in nima_schema_version.

Skips the legacy graph.sqlite MigrationManager — that's a separate, deprecated
system for a different DB file.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile

import pytest


def _close_reset(conn) -> None:
    from nima_core.storage.unified_db import reset_schema_init_cache

    conn.close()
    reset_schema_init_cache()


def test_fresh_db_upsert_entity_works_without_migrations():
    """_create_schema + upsert_entity must agree on columns out of the box."""
    from nima_core.storage.unified_db import get_unified_conn, upsert_entity

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    try:
        conn = get_unified_conn(path)
        try:
            eid, is_new = upsert_entity(conn, "alice", "Person")
            assert is_new is True
            assert eid > 0
            row = conn.execute(
                "SELECT name, type, created_at, updated_at FROM entities WHERE id = ?",
                (eid,),
            ).fetchone()
            assert row[0] == "alice"
            assert row[1] == "Person"
            assert row[2] is not None and "T" in row[2]
            assert row[3] is not None and "T" in row[3]

            # Second upsert bumps occurrence_count and refreshes updated_at.
            eid2, is_new2 = upsert_entity(conn, "alice", "Person")
            assert is_new2 is False
            assert eid2 == eid
        finally:
            _close_reset(conn)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def _make_legacy_db(path: str) -> None:
    """Build a full-schema DB then strip created_at/updated_at from entities
    so it matches a real pre-2803449 install.

    Does not use ``ALTER TABLE ... DROP COLUMN`` (which requires SQLite >=
    3.35, released March 2021). Instead, rebuild ``entities`` by renaming
    the rich-schema table aside, creating a legacy-shaped one, and
    copying the subset of columns. Works on any SQLite version.
    """
    from nima_core.storage.unified_db import (
        get_unified_conn,
        reset_schema_init_cache,
    )

    conn = get_unified_conn(path)
    conn.close()
    reset_schema_init_cache()

    raw = sqlite3.connect(path)
    raw.executescript(
        """
        ALTER TABLE entities RENAME TO _entities_with_ts;

        CREATE TABLE entities (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            attributes TEXT,
            first_seen INTEGER,
            last_seen INTEGER,
            occurrence_count INTEGER DEFAULT 1,
            workspace_path TEXT
        );

        INSERT INTO entities
            (id, name, type, attributes, first_seen, last_seen,
             occurrence_count, workspace_path)
        SELECT id, name, type, attributes, first_seen, last_seen,
               occurrence_count, workspace_path
        FROM _entities_with_ts;

        DROP TABLE _entities_with_ts;

        INSERT INTO entities (name, type, first_seen, last_seen, occurrence_count)
        VALUES
            ('legacy_sec', 'Concept', 1776493385, 1776493385, 1),
            ('legacy_ms',  'Concept', 1775346824860, 1775346824860, 1),
            ('legacy_null','Concept', NULL, NULL, 1);
        """
    )
    raw.commit()
    raw.close()


def test_legacy_stripped_db_reconciled_by_runner():
    """Simulate a DB created before commit 2803449 (no created_at / updated_at).
    Runner must apply migration 003, and upsert_entity must then succeed."""
    from nima_core.storage.migrations.nima_runner import get_pending, run
    from nima_core.storage.unified_db import (
        get_unified_conn,
        reset_schema_init_cache,
        upsert_entity,
    )

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _make_legacy_db(path)

        pending = get_pending(path)
        pending_versions = {m.version for m in pending}
        assert 3 in pending_versions, "migration 003 should be pending on legacy DB"

        results = run(nima_db_path=path, dry_run=False)
        assert results, "runner should have applied at least one migration"

        # After reconcile, upsert_entity must work through the canonical path.
        reset_schema_init_cache()
        conn = get_unified_conn(path)
        try:
            eid, _ = upsert_entity(conn, "after_migration", "Person")
            row = conn.execute(
                "SELECT created_at, updated_at FROM entities WHERE id = ?", (eid,)
            ).fetchone()
            assert row[0] is not None
            assert row[1] is not None

            # Backfill: each legacy row now has created_at set.
            legacy_rows = conn.execute(
                "SELECT name, created_at FROM entities WHERE name LIKE 'legacy_%'"
            ).fetchall()
            assert len(legacy_rows) == 3
            for name, created_at in legacy_rows:
                assert created_at is not None, f"{name} backfill failed"

            # ms-epoch row should produce a reasonable 2026 timestamp, not 33658.
            ms_row = conn.execute(
                "SELECT created_at FROM entities WHERE name = 'legacy_ms'"
            ).fetchone()
            assert ms_row[0].startswith("20"), (
                f"legacy_ms backfill treated epoch as seconds: {ms_row[0]!r}"
            )
        finally:
            _close_reset(conn)

        # Second run should report up-to-date (idempotent).
        second = run(nima_db_path=path, dry_run=False)
        assert second == [], "runner should be a no-op on fully-migrated DB"

        # Version table recorded everything that ran.
        raw = sqlite3.connect(path)
        versions = {r[0] for r in raw.execute("SELECT version FROM nima_schema_version")}
        raw.close()
        assert 3 in versions, "migration 003 should be recorded"
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_runner_connect_registers_json_changed_fields():
    """The runner's connection helper must register NIMA's custom SQL
    functions before handing the connection to a migration body.

    Reproduces the Atlas hub bug: production installs accumulate triggers
    on ``entities`` (``trg_entity_version_insert``, ``trg_entity_version``)
    that call ``json_changed_fields(...)``. The runner used to open raw
    ``sqlite3.connect`` without registering NIMA's custom functions, so
    ANY migration body that did an INSERT into entities crashed when
    the trigger fired::

        sqlite3.OperationalError: no such function: json_changed_fields

    Lock the contract: ``nima_runner._connect`` must produce a connection
    where ``json_changed_fields`` is callable. If a future refactor drops
    the registration, this test fails immediately rather than masquerading
    as a migration bug on installs that have the triggers.
    """
    from nima_core.storage.migrations.nima_runner import _connect

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        conn = _connect(path)
        try:
            # Calling the function should not raise. We don't care about
            # the exact return value — only that SQLite can resolve it
            # via the connection's create_function registration.
            row = conn.execute(
                "SELECT json_changed_fields(NULL, '{\"a\": 1}')"
            ).fetchone()
            assert row is not None
            # And it should also work in a trigger context — the
            # production failure mode. Build a tiny entities/version
            # pair locally and prove the trigger fires cleanly.
            conn.executescript(
                """
                CREATE TABLE entities (
                    id INTEGER PRIMARY KEY,
                    attributes TEXT,
                    first_seen INTEGER
                );
                CREATE TABLE entity_versions (
                    id INTEGER PRIMARY KEY,
                    entity_id INTEGER,
                    version_number INTEGER,
                    attributes TEXT,
                    changed_fields TEXT,
                    valid_from INTEGER
                );
                CREATE TRIGGER trg_entity_version_insert
                AFTER INSERT ON entities
                BEGIN
                    INSERT INTO entity_versions (
                        entity_id, version_number, attributes,
                        changed_fields, valid_from
                    ) VALUES (
                        NEW.id, 1, NEW.attributes,
                        json_changed_fields(NULL, NEW.attributes),
                        NEW.first_seen
                    );
                END;
                """
            )
            conn.execute(
                "INSERT INTO entities (attributes, first_seen) VALUES (?, ?)",
                ('{"x": 1}', 0),
            )
            count = conn.execute(
                "SELECT COUNT(*) FROM entity_versions"
            ).fetchone()[0]
            assert count == 1, (
                "trigger should have fired and inserted a row "
                "(json_changed_fields registered correctly)"
            )
        finally:
            conn.close()
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_runner_dry_run_does_not_record():
    """Dry run must not pollute nima_schema_version."""
    from nima_core.storage.migrations.nima_runner import get_pending, run

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _make_legacy_db(path)

        before = len(get_pending(path))
        run(nima_db_path=path, dry_run=True)
        after = len(get_pending(path))
        assert before == after, "dry run must leave pending set unchanged"
    finally:
        if os.path.exists(path):
            os.unlink(path)
