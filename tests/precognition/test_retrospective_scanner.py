import tempfile
import time
import uuid
from pathlib import Path
import pytest
from nima_core.storage.unified_db import get_unified_conn
from nima_core.storage.migrations import nima_runner
from nima_core.precognition.storage import FollowUpStore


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


def _store(tmp_path: Path) -> FollowUpStore:
    db = _make_db(tmp_path)
    nima_runner.run(str(db))
    return FollowUpStore(db)


def test_follow_up_store_store_and_query(tmp_path):
    store = _store(tmp_path)
    item = {
        "id": str(uuid.uuid4()),
        "type": "task",
        "subject": "JWT auth flow",
        "summary": "Debugging session, unclear if resolved",
        "last_seen_ms": int(time.time() * 1000) - (2 * 86400 * 1000),
        "urgency": 0.85,
        "memory_ids": ["abc", "def"],
        "scanned_at_ms": int(time.time() * 1000),
    }
    store.store_items([item])
    results = store.query_active(max_age_days=14, limit=5)
    assert len(results) == 1
    assert results[0]["subject"] == "JWT auth flow"


def test_follow_up_store_dedup_same_subject_within_24h(tmp_path):
    store = _store(tmp_path)
    now_ms = int(time.time() * 1000)
    item = {
        "id": str(uuid.uuid4()),
        "type": "task",
        "subject": "same subject",
        "summary": "first summary",
        "last_seen_ms": now_ms,
        "urgency": 0.7,
        "memory_ids": [],
        "scanned_at_ms": now_ms,
    }
    store.store_items([item])
    item2 = {**item, "id": str(uuid.uuid4()), "summary": "duplicate"}
    store.store_items([item2])
    results = store.query_active(max_age_days=14, limit=5)
    assert len(results) == 1
    assert results[0]["summary"] == "first summary"


def test_follow_up_store_dismiss(tmp_path):
    store = _store(tmp_path)
    now_ms = int(time.time() * 1000)
    item_id = str(uuid.uuid4())
    store.store_items([{
        "id": item_id,
        "type": "issue",
        "subject": "flaky test",
        "summary": "suite-order failure",
        "last_seen_ms": now_ms,
        "urgency": 0.6,
        "memory_ids": [],
        "scanned_at_ms": now_ms,
    }])
    result = store.dismiss(item_id)
    assert result is True
    results = store.query_active(max_age_days=14, limit=5)
    assert len(results) == 0


def test_follow_up_store_excludes_old_items(tmp_path):
    store = _store(tmp_path)
    old_ms = int(time.time() * 1000) - (15 * 86400 * 1000)  # 15 days ago
    store.store_items([{
        "id": str(uuid.uuid4()),
        "type": "task",
        "subject": "ancient task",
        "summary": "too old",
        "last_seen_ms": old_ms,
        "urgency": 0.9,
        "memory_ids": [],
        "scanned_at_ms": int(time.time() * 1000),
    }])
    results = store.query_active(max_age_days=14, limit=5)
    assert len(results) == 0
