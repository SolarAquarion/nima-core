"""Tests for 002_dedup_entities migration.

Covers:
- Duplicate rows are collapsed; loser rows are quarantined
- occurrence_count / first_seen / last_seen are merged onto winner
- edges.source_id / target_id remapped; self-loops deleted
- knowledge_relations source/target remapped
- memory_entities PK conflict handled (delete conflict first, then UPDATE)
- Orphan check: no dangling FK refs after migration
- Idempotency: running twice returns skipped=True
- dry_run=True rolls back; DB is unchanged
"""
from __future__ import annotations

import importlib.util
import sqlite3
import time
from pathlib import Path


# Load the migration module (numeric prefix requires importlib)
_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "nima_core" / "storage" / "migrations" / "002_dedup_entities.py"
)


def _load_migrate():
    spec = importlib.util.spec_from_file_location("_002_dedup", _MIGRATION_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.migrate


migrate = _load_migrate()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_db(path: str) -> sqlite3.Connection:
    """Create a minimal nima.db schema with the tables the migration needs."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS entities (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            name             TEXT NOT NULL,
            type             TEXT NOT NULL DEFAULT 'Entity',
            workspace_path   TEXT,
            attributes       TEXT,
            extraction_method TEXT,
            occurrence_count INTEGER DEFAULT 1,
            first_seen       INTEGER,
            last_seen        INTEGER
        );

        CREATE TABLE IF NOT EXISTS edges (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id    INTEGER NOT NULL REFERENCES entities(id),
            target_id    INTEGER NOT NULL REFERENCES entities(id),
            relationship TEXT NOT NULL DEFAULT 'RELATED_TO',
            fact         TEXT,
            directed     INTEGER DEFAULT 0,
            ner_source   INTEGER DEFAULT 0,
            UNIQUE(source_id, target_id, relationship)
        );

        CREATE TABLE IF NOT EXISTS knowledge_relations (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            source_entity_id INTEGER NOT NULL REFERENCES entities(id),
            target_entity_id INTEGER NOT NULL REFERENCES entities(id),
            relation         TEXT NOT NULL DEFAULT 'RELATED_TO',
            confidence       REAL,
            memory_id        INTEGER
        );

        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id    INTEGER NOT NULL,
            entity_id    INTEGER NOT NULL REFERENCES entities(id),
            role         TEXT,
            extracted_at INTEGER,
            enriched_at  TEXT,
            PRIMARY KEY (memory_id, entity_id)
        );
    """)
    conn.commit()
    return conn


def _insert_entity(conn, name, etype="Person", ws=None, occ=1, first=None, last=None):
    now = int(time.time())
    cur = conn.execute(
        "INSERT INTO entities(name, type, workspace_path, occurrence_count, first_seen, last_seen) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (name, etype, ws, occ, first or now, last or now),
    )
    conn.commit()
    return cur.lastrowid


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestDedupMigration:

    def test_no_duplicates_no_op(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        _insert_entity(conn, "Alice", "Person")
        _insert_entity(conn, "Bob", "Person")
        conn.close()

        result = migrate(nima_db_path=db)
        losers = result.get("losers", 0)
        assert losers == 0
        conn2 = sqlite3.connect(db)
        assert conn2.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 2
        conn2.close()

    def test_duplicate_collapsed(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        _insert_entity(conn, "Alice", "Person", occ=3, first=1000, last=5000)
        _insert_entity(conn, "alice", "Person", occ=2, first=500,  last=6000)
        conn.close()

        result = migrate(nima_db_path=db)
        assert result["losers"] == 1
        assert result["committed"] is True

        conn2 = sqlite3.connect(db)
        rows = conn2.execute(
            "SELECT id, name, occurrence_count, first_seen, last_seen FROM entities"
        ).fetchall()
        assert len(rows) == 1, f"Expected 1 entity after dedup, got {rows}"
        _, name, occ, first, last = rows[0]
        assert name == "Alice"   # winner keeps its name
        assert occ == 5           # occurrence_count merged
        assert first == 500       # earliest first_seen wins
        assert last == 6000       # latest last_seen wins
        conn2.close()

    def test_edge_remapped(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        winner_id = _insert_entity(conn, "Alice", "Person")
        loser_id  = _insert_entity(conn, "alice", "Person")
        other_id  = _insert_entity(conn, "Bob",   "Person")
        conn.execute(
            "INSERT INTO edges(source_id, target_id, relationship) VALUES (?, ?, 'KNOWS')",
            (loser_id, other_id),
        )
        conn.commit()
        conn.close()

        migrate(nima_db_path=db)

        conn2 = sqlite3.connect(db)
        edge = conn2.execute("SELECT source_id, target_id FROM edges").fetchone()
        assert edge is not None, "Edge should still exist after remap"
        assert edge[0] == winner_id
        assert edge[1] == other_id
        conn2.close()

    def test_self_loop_deleted(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        winner_id = _insert_entity(conn, "Alice", "Person")
        loser_id  = _insert_entity(conn, "alice", "Person")
        # winner→loser becomes winner→winner (self-loop) after remap — must be deleted
        conn.execute(
            "INSERT INTO edges(source_id, target_id, relationship) VALUES (?, ?, 'KNOWS')",
            (winner_id, loser_id),
        )
        conn.commit()
        conn.close()

        migrate(nima_db_path=db)

        conn2 = sqlite3.connect(db)
        assert conn2.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 0
        conn2.close()

    def test_knowledge_relations_remapped(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        winner_id = _insert_entity(conn, "Alice", "Person")
        loser_id  = _insert_entity(conn, "alice", "Person")
        other_id  = _insert_entity(conn, "Bob",   "Person")
        conn.execute(
            "INSERT INTO knowledge_relations(source_entity_id, target_entity_id, relation) "
            "VALUES (?, ?, 'KNOWS')",
            (loser_id, other_id),
        )
        conn.commit()
        conn.close()

        migrate(nima_db_path=db)

        conn2 = sqlite3.connect(db)
        row = conn2.execute("SELECT source_entity_id FROM knowledge_relations").fetchone()
        assert row[0] == winner_id
        conn2.close()

    def test_memory_entities_pk_conflict_resolved(self, tmp_path):
        """PK(memory_id, entity_id) conflict must be resolved before UPDATE."""
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        winner_id = _insert_entity(conn, "Alice", "Person")
        loser_id  = _insert_entity(conn, "alice", "Person")
        # Both winner and loser linked to memory 1 → PK conflict on naive UPDATE
        conn.execute(
            "INSERT INTO memory_entities(memory_id, entity_id, role) VALUES (1, ?, 'subject')",
            (winner_id,),
        )
        conn.execute(
            "INSERT INTO memory_entities(memory_id, entity_id, role) VALUES (1, ?, 'subject')",
            (loser_id,),
        )
        conn.commit()
        conn.close()

        migrate(nima_db_path=db)

        conn2 = sqlite3.connect(db)
        rows = conn2.execute("SELECT memory_id, entity_id FROM memory_entities").fetchall()
        assert len(rows) == 1
        assert rows[0] == (1, winner_id)
        conn2.close()

    def test_no_orphan_refs_after_migration(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        _insert_entity(conn, "Alice", "Person")
        _insert_entity(conn, "alice", "Person")
        conn.close()

        migrate(nima_db_path=db)

        conn2 = sqlite3.connect(db)
        orphan_edges = conn2.execute("""
            SELECT COUNT(1) FROM edges
            WHERE source_id NOT IN (SELECT id FROM entities)
               OR target_id NOT IN (SELECT id FROM entities)
        """).fetchone()[0]
        orphan_krel = conn2.execute("""
            SELECT COUNT(1) FROM knowledge_relations
            WHERE source_entity_id NOT IN (SELECT id FROM entities)
               OR target_entity_id NOT IN (SELECT id FROM entities)
        """).fetchone()[0]
        assert orphan_edges == 0
        assert orphan_krel == 0
        conn2.close()

    def test_idempotent(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        _insert_entity(conn, "Alice", "Person")
        _insert_entity(conn, "alice", "Person")
        conn.close()

        result1 = migrate(nima_db_path=db)
        assert result1["committed"] is True

        result2 = migrate(nima_db_path=db)
        assert result2.get("skipped") is True

        conn2 = sqlite3.connect(db)
        assert conn2.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 1
        conn2.close()

    def test_dry_run_no_commit(self, tmp_path):
        db = str(tmp_path / "nima.db")
        conn = _make_db(db)
        _insert_entity(conn, "Alice", "Person")
        _insert_entity(conn, "alice", "Person")
        conn.close()

        result = migrate(nima_db_path=db, dry_run=True)
        assert result["dry_run"] is True
        assert result["committed"] is False

        # ROLLBACK means 2 rows still present
        conn2 = sqlite3.connect(db)
        assert conn2.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 2
        conn2.close()
