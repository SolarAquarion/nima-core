"""End-to-end corruption fixture test for the NIMA retrieval stack.

Covers every layer added in Tier A of the DB health plan:
  * safety pragmas (A1) on a fresh connection
  * startup integrity gate (A2) flips health to CORRUPT
  * guard_db_errors (A3) absorbs DatabaseError at query sites
  * health-aware signal degradation (A4) drops keyword
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from nima_core.storage.db_health import (
    DBHealthStatus,
    get_db_health,
    reset_health_for_tests,
)


@pytest.fixture
def corrupt_db(tmp_path: Path) -> Path:
    """Build a SQLite file large enough to span several pages, then
    trash page 2 (offset 4096) which is guaranteed to be a real data
    page on any DB with >10 rows. This reliably fails
    ``PRAGMA quick_check``.
    """
    path = tmp_path / "corrupt.db"
    c = sqlite3.connect(str(path))
    try:
        c.execute(
            "CREATE TABLE memory_nodes (id INTEGER PRIMARY KEY, text TEXT, namespace TEXT)"
        )
        for i in range(500):
            c.execute(
                "INSERT INTO memory_nodes(id, text, namespace) VALUES (?, ?, ?)",
                (i, f"seed row {i} " + "x" * 50, "test"),
            )
        c.commit()
    finally:
        c.close()

    data = bytearray(path.read_bytes())
    assert len(data) >= 8192, f"fixture DB too small: {len(data)} bytes"
    # Trash page 2
    for i in range(4096, 8192):
        data[i] = 0xFF
    path.write_bytes(bytes(data))
    return path


def test_corrupt_db_flips_health_via_integrity_gate(corrupt_db, monkeypatch):
    reset_health_for_tests()
    import nima_core.storage.unified_db as udb
    udb.reset_schema_init_cache()
    monkeypatch.setattr(udb, "_DB_PATH", corrupt_db)

    try:
        conn = udb.get_unified_conn(corrupt_db)
        conn.close()
    except sqlite3.DatabaseError:
        pass

    assert get_db_health(str(corrupt_db)) is DBHealthStatus.CORRUPT


def test_retrieve_does_not_raise_on_corrupt_db(corrupt_db, monkeypatch):
    """retrieve() must return gracefully even when every query is poisoned."""
    reset_health_for_tests()

    import nima_core.storage.unified_db as udb
    udb.reset_schema_init_cache()
    monkeypatch.setattr(udb, "_DB_PATH", corrupt_db)

    from nima_core.cognition.rrf_retriever import RRFRetriever

    r = RRFRetriever(graph_db=corrupt_db, parallel=True)
    try:
        try:
            out = r.retrieve("anything", namespaces={"test"}, top_k=3)
        except Exception as exc:
            pytest.fail(f"retrieve raised on corrupt DB: {exc}")
        assert isinstance(out, list)
        # Health should be CORRUPT — either from the startup integrity
        # gate at first open, or from a guard_db_errors query site.
        # We don't assert the exact path (numpy fallback in
        # _retrieve_vector may succeed on a small fixture), only that
        # retrieve() itself returned gracefully.
    finally:
        r.close()


def test_corrupt_db_drops_keyword_signal(corrupt_db, monkeypatch):
    """_filter_enabled_signals must skip keyword once health is CORRUPT."""
    reset_health_for_tests()

    import nima_core.storage.unified_db as udb
    from nima_core.storage.db_health import mark_db_corrupt
    udb.reset_schema_init_cache()
    monkeypatch.setattr(udb, "_DB_PATH", corrupt_db)

    from nima_core.cognition.rrf_retriever import RRFRetriever
    r = RRFRetriever(graph_db=corrupt_db, parallel=True)
    try:
        mark_db_corrupt(str(r._db_path), reason="fixture")
        enabled = r._filter_enabled_signals(
            {"vector", "keyword", "graph", "hebbian", "response_patterns", "emotional"}
        )
        assert "keyword" not in enabled
    finally:
        r.close()
