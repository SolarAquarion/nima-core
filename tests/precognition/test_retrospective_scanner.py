import tempfile
from pathlib import Path
import pytest
from nima_core.storage.unified_db import get_unified_conn
from nima_core.storage.migrations import nima_runner


def _make_db(tmp_path: Path) -> Path:
    db = tmp_path / "nima.db"
    conn = get_unified_conn(db)
    conn.close()
    return db


def test_migration_008_creates_table(tmp_path):
    db = _make_db(tmp_path)
    nima_runner.run(str(db))
    conn = get_unified_conn(db)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(follow_up_items)").fetchall()}
    conn.close()
    assert cols >= {"id", "type", "subject", "summary", "last_seen_ms", "urgency",
                    "memory_ids", "scanned_at_ms", "dismissed"}


def test_migration_008_is_idempotent(tmp_path):
    db = _make_db(tmp_path)
    nima_runner.run(str(db))
    nima_runner.run(str(db))  # second run must not raise
