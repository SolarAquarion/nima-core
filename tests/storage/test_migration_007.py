"""Tests for migration 007: merge memory_graph.db into nima.db."""
from __future__ import annotations

import importlib
import json
import sqlite3
from pathlib import Path

import pytest


def _load_007():
    return importlib.import_module("nima_core.storage.migrations.007_merge_memory_graph")


# Import the migration module at collection time so nima_core.config._load_nima_dotenv()
# runs before any test fixture, allowing the autouse fixture to cleanly delete the env var.
_load_007()


@pytest.fixture(autouse=True)
def _clear_graph_env(monkeypatch):
    """Remove NIMA_MEMORY_GRAPH_PATH so nima_core dotenv defaults don't leak.

    The migration module is imported at module level (see _load_007() call below
    the helpers), which triggers nima_core.config._load_nima_dotenv() exactly once.
    After that, the env var is set. This fixture deletes it before each test so
    _resolve_source() falls back to the nima_db_path-relative default.
    test_env_var_overrides_source_path uses monkeypatch.setenv to set a custom
    path after this fixture runs — that works because setenv happens in test body.
    """
    monkeypatch.delenv("NIMA_MEMORY_GRAPH_PATH", raising=False)


def _make_nima_db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY, name TEXT, type TEXT, workspace_path TEXT
        );
        CREATE TABLE IF NOT EXISTS edges (
            id INTEGER PRIMARY KEY, source_id INTEGER, target_id INTEGER, relationship TEXT
        );
        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id INTEGER, entity_id INTEGER,
            PRIMARY KEY (memory_id, entity_id)
        );
        CREATE TABLE IF NOT EXISTS ner_extraction_log (
            id INTEGER PRIMARY KEY, memory_id INTEGER, timestamp TEXT
        );
    """)
    conn.commit()
    conn.close()


def _make_memory_graph_db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY, name TEXT, type TEXT, workspace_path TEXT
        );
        CREATE TABLE IF NOT EXISTS edges (
            id INTEGER PRIMARY KEY, source_id INTEGER, target_id INTEGER, relationship TEXT
        );
        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id INTEGER, entity_id INTEGER,
            PRIMARY KEY (memory_id, entity_id)
        );
        CREATE TABLE IF NOT EXISTS ner_extraction_log (
            id INTEGER PRIMARY KEY, memory_id INTEGER, timestamp TEXT
        );
        INSERT INTO entities VALUES (99, 'david', 'Person', NULL);
        INSERT INTO edges VALUES (99, 99, 99, 'self');
        INSERT INTO memory_entities VALUES (999, 99);
        INSERT INTO ner_extraction_log VALUES (99, 999, '2026-01-01T00:00:00');
    """)
    conn.commit()
    conn.close()


def test_happy_path_merges_rows(tmp_path):
    nima_path = tmp_path / "nima.db"
    graph_path = tmp_path / "memory_graph.db"
    _make_nima_db(str(nima_path))
    _make_memory_graph_db(str(graph_path))

    m = _load_007()
    result = m.run(str(nima_path))

    assert result["merged"] is True

    retired = tmp_path / "memory_graph.db.retired"
    assert retired.exists()
    assert not graph_path.exists()

    conn = sqlite3.connect(str(nima_path))
    row = conn.execute("SELECT name FROM entities WHERE id=99").fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "david"

    audit_file = tmp_path / "memory_graph.db.retired.json"
    assert audit_file.exists(), "audit JSON file must be written alongside .retired"
    audit_data = json.loads(audit_file.read_text())
    assert audit_data["outcome"] == "success"
    assert "merged_at" in audit_data
    assert audit_data["rows_merged"]["entities"] == 1
    assert audit_data["rows_merged"]["edges"] == 1
    assert audit_data["rows_merged"]["memory_entities"] == 1
    assert audit_data["rows_merged"]["ner_extraction_log"] == 1


def test_skips_when_no_source(tmp_path):
    nima_path = tmp_path / "nima.db"
    _make_nima_db(str(nima_path))

    m = _load_007()
    result = m.run(str(nima_path))

    assert result["skipped"] == "no_source_file"


def test_skips_when_retired_exists(tmp_path):
    nima_path = tmp_path / "nima.db"
    graph_path = tmp_path / "memory_graph.db"
    retired = tmp_path / "memory_graph.db.retired"
    _make_nima_db(str(nima_path))
    _make_memory_graph_db(str(graph_path))
    retired.write_text("sentinel")

    m = _load_007()
    result = m.run(str(nima_path))

    assert result["skipped"] == "already_migrated"


def test_non_fatal_on_corrupt_source(tmp_path):
    nima_path = tmp_path / "nima.db"
    graph_path = tmp_path / "memory_graph.db"
    _make_nima_db(str(nima_path))
    graph_path.write_bytes(b"not sqlite")

    m = _load_007()
    result = m.run(str(nima_path))

    assert result["skipped"] == "corrupt_source"
    assert graph_path.exists()


def test_idempotent_on_duplicate_rows(tmp_path):
    nima_path = tmp_path / "nima.db"
    graph_path = tmp_path / "memory_graph.db"
    _make_nima_db(str(nima_path))
    _make_memory_graph_db(str(graph_path))

    # Pre-insert entity id=99 in nima.db
    conn = sqlite3.connect(str(nima_path))
    conn.execute("INSERT INTO entities VALUES (99, 'david', 'Person', NULL)")
    conn.commit()
    conn.close()

    m = _load_007()
    result = m.run(str(nima_path))

    assert result["merged"] is True

    conn = sqlite3.connect(str(nima_path))
    count = conn.execute("SELECT COUNT(*) FROM entities WHERE id=99").fetchone()[0]
    conn.close()
    assert count == 1


def test_dry_run_does_not_rename(tmp_path):
    nima_path = tmp_path / "nima.db"
    graph_path = tmp_path / "memory_graph.db"
    _make_nima_db(str(nima_path))
    _make_memory_graph_db(str(graph_path))

    m = _load_007()
    result = m.run(str(nima_path), dry_run=True)

    assert result.get("dry_run") is True
    assert graph_path.exists()
    retired = tmp_path / "memory_graph.db.retired"
    assert not retired.exists()


def test_env_var_overrides_source_path(tmp_path, monkeypatch):
    nima_path = tmp_path / "nima.db"
    custom_dir = tmp_path / "custom"
    custom_dir.mkdir()
    custom_graph = custom_dir / "memory_graph.db"
    _make_nima_db(str(nima_path))
    _make_memory_graph_db(str(custom_graph))

    monkeypatch.setenv("NIMA_MEMORY_GRAPH_PATH", str(custom_graph))

    m = _load_007()
    result = m.run(str(nima_path))

    assert result["merged"] is True
    retired = custom_dir / "memory_graph.db.retired"
    assert retired.exists()
    assert not custom_graph.exists()


def test_memory_graph_module_is_deleted():
    """MemoryGraph must not be importable after consolidation."""
    import importlib
    with pytest.raises((ImportError, ModuleNotFoundError)):
        importlib.import_module("nima_core.storage.memory_graph")


def test_graph_repository_still_importable():
    """GraphRepository is the replacement — must remain importable."""
    from nima_core.storage import GraphRepository
    assert GraphRepository is not None
