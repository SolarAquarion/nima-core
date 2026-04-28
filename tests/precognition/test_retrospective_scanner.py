import tempfile
import time
import uuid
from pathlib import Path
import pytest
from nima_core.storage.unified_db import get_unified_conn, reset_schema_init_cache
from nima_core.storage.migrations import nima_runner
from nima_core.precognition.storage import FollowUpStore


def _make_db(tmp_path: Path) -> Path:
    reset_schema_init_cache()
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


# ── RetrospectiveScanner tests ────────────────────────────────────────────────

from unittest.mock import patch
from nima_core.precognition.retrospective_scanner import RetrospectiveScanner


def _db_with_memories(tmp_path: Path) -> Path:
    db = _make_db(tmp_path)
    nima_runner.run(str(db))
    now_ms = int(time.time() * 1000)
    conn = get_unified_conn(db)
    conn.execute(
        """INSERT INTO memory_nodes
           (text, timestamp, memory_type, is_ghost, extraction_status, ner_status)
           VALUES ('Working on JWT auth flow with Alex, still debugging the token expiry issue', ?, 'episodic', 0, 'done', 'enriched')""",
        (now_ms - 2 * 86400000,),
    )
    conn.execute(
        """INSERT INTO memory_nodes
           (text, timestamp, memory_type, is_ghost, extraction_status, ner_status)
           VALUES ('Need to follow up on payment webhook PR — no review yet', ?, 'episodic', 0, 'done', 'enriched')""",
        (now_ms - 4 * 86400000,),
    )
    conn.commit()
    conn.close()
    return db


def test_scanner_returns_follow_up_items(tmp_path):
    db = _db_with_memories(tmp_path)
    fake_response = '''[
        {"type": "task", "subject": "JWT auth flow with Alex", "summary": "Token expiry debugging unresolved", "last_seen_days": 2, "urgency": 0.85, "memory_ids": ["m1"]},
        {"type": "task", "subject": "Payment webhook PR", "summary": "No review received", "last_seen_days": 4, "urgency": 0.7, "memory_ids": ["m2"]}
    ]'''
    with patch("nima_core.precognition.retrospective_scanner.llm_complete", return_value=fake_response):
        scanner = RetrospectiveScanner(db_path=db, lookback_days=14, batch_size=40)
        items = scanner.scan()
    assert len(items) == 2
    assert items[0]["subject"] == "JWT auth flow with Alex"
    assert items[0]["urgency"] == pytest.approx(1.0, abs=0.01)  # 0.85 + 0.15 boost for <=3d


def test_scanner_returns_empty_when_no_memories(tmp_path):
    db = _make_db(tmp_path)
    nima_runner.run(str(db))
    scanner = RetrospectiveScanner(db_path=db, lookback_days=14, batch_size=40)
    items = scanner.scan()
    assert items == []


def test_scanner_handles_invalid_llm_json(tmp_path):
    db = _db_with_memories(tmp_path)
    with patch("nima_core.precognition.retrospective_scanner.llm_complete", return_value="not json at all"):
        scanner = RetrospectiveScanner(db_path=db, lookback_days=14, batch_size=40)
        items = scanner.scan()
    assert items == []


from nima_core.precognition.context_generator import get_session_briefing


def test_get_session_briefing_formats_items(tmp_path):
    store = _store(tmp_path)
    now_ms = int(time.time() * 1000)
    store.store_items([
        {
            "id": str(uuid.uuid4()),
            "type": "task",
            "subject": "JWT auth flow with Alex",
            "summary": "Debugging session, unclear if resolved",
            "last_seen_ms": now_ms - 2 * 86400000,
            "urgency": 0.85,
            "memory_ids": [],
            "scanned_at_ms": now_ms,
        },
        {
            "id": str(uuid.uuid4()),
            "type": "project",
            "subject": "Payment webhook PR",
            "summary": "No review received",
            "last_seen_ms": now_ms - 4 * 86400000,
            "urgency": 0.7,
            "memory_ids": [],
            "scanned_at_ms": now_ms,
        },
    ])
    briefing = get_session_briefing(store)
    assert briefing is not None
    assert "JWT auth flow with Alex" in briefing
    assert "Payment webhook PR" in briefing
    assert "🔁" in briefing


def test_get_session_briefing_returns_none_when_empty(tmp_path):
    store = _store(tmp_path)
    assert get_session_briefing(store) is None
