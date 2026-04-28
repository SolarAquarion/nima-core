# Precognition Retrospective Scanner — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the statistical pattern miners with a semantic retrospective scanner that reads recent memories and surfaces unresolved tasks, people threads, and open issues as a brief proactive message at session start.

**Architecture:** `RetrospectiveScanner` queries `memory_nodes` for the last 14 days (recency-weighted), batches memories into LLM calls with a structured prompt, stores extracted `FollowUpItem`s in a new `follow_up_items` table in `nima.db`, and `get_session_briefing()` formats the top 5 by urgency into a bullet list shown at session start.

**Tech Stack:** Python 3.11, SQLite via `open_nima_db`/`get_unified_conn` (sqlean), `llm_complete` from `nima_core.llm_client`, pytest, existing `CircuitBreaker`.

---

## File Map

| Action | Path | Responsibility |
|--------|------|----------------|
| Create | `nima_core/storage/migrations/008_follow_up_items.py` | Migration: create follow_up_items table |
| Modify | `nima_core/storage/migrations/nima_runner.py` | Register migration 008 |
| Create | `nima_core/precognition/retrospective_scanner.py` | Query memories + LLM extraction + dedup |
| Modify | `nima_core/precognition/storage.py` | Add FollowUpStore class (store/query/dismiss) |
| Modify | `nima_core/precognition/context_generator.py` | Add get_session_briefing() |
| Modify | `nima_core/precognition/engine.py` | Gut: wire RetrospectiveScanner + FollowUpStore |
| Modify | `nima_core/precognition/__init__.py` | Update exports |
| Modify | `nima_core/precognition/__main__.py` | Update CLI commands |
| Modify | `nima_core/cognition/precog_actions.py` | Simplify prepare() |
| Delete | `nima_core/precognition/miner.py` | Gone |
| Delete | `nima_core/precognition/predictor.py` | Gone |
| Delete | `nima_core/precognition/scoring.py` | Gone |
| Delete | `nima_core/precognition/miners/` (all files) | Gone |
| Create | `tests/precognition/test_retrospective_scanner.py` | Tests for scanner + store + briefing |

---

## Task 1: Migration 008 — follow_up_items table

**Files:**
- Create: `nima_core/storage/migrations/008_follow_up_items.py`
- Modify: `nima_core/storage/migrations/nima_runner.py`

- [ ] **Step 1: Write the failing test**

Create `tests/precognition/test_retrospective_scanner.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py::test_migration_008_creates_table -v --tb=short
```
Expected: FAIL — `follow_up_items` table does not exist yet.

- [ ] **Step 3: Create the migration file**

Create `nima_core/storage/migrations/008_follow_up_items.py`:

```python
"""Migration 008: add follow_up_items table for retrospective scanner.

Idempotent — skips if table already exists.

Usage:
    python -m nima_core.storage.migrations.008_follow_up_items [--dry-run]
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional

from .nima_runner import nima_migration, run_migration_cli


def _guard(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='follow_up_items'"
    ).fetchone()
    if row is not None:
        return {"skipped": True, "reason": "follow_up_items table already exists"}
    return None


@nima_migration(version=8, name="follow_up_items")
def migrate(nima_db_path: str, dry_run: bool = False) -> Dict[str, Any]:
    conn = sqlite3.connect(str(nima_db_path), timeout=30.0)
    try:
        guard = _guard(conn)
        if guard:
            return guard
        if dry_run:
            return {"dry_run": True, "would_create": "follow_up_items"}
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS follow_up_items (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                subject TEXT NOT NULL,
                summary TEXT NOT NULL,
                last_seen_ms INTEGER NOT NULL,
                urgency REAL NOT NULL,
                memory_ids TEXT,
                scanned_at_ms INTEGER NOT NULL,
                dismissed INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_follow_up_urgency
                ON follow_up_items (dismissed, urgency DESC);
        """)
        conn.commit()
        return {"created": "follow_up_items"}
    finally:
        conn.close()


if __name__ == "__main__":
    run_migration_cli(migrate)
```

- [ ] **Step 4: Register migration 008 in nima_runner.py**

In `nima_core/storage/migrations/nima_runner.py`, find the `_MIGRATIONS` list and append:

```python
    NimaMigration(
        version=8,
        name="follow_up_items",
        module="nima_core.storage.migrations.008_follow_up_items",
    ),
```

Add it after the version=7 entry.

- [ ] **Step 5: Run tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py::test_migration_008_creates_table tests/precognition/test_retrospective_scanner.py::test_migration_008_is_idempotent -v --tb=short
```
Expected: 2 passed.

- [ ] **Step 6: Commit**

```bash
git add nima_core/storage/migrations/008_follow_up_items.py nima_core/storage/migrations/nima_runner.py tests/precognition/test_retrospective_scanner.py
git commit -m "feat(precognition): migration 008 — follow_up_items table"
```

---

## Task 2: FollowUpStore — add to storage.py

**Files:**
- Modify: `nima_core/precognition/storage.py`
- Test: `tests/precognition/test_retrospective_scanner.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/precognition/test_retrospective_scanner.py`:

```python
import time
import uuid
from nima_core.precognition.storage import FollowUpStore
from nima_core.storage.migrations import nima_runner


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
    store.dismiss(item_id)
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
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py -k "store" -v --tb=short
```
Expected: FAIL — `FollowUpStore` not yet defined.

- [ ] **Step 3: Add FollowUpStore to storage.py**

Append to the bottom of `nima_core/precognition/storage.py`:

```python
class FollowUpStore:
    """Stores and queries follow-up items extracted by RetrospectiveScanner."""

    def __init__(self, db_path: Path):
        self.db_path = db_path

    def _conn(self):
        from nima_core.storage.unified_db import get_unified_conn
        return get_unified_conn(self.db_path)

    def store_items(self, items: List[Dict[str, Any]]) -> int:
        """Store follow-up items, skipping duplicates (same subject within 24h)."""
        if not items:
            return 0
        conn = self._conn()
        cutoff_24h = int(time.time() * 1000) - 86_400_000
        stored = 0
        try:
            for item in items:
                subject_norm = item["subject"].strip().lower()
                existing = conn.execute(
                    "SELECT 1 FROM follow_up_items WHERE lower(trim(subject)) = ? AND scanned_at_ms >= ?",
                    (subject_norm, cutoff_24h),
                ).fetchone()
                if existing:
                    continue
                conn.execute(
                    """INSERT INTO follow_up_items
                       (id, type, subject, summary, last_seen_ms, urgency, memory_ids, scanned_at_ms, dismissed)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                    (
                        item["id"],
                        item["type"],
                        item["subject"],
                        item["summary"],
                        item["last_seen_ms"],
                        item["urgency"],
                        json.dumps(item.get("memory_ids", [])),
                        item["scanned_at_ms"],
                    ),
                )
                stored += 1
            conn.commit()
        finally:
            conn.close()
        return stored

    def query_active(self, max_age_days: int = 14, limit: int = 5) -> List[Dict[str, Any]]:
        """Return top follow-up items by urgency, excluding old and dismissed."""
        cutoff_ms = int(time.time() * 1000) - (max_age_days * 86_400_000)
        conn = self._conn()
        try:
            rows = conn.execute(
                """SELECT id, type, subject, summary, last_seen_ms, urgency, memory_ids
                   FROM follow_up_items
                   WHERE dismissed = 0 AND last_seen_ms >= ?
                   ORDER BY urgency DESC
                   LIMIT ?""",
                (cutoff_ms, limit),
            ).fetchall()
            result = []
            for row in rows:
                result.append({
                    "id": row[0],
                    "type": row[1],
                    "subject": row[2],
                    "summary": row[3],
                    "last_seen_ms": row[4],
                    "urgency": row[5],
                    "memory_ids": json.loads(row[6] or "[]"),
                })
            return result
        finally:
            conn.close()

    def dismiss(self, item_id: str) -> None:
        """Mark a follow-up item as dismissed — it will never surface again."""
        conn = self._conn()
        try:
            conn.execute("UPDATE follow_up_items SET dismissed = 1 WHERE id = ?", (item_id,))
            conn.commit()
        finally:
            conn.close()
```

Also ensure `import time` and `import json` are at the top of `storage.py` (they likely are already — verify).

- [ ] **Step 4: Run tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py -k "store or migration" -v --tb=short
```
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add nima_core/precognition/storage.py tests/precognition/test_retrospective_scanner.py
git commit -m "feat(precognition): FollowUpStore — store/query/dismiss follow-up items"
```

---

## Task 3: RetrospectiveScanner

**Files:**
- Create: `nima_core/precognition/retrospective_scanner.py`
- Test: `tests/precognition/test_retrospective_scanner.py`

- [ ] **Step 1: Write the failing tests**

Append to `tests/precognition/test_retrospective_scanner.py`:

```python
from unittest.mock import patch
from nima_core.precognition.retrospective_scanner import RetrospectiveScanner
from nima_core.storage.unified_db import get_unified_conn


def _db_with_memories(tmp_path: Path) -> Path:
    db = _make_db(tmp_path)
    nima_runner.run(str(db))
    now_ms = int(time.time() * 1000)
    conn = get_unified_conn(db)
    conn.execute("""
        INSERT INTO memory_nodes (id, content, timestamp, memory_type, is_ghost, extraction_status, ner_status)
        VALUES ('m1', 'Working on JWT auth flow with Alex, still debugging the token expiry issue', ?, 'episodic', 0, 'done', 'enriched'),
               ('m2', 'Need to follow up on payment webhook PR — no review yet', ?, 'episodic', 0, 'done', 'enriched')
    """, (now_ms - 2 * 86400000, now_ms - 4 * 86400000))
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
    assert items[0]["urgency"] == 0.85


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
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py -k "scanner" -v --tb=short
```
Expected: FAIL — `retrospective_scanner` module not found.

- [ ] **Step 3: Create retrospective_scanner.py**

Create `nima_core/precognition/retrospective_scanner.py`:

```python
"""RetrospectiveScanner — semantic memory analysis for unresolved threads.

Queries memory_nodes for the last N days (recency-weighted), batches them
into LLM calls, and returns a list of FollowUpItem dicts identifying what
might need attention.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.llm_client import llm_complete
from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)

LOOKBACK_PROMPT = """You are analyzing a person's recent memory log to find things that might need follow-up.

Below are memories from the past {days} days (most recent first).
For each unresolved thread you identify, return a JSON object.

Look for:
- Tasks or projects that were started but not marked complete
- People who were mentioned in context of something time-sensitive
- Issues or bugs that were raised but no resolution followed
- Decisions that were deferred or left open
- Anything that reads like "we should..." or "need to..." or "following up on..."

Return ONLY a JSON array. Each item:
{{
  "type": "task|project|person|issue|decision",
  "subject": "<specific name or topic>",
  "summary": "<one sentence: what might need attention and why>",
  "last_seen_days": <int>,
  "urgency": <0.0-1.0>,
  "memory_ids": ["<id>", ...]
}}

If nothing needs follow-up, return [].

Memories:
{memories}"""


class RetrospectiveScanner:
    """Scans recent memories and extracts unresolved follow-up items via LLM."""

    def __init__(
        self,
        db_path: Path,
        lookback_days: int = 14,
        batch_size: int = 40,
        max_tokens: int = 2048,
    ):
        self.db_path = Path(db_path)
        self.lookback_days = lookback_days
        self.batch_size = batch_size
        self.max_tokens = max_tokens

    def _fetch_memories(self) -> List[Dict[str, Any]]:
        """Query memory_nodes for the lookback window, most recent first."""
        cutoff_ms = int(
            (datetime.now() - timedelta(days=self.lookback_days)).timestamp() * 1000
        )
        conn = get_unified_conn(self.db_path)
        try:
            rows = conn.execute(
                """SELECT id, content, timestamp
                   FROM memory_nodes
                   WHERE is_ghost = 0 AND timestamp >= ?
                   ORDER BY timestamp DESC""",
                (cutoff_ms,),
            ).fetchall()
            now_ms = int(time.time() * 1000)
            memories = []
            for row in rows:
                age_days = max(0, (now_ms - row[2]) / 86_400_000)
                memories.append({
                    "id": row[0],
                    "content": row[1],
                    "age_days": round(age_days, 1),
                })
            return memories
        finally:
            conn.close()

    def _recency_boost(self, item: Dict[str, Any]) -> Dict[str, Any]:
        """Apply recency weighting to LLM-returned urgency score."""
        age = item.get("last_seen_days", self.lookback_days)
        if age <= 3:
            boost = 0.15
        elif age <= 7:
            boost = 0.05
        else:
            boost = 0.0
        item["urgency"] = min(1.0, float(item.get("urgency", 0.5)) + boost)
        item["urgency"] = max(0.3, item["urgency"])
        return item

    def _call_llm(self, memories: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Send one batch to the LLM, return parsed FollowUpItem list."""
        memory_text = "\n".join(
            f"[{m['age_days']:.1f}d ago | id:{m['id']}] {m['content']}"
            for m in memories
        )
        prompt = LOOKBACK_PROMPT.format(
            days=self.lookback_days,
            memories=memory_text,
        )
        raw = llm_complete(prompt, max_tokens=self.max_tokens, timeout=60)
        if not raw:
            return []
        try:
            # Strip markdown code fences if present
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("```")[1]
                if cleaned.startswith("json"):
                    cleaned = cleaned[4:]
            items = json.loads(cleaned)
            if not isinstance(items, list):
                return []
            return items
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning("RetrospectiveScanner: LLM returned invalid JSON: %s", e)
            return []

    def _dedup(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Remove duplicate subjects (normalized lowercase) keeping highest urgency."""
        seen: Dict[str, Dict[str, Any]] = {}
        for item in items:
            key = item.get("subject", "").strip().lower()
            if not key:
                continue
            if key not in seen or item.get("urgency", 0) > seen[key].get("urgency", 0):
                seen[key] = item
        return list(seen.values())

    def scan(self) -> List[Dict[str, Any]]:
        """Run the full scan: fetch memories → batch LLM calls → dedup → return items.

        Each returned item is a dict ready for FollowUpStore.store_items():
          id, type, subject, summary, last_seen_ms, urgency, memory_ids, scanned_at_ms
        """
        memories = self._fetch_memories()
        if not memories:
            return []

        all_items: List[Dict[str, Any]] = []
        for i in range(0, len(memories), self.batch_size):
            batch = memories[i : i + self.batch_size]
            raw_items = self._call_llm(batch)
            all_items.extend(raw_items)

        all_items = self._dedup(all_items)

        now_ms = int(time.time() * 1000)
        result = []
        for item in all_items:
            item = self._recency_boost(item)
            age_days = int(item.get("last_seen_days", 0))
            last_seen_ms = now_ms - (age_days * 86_400_000)
            result.append({
                "id": str(uuid.uuid4()),
                "type": item.get("type", "task"),
                "subject": item.get("subject", ""),
                "summary": item.get("summary", ""),
                "last_seen_ms": last_seen_ms,
                "urgency": item["urgency"],
                "memory_ids": item.get("memory_ids", []),
                "scanned_at_ms": now_ms,
            })

        result.sort(key=lambda x: x["urgency"], reverse=True)
        return result
```

- [ ] **Step 4: Run tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py -k "scanner" -v --tb=short
```
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add nima_core/precognition/retrospective_scanner.py tests/precognition/test_retrospective_scanner.py
git commit -m "feat(precognition): RetrospectiveScanner — LLM-driven follow-up extraction"
```

---

## Task 4: Session Briefing — update context_generator.py

**Files:**
- Modify: `nima_core/precognition/context_generator.py`
- Test: `tests/precognition/test_retrospective_scanner.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/precognition/test_retrospective_scanner.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py -k "briefing" -v --tb=short
```
Expected: FAIL — `get_session_briefing` not found.

- [ ] **Step 3: Add get_session_briefing to context_generator.py**

Append to `nima_core/precognition/context_generator.py`:

```python
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from nima_core.precognition.storage import FollowUpStore


def get_session_briefing(store: "FollowUpStore", max_age_days: int = 14, limit: int = 5) -> Optional[str]:
    """Return a brief session-start message listing unresolved follow-up items.

    Returns None if there are no active items (no message shown).
    """
    items = store.query_active(max_age_days=max_age_days, limit=limit)
    if not items:
        return None

    now_ms = int(time.time() * 1000)
    lines = ["🔁 Things that might need attention:"]
    for item in items:
        age_days = max(0, round((now_ms - item["last_seen_ms"]) / 86_400_000))
        age_str = f"{age_days}d"
        lines.append(f"• [{age_str}] {item['subject']} — {item['summary']}")

    return "\n".join(lines)
```

Note: add `from __future__ import annotations` and the `import time` at the top of the file if not already present. The existing `ContextGenerator` class stays untouched.

- [ ] **Step 4: Run tests to verify they pass**

```bash
.venv/bin/python -m pytest tests/precognition/test_retrospective_scanner.py -k "briefing" -v --tb=short
```
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add nima_core/precognition/context_generator.py tests/precognition/test_retrospective_scanner.py
git commit -m "feat(precognition): get_session_briefing — format follow-up items for session start"
```

---

## Task 5: Engine update — wire RetrospectiveScanner into NimaPrecognition

**Files:**
- Modify: `nima_core/precognition/engine.py`
- Modify: `nima_core/precognition/__init__.py`

- [ ] **Step 1: Rewrite engine.py**

Replace the full contents of `nima_core/precognition/engine.py` with:

```python
"""NIMA Precognition engine — orchestrates RetrospectiveScanner and FollowUpStore.

Usage:
    from nima_core.precognition import NimaPrecognition

    pc = NimaPrecognition()
    pc.run_mining_cycle()        # cron: scan memories, store follow-up items
    briefing = pc.inject("")     # session start: return briefing string or ""
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

from nima_core.config import NIMA_DB_PATH

from .circuit_breaker import CircuitBreaker
from .context_generator import get_session_briefing
from .retrospective_scanner import RetrospectiveScanner
from .storage import FollowUpStore

logger = logging.getLogger(__name__)


class NimaPrecognition:
    """Thin orchestrator: scanner → store → briefing."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        lookback_days: int = 14,
        batch_size: int = 40,
        **_kwargs: Any,  # absorb legacy constructor args without error
    ):
        self.db_path = Path(db_path).expanduser() if db_path else Path(NIMA_DB_PATH).expanduser()
        self.lookback_days = lookback_days
        self.batch_size = batch_size
        # precog_db_path kept as alias for backwards compat
        self.precog_db_path = self.db_path
        self._breaker = CircuitBreaker()

    def __enter__(self) -> "NimaPrecognition":
        return self

    def __exit__(self, *_: Any) -> None:
        pass

    def run_mining_cycle(self) -> Dict[str, Any]:
        """Scan recent memories and store extracted follow-up items."""
        def _scan() -> Dict[str, Any]:
            scanner = RetrospectiveScanner(
                db_path=self.db_path,
                lookback_days=self.lookback_days,
                batch_size=self.batch_size,
            )
            items = scanner.scan()
            if not items:
                return {"status": "no_signal", "stored": 0}
            store = FollowUpStore(self.db_path)
            stored = store.store_items(items)
            return {"status": "ok", "found": len(items), "stored": stored}

        try:
            return self._breaker.call(_scan)
        except Exception as e:
            logger.error("run_mining_cycle failed: %s", e)
            return {"status": "error", "error": str(e)}

    def inject(self, task: str = "", **_kwargs: Any) -> str:
        """Return session briefing string, or task unchanged if nothing to surface."""
        try:
            store = FollowUpStore(self.db_path)
            briefing = get_session_briefing(store)
            if briefing:
                return briefing + ("\n\n" + task if task else "")
        except Exception as e:
            logger.warning("inject: briefing failed: %s", e)
        return task

    def assess_readiness(self) -> Dict[str, Any]:
        """Minimal readiness check for backwards-compat with __main__.py."""
        try:
            from nima_core.storage.unified_db import get_unified_conn
            conn = get_unified_conn(self.db_path)
            count = conn.execute("SELECT COUNT(*) FROM memory_nodes WHERE is_ghost = 0").fetchone()[0]
            conn.close()
            return {"ready": count > 0, "memory_count": count, "reason": "ok" if count > 0 else "no memories"}
        except Exception as e:
            return {"ready": False, "memory_count": 0, "reason": str(e)}

    def cleanup_expired(self) -> int:
        """No-op — items age out at query time. Kept for backwards compat."""
        return 0
```

- [ ] **Step 2: Update __init__.py**

Replace the contents of `nima_core/precognition/__init__.py` with:

```python
"""NIMA Precognition — Retrospective scanner that surfaces unresolved threads.

Usage:
    from nima_core.precognition import NimaPrecognition, mine, inject

    result = mine()                    # cron: scan + store follow-up items
    briefing = inject("")              # session start: get briefing string
"""
from __future__ import annotations

from typing import Any, Dict

from .circuit_breaker import CircuitBreaker, CircuitState
from .context_generator import ContextGenerator, get_session_briefing
from .engine import NimaPrecognition
from .retrospective_scanner import RetrospectiveScanner
from .storage import FollowUpStore, PrecognitionStorage


def mine(**kwargs: Any) -> Dict[str, Any]:
    """Run the retrospective scan cycle (cron entry point)."""
    with NimaPrecognition(**kwargs) as pc:
        return pc.run_mining_cycle()


def inject(task: str, **kwargs: Any) -> str:
    """Return session briefing + task, or task unchanged if nothing to surface."""
    with NimaPrecognition(**kwargs) as pc:
        return pc.inject(task)


__all__ = [
    "NimaPrecognition",
    "mine",
    "inject",
    "RetrospectiveScanner",
    "FollowUpStore",
    "PrecognitionStorage",
    "ContextGenerator",
    "get_session_briefing",
    "CircuitBreaker",
    "CircuitState",
]
```

- [ ] **Step 3: Run full test suite to catch regressions**

```bash
.venv/bin/python -m pytest tests/ -q --tb=line --ignore=tests/test_ner_validation.py 2>&1 | tail -15
```
Expected: same pass count as before (463+), no new failures.

- [ ] **Step 4: Commit**

```bash
git add nima_core/precognition/engine.py nima_core/precognition/__init__.py
git commit -m "refactor(precognition): wire RetrospectiveScanner into NimaPrecognition engine"
```

---

## Task 6: Simplify precog_actions.py

**Files:**
- Modify: `nima_core/cognition/precog_actions.py`

- [ ] **Step 1: Replace prepare() and get_active_precognitions()**

In `nima_core/cognition/precog_actions.py`, replace the `get_active_precognitions()` function and `prepare()` function with:

```python
def get_active_precognitions() -> List[Dict]:
    """Return active follow-up items from FollowUpStore. Replaces old precognitions query."""
    try:
        from nima_core.precognition.storage import FollowUpStore
        store = FollowUpStore(PRECOG_DB)
        return store.query_active(max_age_days=14, limit=5)
    except Exception as e:
        logger.warning("get_active_precognitions failed: %s", e)
        return []


def prepare() -> Dict:
    """Run prep actions based on active follow-up items."""
    PREP_DIR.mkdir(parents=True, exist_ok=True)

    items = get_active_precognitions()
    if not items:
        return {"status": "no_signal", "reason": "no active follow-up items", "actions": {}}

    # Classify top item for action selection
    top_text = " ".join(i.get("subject", "") + " " + i.get("summary", "") for i in items[:3])
    categories = classify(top_text)

    actions_to_run: set = set()
    for cat in categories:
        cfg = CATEGORIES.get(cat, {})
        for action in cfg.get("actions", []):
            actions_to_run.add(action)

    results = {}
    for action_name in actions_to_run:
        fn = ACTION_MAP.get(action_name)
        if fn:
            try:
                results[action_name] = fn()
            except Exception as e:
                results[action_name] = f"error: {e}"

    prep = {
        "timestamp": int(time.time()),
        "categories": categories,
        "mood": mood_check(),
        "actions": results,
        "follow_up_count": len(items),
    }

    cache_path = PREP_DIR / "latest.json"
    cache_path.write_text(json.dumps(prep, indent=2))
    return prep
```

Also remove `get_useful_precognitions()`, `assess_prepare_readiness()`, `_precog_schema_has_source_predictors()`, and the module-level `_PRECOG_HAS_SOURCES` / `_PRECOG_DB_MTIME` globals — they are no longer needed. Keep all action helpers and `ACTION_MAP` unchanged.

- [ ] **Step 2: Run full test suite**

```bash
.venv/bin/python -m pytest tests/ -q --tb=line --ignore=tests/test_ner_validation.py 2>&1 | tail -15
```
Expected: same pass count, no new failures.

- [ ] **Step 3: Commit**

```bash
git add nima_core/cognition/precog_actions.py
git commit -m "refactor(precog_actions): simplify prepare() to use FollowUpStore"
```

---

## Task 7: Delete old miners

**Files:**
- Delete: `nima_core/precognition/miner.py`
- Delete: `nima_core/precognition/predictor.py`
- Delete: `nima_core/precognition/scoring.py`
- Delete: `nima_core/precognition/miners/affect_dynamics.py`
- Delete: `nima_core/precognition/miners/entity_lifecycle.py`
- Delete: `nima_core/precognition/miners/sequence_ngram.py`
- Delete: `nima_core/precognition/miners/temporal_markov.py`
- Delete: `nima_core/precognition/miners/__init__.py`

- [ ] **Step 1: Delete the files**

```bash
rm nima_core/precognition/miner.py \
   nima_core/precognition/predictor.py \
   nima_core/precognition/scoring.py \
   nima_core/precognition/miners/affect_dynamics.py \
   nima_core/precognition/miners/entity_lifecycle.py \
   nima_core/precognition/miners/sequence_ngram.py \
   nima_core/precognition/miners/temporal_markov.py \
   nima_core/precognition/miners/__init__.py
rmdir nima_core/precognition/miners
```

- [ ] **Step 2: Run full test suite — confirm nothing imports the deleted files**

```bash
.venv/bin/python -m pytest tests/ -q --tb=line --ignore=tests/test_ner_validation.py 2>&1 | tail -15
```
Expected: same pass count. If any test imports `miner` or `predictor`, fix the import to remove it.

- [ ] **Step 3: Update test_no_raw_sqlite_connect.py**

In `tests/storage/test_no_raw_sqlite_connect.py`, remove any entries referencing the deleted files from `ALLOWED` or `MIGRATION_PENDING` sets.

```bash
grep -n "miner\|predictor\|scoring\|miners/" tests/storage/test_no_raw_sqlite_connect.py
```

Remove any matching lines from the sets in that file.

- [ ] **Step 4: Run full test suite again**

```bash
.venv/bin/python -m pytest tests/ -q --tb=line --ignore=tests/test_ner_validation.py 2>&1 | tail -15
```
Expected: 463+ passed, 1 pre-existing flaky, 3 skipped.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "chore(precognition): delete statistical miners (miner, predictor, scoring, miners/)"
```

---

## Task 8: Update __main__.py

**Files:**
- Modify: `nima_core/precognition/__main__.py`

- [ ] **Step 1: Rewrite __main__.py**

Replace full contents of `nima_core/precognition/__main__.py`:

```python
"""CLI entry point for nima_core.precognition package.

Usage:
    python -m nima_core.precognition scan      # run retrospective scan
    python -m nima_core.precognition status    # show current follow-up items
    python -m nima_core.precognition briefing  # show session briefing string
"""
import json
import logging
import sys

from . import NimaPrecognition
from .context_generator import get_session_briefing
from .storage import FollowUpStore
from nima_core.config import NIMA_DB_PATH
from pathlib import Path

logging.basicConfig(level=logging.WARNING)

cmd = sys.argv[1] if len(sys.argv) > 1 else "scan"
db_path = Path(NIMA_DB_PATH).expanduser()

if cmd in ("scan", "mine"):
    pc = NimaPrecognition()
    result = pc.run_mining_cycle()
    print(json.dumps(result, indent=2))

elif cmd == "status":
    store = FollowUpStore(db_path)
    items = store.query_active(max_age_days=14, limit=5)
    if not items:
        print("No active follow-up items.")
    else:
        print(f"{len(items)} active follow-up item(s):")
        for item in items:
            print(f"  [{item['type']}] {item['subject']} (urgency={item['urgency']:.2f})")
            print(f"    → {item['summary']}")

elif cmd == "briefing":
    store = FollowUpStore(db_path)
    briefing = get_session_briefing(store)
    print(briefing or "No follow-up items to surface.")

else:
    print("Usage: python3 -m nima_core.precognition [scan|status|briefing]")
    sys.exit(1)
```

- [ ] **Step 2: Run the module to verify it works**

```bash
.venv/bin/python -m nima_core.precognition status
```
Expected: "No active follow-up items." (or a list if your DB has items)

- [ ] **Step 3: Run full test suite**

```bash
.venv/bin/python -m pytest tests/ -q --tb=line --ignore=tests/test_ner_validation.py 2>&1 | tail -15
```
Expected: 463+ passed.

- [ ] **Step 4: Commit**

```bash
git add nima_core/precognition/__main__.py
git commit -m "refactor(precognition): update CLI to scan/status/briefing commands"
```

---

## Task 9: Final verification and push

- [ ] **Step 1: Run full test suite one final time**

```bash
.venv/bin/python -m pytest tests/ -q --tb=line --ignore=tests/test_ner_validation.py 2>&1 | tail -20
```
Expected: 463+ passed, 1 pre-existing flaky (test_pr3_async_enrichment in full-suite), 3 skipped.

- [ ] **Step 2: Confirm no raw sqlite3 calls in new files**

```bash
grep -rn "sqlite3.connect" nima_core/precognition/
```
Expected: zero results (migration 008 uses sqlite3.connect directly — that is correct for migrations, which pre-date the unified DB layer).

- [ ] **Step 3: Smoke test the scanner against the real DB**

```bash
.venv/bin/python -m nima_core.precognition scan
```
Expected: JSON with `status: ok` or `status: no_signal` (depending on DB contents). No exceptions.

- [ ] **Step 4: Push branch and update PR**

```bash
git push origin feat/session-b-dream-pipeline-hardening
```

The existing PR #334 will automatically include all new commits.
