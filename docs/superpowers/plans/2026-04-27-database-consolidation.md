# Database Consolidation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Merge `memory_graph.db` into `nima.db`, dissolve the `MemoryGraph` class, introduce status machine constants, and wire an auto-running non-fatal migration so every bot on any machine gets the consolidation applied on next startup with zero manual steps.

**Architecture:** Migration 007 runs automatically inside `get_unified_conn` (non-fatal, idempotent via a `.retired` sentinel file) so every bot that updates `nima-core` gets the merge applied transparently. `MemoryGraph` is deleted entirely; `GraphRepository` + `unified_db.py` are the sole graph APIs. Status machine constants in a new `status_constants.py` eliminate the `'enriched'`/`'done'` bug class.

**Tech Stack:** Python, SQLite (sqlean), stdlib `sqlite3` for migration probing, `pathlib.Path` for cross-platform file ops.

**Spec:** `docs/superpowers/specs/2026-04-27-database-consolidation-design.md`

---

## File Map

| File | Action |
|---|---|
| `nima_core/storage/status_constants.py` | **Create** — ExtractionStatus + NERStatus constants |
| `nima_core/storage/migrations/007_merge_memory_graph.py` | **Create** — migration 007 function |
| `nima_core/storage/unified_db.py` | **Modify** — wire `_try_merge_graph_db`, use status constants |
| `nima_core/storage/migrations/nima_runner.py` | **Modify** — register migration 007 |
| `nima_core/storage/memory_graph.py` | **Delete** |
| `nima_core/storage/__init__.py` | **Modify** — remove MemoryGraph export |
| `nima_core/dream/consolidator.py` | **Modify** — remove memory_graph_path, use status constants |
| `nima_core/api/server.py` | **Modify** — use status constants, remove MemoryGraph import |
| `nima_core/config.py` | **Modify** — remove NIMA_MEMORY_GRAPH_PATH |
| `tests/storage/test_status_constants.py` | **Create** |
| `tests/storage/test_migration_007.py` | **Create** |
| `tests/test_memory_graph.py` | **Delete** |
| `tests/test_memory_graph_ner.py` | **Delete** |
| `tests/storage/test_no_raw_sqlite_connect.py` | **Modify** — remove memory_graph.py from MIGRATION_PENDING |

---

## Task 1: Status Constants

**Files:**
- Create: `nima_core/storage/status_constants.py`
- Create: `tests/storage/test_status_constants.py`

- [ ] **Step 1.1: Write the failing test**

```python
# tests/storage/test_status_constants.py
from nima_core.storage.status_constants import ExtractionStatus, NERStatus


def test_extraction_status_values():
    assert ExtractionStatus.PENDING == "pending"
    assert ExtractionStatus.IN_PROGRESS == "in_progress"
    assert ExtractionStatus.DONE == "done"
    assert ExtractionStatus.ERROR == "error"


def test_ner_status_values():
    assert NERStatus.PENDING == "pending"
    assert NERStatus.IN_PROGRESS == "in_progress"
    assert NERStatus.ENRICHED == "enriched"
    assert NERStatus.ERROR == "error"


def test_ner_enriched_differs_from_extraction_done():
    # NERStatus.ENRICHED and ExtractionStatus.DONE are intentionally different strings.
    # This documents the distinction so a future refactor doesn't accidentally unify them.
    assert NERStatus.ENRICHED != ExtractionStatus.DONE
```

- [ ] **Step 1.2: Run test — expect ImportError**

```bash
.venv/bin/python -m pytest tests/storage/test_status_constants.py -v 2>&1 | tail -10
```

Expected: `ModuleNotFoundError` or `ImportError` — file doesn't exist yet.

- [ ] **Step 1.3: Create status_constants.py**

```python
# nima_core/storage/status_constants.py
"""Status machine constants for memory_nodes processing columns.

extraction_status lifecycle:  pending → in_progress → done | error
ner_status lifecycle:         pending → in_progress → enriched | error

Two distinct done-states ('done' vs 'enriched') reflect the fact that
extraction and NER are separate pipeline stages with separate ownership.
"""


class ExtractionStatus:
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    ERROR = "error"


class NERStatus:
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    ENRICHED = "enriched"
    ERROR = "error"
```

- [ ] **Step 1.4: Run test — expect PASS**

```bash
.venv/bin/python -m pytest tests/storage/test_status_constants.py -v 2>&1 | tail -10
```

Expected: `3 passed`.

- [ ] **Step 1.5: Commit**

```bash
git add nima_core/storage/status_constants.py tests/storage/test_status_constants.py
git commit -m "feat(storage): add ExtractionStatus and NERStatus constants"
```

---

## Task 2: Replace Status String Literals

**Files:**
- Modify: `nima_core/api/server.py`
- Modify: `nima_core/dream/consolidator.py`

> **Why server.py uses ExtractionStatus.DONE = "done" not "enriched":**  
> The enrichment worker in server.py currently checks `extraction_status != 'enriched'` — that was the bug. The constants normalise this to `ExtractionStatus.DONE = "done"`. Rows with `extraction_status='enriched'` will be re-processed once; since their embeddings already exist the worker will skip the embedding step and just update the status. Net effect: a one-time no-op re-scan.

- [ ] **Step 2.1: Update server.py — add import and replace extraction_status string literals**

Add at the top of imports in `nima_core/api/server.py` (after the existing `from nima_core.config import ...` block):

```python
from nima_core.storage.status_constants import ExtractionStatus, NERStatus
```

Then replace these string literals (use grep to locate exact lines):

```bash
grep -n "extraction_status\|ner_status" nima_core/api/server.py | grep "'enriched'\|'pending'\|'done'\|'error'\|'in_progress'"
```

Make the following replacements (search → replace):

| Location context | Old string | New constant |
|---|---|---|
| enrichment worker SELECT (scans for work) | `extraction_status != 'enriched'` | `extraction_status != '{ExtractionStatus.DONE}'` |
| enrichment worker SELECT | `COALESCE(ner_status,'pending') != 'enriched'` | `COALESCE(ner_status,'{NERStatus.PENDING}') != '{NERStatus.ENRICHED}'` |
| enrichment worker UPDATE (mark done) | `extraction_status = 'enriched'` | `extraction_status = '{ExtractionStatus.DONE}'` |
| enrichment worker UPDATE (mark done) | `ner_status = 'enriched'` | `ner_status = '{NERStatus.ENRICHED}'` |
| any `= 'pending'` on extraction_status | `extraction_status = 'pending'` | `extraction_status = '{ExtractionStatus.PENDING}'` |
| any `= 'error'` on extraction_status | `extraction_status = 'error'` | `extraction_status = '{ExtractionStatus.ERROR}'` |

> Use f-strings for SQL: `f"... extraction_status != '{ExtractionStatus.DONE}' ..."` — keeps SQL readable and avoids ORM dependency.

- [ ] **Step 2.2: Update consolidator.py — add import and replace ner_status literals**

Add at the top of `nima_core/dream/consolidator.py`:

```python
from nima_core.storage.status_constants import NERStatus
```

```bash
grep -n "ner_status\|'enriched'\|'pending'" nima_core/dream/consolidator.py | grep -v "^.*#"
```

Replace:
- `ner_status = 'enriched'` → `ner_status = '{NERStatus.ENRICHED}'`
- `ner_status = 'pending'` → `ner_status = '{NERStatus.PENDING}'`
- `ner_status = 'error'` → `ner_status = '{NERStatus.ERROR}'`
- `ner_status IS NULL OR ner_status = 'pending'` → `ner_status IS NULL OR ner_status = '{NERStatus.PENDING}'`

- [ ] **Step 2.3: Run existing test suite — expect no regressions**

```bash
.venv/bin/python -m pytest tests/ -x -q 2>&1 | tail -20
```

Expected: same pass/fail count as before this task (no new failures).

- [ ] **Step 2.4: Commit**

```bash
git add nima_core/api/server.py nima_core/dream/consolidator.py
git commit -m "refactor(storage): replace bare status strings with ExtractionStatus/NERStatus constants"
```

---

## Task 3: Migration 007 — Merge memory_graph.db

**Files:**
- Create: `nima_core/storage/migrations/007_merge_memory_graph.py`
- Create: `tests/storage/test_migration_007.py`

- [ ] **Step 3.1: Write the failing tests**

```python
# tests/storage/test_migration_007.py
"""Tests for migration 007: merge memory_graph.db → nima.db."""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path

import pytest


def _load_007():
    return importlib.import_module("nima_core.storage.migrations.007_merge_memory_graph")


def _make_nima_db(path: str) -> None:
    """Create a minimal nima.db with the 4 target tables."""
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
    """Create a memory_graph.db with one row in each of the 4 tables."""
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
    """Rows from memory_graph.db are copied into nima.db; source renamed .retired."""
    nima = str(tmp_path / "nima.db")
    src = tmp_path / "memory_graph.db"
    _make_nima_db(nima)
    _make_memory_graph_db(str(src))

    mod = _load_007()
    result = mod.run(nima, dry_run=False)

    assert result.get("merged") is True
    assert not src.exists(), "source should be renamed to .retired"
    assert (tmp_path / "memory_graph.db.retired").exists()

    # Verify rows landed in nima.db
    conn = sqlite3.connect(nima)
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE id=99").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM edges WHERE id=99").fetchone()[0] == 1
    conn.close()


def test_skips_when_no_source(tmp_path):
    """Returns skipped='no_source_file' when memory_graph.db doesn't exist."""
    nima = str(tmp_path / "nima.db")
    _make_nima_db(nima)

    mod = _load_007()
    result = mod.run(nima)

    assert result["skipped"] == "no_source_file"


def test_skips_when_retired_exists(tmp_path):
    """Returns skipped='already_migrated' when .retired file is present."""
    nima = str(tmp_path / "nima.db")
    _make_nima_db(nima)
    (tmp_path / "memory_graph.db.retired").write_text("{}")

    mod = _load_007()
    result = mod.run(nima)

    assert result["skipped"] == "already_migrated"


def test_non_fatal_on_corrupt_source(tmp_path):
    """Returns skipped='corrupt_source' when file exists but is not valid SQLite."""
    nima = str(tmp_path / "nima.db")
    _make_nima_db(nima)
    (tmp_path / "memory_graph.db").write_bytes(b"this is not sqlite")

    mod = _load_007()
    result = mod.run(nima)

    assert result["skipped"] == "corrupt_source"
    # Source file must be untouched
    assert (tmp_path / "memory_graph.db").exists()


def test_idempotent_on_duplicate_rows(tmp_path):
    """INSERT OR IGNORE: rows already in nima.db are not duplicated."""
    nima = str(tmp_path / "nima.db")
    src = tmp_path / "memory_graph.db"
    _make_nima_db(nima)
    _make_memory_graph_db(str(src))

    # Pre-insert the same entity into nima.db
    conn = sqlite3.connect(nima)
    conn.execute("INSERT INTO entities VALUES (99, 'david', 'Person', NULL)")
    conn.commit()
    conn.close()

    mod = _load_007()
    result = mod.run(nima)

    assert result.get("merged") is True
    conn = sqlite3.connect(nima)
    count = conn.execute("SELECT COUNT(*) FROM entities WHERE id=99").fetchone()[0]
    conn.close()
    assert count == 1, "duplicate row must not be inserted"


def test_dry_run_does_not_rename(tmp_path):
    """dry_run=True: data not committed, source not renamed."""
    nima = str(tmp_path / "nima.db")
    src = tmp_path / "memory_graph.db"
    _make_nima_db(nima)
    _make_memory_graph_db(str(src))

    mod = _load_007()
    result = mod.run(nima, dry_run=True)

    assert result.get("dry_run") is True
    assert src.exists(), "source must not be renamed in dry_run mode"


def test_env_var_overrides_source_path(tmp_path, monkeypatch):
    """NIMA_MEMORY_GRAPH_PATH env var is used when set."""
    nima = str(tmp_path / "nima.db")
    custom = tmp_path / "custom_graph.db"
    _make_nima_db(nima)
    _make_memory_graph_db(str(custom))

    monkeypatch.setenv("NIMA_MEMORY_GRAPH_PATH", str(custom))

    mod = _load_007()
    result = mod.run(nima)

    assert result.get("merged") is True
    assert not custom.exists()
    assert (tmp_path / "custom_graph.db.retired").exists()
```

- [ ] **Step 3.2: Run tests — expect ImportError**

```bash
.venv/bin/python -m pytest tests/storage/test_migration_007.py -v 2>&1 | tail -15
```

Expected: `ModuleNotFoundError` — file doesn't exist yet.

- [ ] **Step 3.3: Create migration 007**

```python
# nima_core/storage/migrations/007_merge_memory_graph.py
"""Migration 007: Merge memory_graph.db into nima.db.

Non-fatal — any exception is caught and logged. The .retired suffix on the
source file is the idempotency sentinel; once present, subsequent calls are
instant no-ops. Safe to call on every bot startup.

Auto-triggered by get_unified_conn via _try_merge_graph_db().
Manual retry: python -m nima_core.storage.migrations.007_merge_memory_graph
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger("nima.migrations.007_merge_memory_graph")

_TABLES = ("entities", "edges", "memory_entities", "ner_extraction_log")


def _resolve_source(nima_db_path: str) -> Path:
    env = os.environ.get("NIMA_MEMORY_GRAPH_PATH")
    if env:
        return Path(env).expanduser()
    return Path(nima_db_path).expanduser().parent / "memory_graph.db"


def run(nima_db_path: str, dry_run: bool = False) -> Dict[str, Any]:
    """Merge memory_graph.db into nima.db. Never raises."""
    source = _resolve_source(nima_db_path)
    retired = source.parent / (source.stem + ".db.retired")

    if not source.exists():
        logger.debug("007: no source at %s — skip", source)
        return {"skipped": "no_source_file", "source": str(source)}

    if retired.exists():
        logger.debug("007: .retired present — already migrated")
        return {"skipped": "already_migrated", "retired": str(retired)}

    try:
        # Validate source is a real SQLite file before ATTACHing
        probe = sqlite3.connect(str(source), timeout=5.0)
        try:
            result = probe.execute("PRAGMA integrity_check").fetchone()
        finally:
            probe.close()
        if result != ("ok",):
            logger.warning("007: source failed integrity_check (%s) — skip", result)
            return {"skipped": "corrupt_source", "integrity": str(result), "source": str(source)}

        conn = sqlite3.connect(str(Path(nima_db_path).expanduser()), timeout=30.0)
        try:
            conn.execute(f"ATTACH DATABASE '{source}' AS mg")
            rows_merged: Dict[str, int] = {}
            for table in _TABLES:
                exists = conn.execute(
                    "SELECT name FROM mg.sqlite_master WHERE type='table' AND name=?",
                    (table,),
                ).fetchone()
                if not exists:
                    rows_merged[table] = 0
                    continue
                before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                conn.execute(f"INSERT OR IGNORE INTO {table} SELECT * FROM mg.{table}")
                after = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                rows_merged[table] = after - before
            conn.execute("DETACH DATABASE mg")

            if dry_run:
                conn.rollback()
            else:
                conn.commit()
                source.rename(retired)
                audit = {
                    "merged_at": datetime.now(timezone.utc).isoformat(),
                    "source": str(source),
                    "retired": str(retired),
                    "rows_merged": rows_merged,
                    "outcome": "success",
                }
                retired.with_suffix(".json").write_text(json.dumps(audit, indent=2))
        finally:
            conn.close()

        logger.info("007: merged memory_graph.db → nima.db rows=%s dry_run=%s", rows_merged, dry_run)
        return {"merged": True, "rows_merged": rows_merged, "dry_run": dry_run}

    except Exception as exc:
        logger.warning(
            "007: merge failed — bot starts normally. "
            "Run `python -m nima_core.storage.migrations.007_merge_memory_graph` to retry. "
            "Error: %s",
            exc,
        )
        return {"skipped": "error", "error": str(exc)}


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Merge memory_graph.db into nima.db")
    parser.add_argument("--db", default=None, help="Path to nima.db (default: from config)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.db is None:
        from nima_core.config import NIMA_DB_PATH
        args.db = str(NIMA_DB_PATH)

    outcome = run(args.db, dry_run=args.dry_run)
    print(json.dumps(outcome, indent=2))
```

- [ ] **Step 3.4: Run tests — expect PASS**

```bash
.venv/bin/python -m pytest tests/storage/test_migration_007.py -v 2>&1 | tail -15
```

Expected: `7 passed`.

- [ ] **Step 3.5: Commit**

```bash
git add nima_core/storage/migrations/007_merge_memory_graph.py tests/storage/test_migration_007.py
git commit -m "feat(migrations): add migration 007 — merge memory_graph.db into nima.db"
```

---

## Task 4: Wire 007 into get_unified_conn + Register in Runner

**Files:**
- Modify: `nima_core/storage/unified_db.py`
- Modify: `nima_core/storage/migrations/nima_runner.py`

- [ ] **Step 4.1: Add `_try_merge_graph_db` to unified_db.py**

Add this function anywhere in `unified_db.py` before `get_unified_conn` (near line 450):

```python
def _try_merge_graph_db(nima_db_path: str) -> None:
    """Auto-run migration 007 on first connect. Non-fatal."""
    try:
        import importlib as _il
        _mod = _il.import_module("nima_core.storage.migrations.007_merge_memory_graph")
        result = _mod.run(nima_db_path)
        if result.get("merged"):
            _log.info("Auto-migration 007 (merge memory_graph.db): %s", result)
        elif result.get("skipped") not in ("no_source_file", "already_migrated"):
            _log.warning("Auto-migration 007 skipped: %s", result.get("skipped"))
    except Exception as exc:
        _log.warning("Auto-migration 007 could not run (non-fatal): %s", exc)
```

- [ ] **Step 4.2: Call `_try_merge_graph_db` inside `get_unified_conn`**

In `get_unified_conn`, inside the `if ok:` branch after `_warn_if_nima_migrations_pending` (around line 423), add one line:

```python
_warn_if_nima_migrations_pending(path_key, conn=conn)
_try_merge_graph_db(path_key)   # ← add this line
```

- [ ] **Step 4.3: Register migration 007 in nima_runner.py**

In `nima_core/storage/migrations/nima_runner.py`, add to the `_MIGRATIONS` list after version 5:

```python
    NimaMigration(
        version=6,
        name="drop_knowledge_relations",
        module="nima_core.storage.migrations.006_drop_knowledge_relations",
    ),
    NimaMigration(
        version=7,
        name="merge_memory_graph",
        module="nima_core.storage.migrations.007_merge_memory_graph",
    ),
```

> Note: check whether version 6 is already in the list. If it is, just add version 7 after it. If not, add both.

- [ ] **Step 4.4: Run migration 007 tests + connection tests**

```bash
.venv/bin/python -m pytest tests/storage/test_migration_007.py tests/storage/ -v -q 2>&1 | tail -20
```

Expected: all pass.

- [ ] **Step 4.5: Commit**

```bash
git add nima_core/storage/unified_db.py nima_core/storage/migrations/nima_runner.py
git commit -m "feat(storage): wire migration 007 auto-run into get_unified_conn"
```

---

## Task 5: Ops CLI — merge-graph-db subcommand

**Files:**
- Modify: `scripts/ops/run_nima_migrations.py`

- [ ] **Step 5.1: Add merge-graph-db subcommand**

Open `scripts/ops/run_nima_migrations.py`. At the end of the file (or wherever the CLI args are parsed), add a `--merge-graph` flag:

```python
# In the argparse block, add:
parser.add_argument(
    "--merge-graph",
    action="store_true",
    help="Run migration 007: merge memory_graph.db into nima.db (safe to re-run)",
)

# In the execution block, add handling:
if args.merge_graph:
    import importlib as _il
    _mod = _il.import_module("nima_core.storage.migrations.007_merge_memory_graph")
    result = _mod.run(args.db, dry_run=args.dry_run)
    import json
    print(json.dumps(result, indent=2))
    raise SystemExit(0)
```

- [ ] **Step 5.2: Verify it works**

```bash
.venv/bin/python scripts/ops/run_nima_migrations.py --help 2>&1 | grep merge
```

Expected: `--merge-graph` appears in help output.

- [ ] **Step 5.3: Commit**

```bash
git add scripts/ops/run_nima_migrations.py
git commit -m "feat(ops): add --merge-graph flag to run_nima_migrations.py"
```

---

## Task 6: Kill MemoryGraph

**Files:**
- Modify: `nima_core/storage/__init__.py`
- Modify: `nima_core/dream/consolidator.py`
- Modify: `nima_core/config.py`
- Modify: `tests/storage/test_no_raw_sqlite_connect.py`
- Delete: `nima_core/storage/memory_graph.py`
- Delete: `tests/test_memory_graph.py`
- Delete: `tests/test_memory_graph_ner.py`

- [ ] **Step 6.1: Write a guard test first**

```python
# Add to tests/storage/test_migration_007.py (append at end of file)

def test_memory_graph_module_is_deleted():
    """MemoryGraph class must not be importable after consolidation."""
    import importlib
    with pytest.raises((ImportError, ModuleNotFoundError)):
        importlib.import_module("nima_core.storage.memory_graph")


def test_graph_repository_still_importable():
    """GraphRepository is the replacement — must remain importable."""
    from nima_core.storage import GraphRepository
    assert GraphRepository is not None
```

- [ ] **Step 6.2: Run guard test — expect FAIL (MemoryGraph still exists)**

```bash
.venv/bin/python -m pytest tests/storage/test_migration_007.py::test_memory_graph_module_is_deleted -v 2>&1 | tail -5
```

Expected: FAIL — `memory_graph` is still importable.

- [ ] **Step 6.3: Remove MemoryGraph from storage/__init__.py**

In `nima_core/storage/__init__.py`, remove the try/except block that imports `MemoryGraph` (lines ~52-66) and remove `"MemoryGraph"` from `__all__` (line ~102).

Before (remove this block):
```python
try:
    from nima_core.storage.memory_graph import MemoryGraph
    ...
    from .memory_graph import MemoryGraph
    HAS_MEMORY_GRAPH = True
except ImportError:
    MemoryGraph = None  # type: ignore
    HAS_MEMORY_GRAPH = False
```

Also remove `"MemoryGraph"` and `HAS_MEMORY_GRAPH` from `__all__`.

- [ ] **Step 6.4: Remove memory_graph_path from consolidator.py**

In `nima_core/dream/consolidator.py`:

1. Remove the `memory_graph_path` parameter from `__init__` (line ~132)
2. Remove `self.memory_graph_path = Path(memory_graph_path or NIMA_MEMORY_GRAPH_PATH).expanduser()` (lines ~147-148)
3. Remove any `from nima_core.config import NIMA_MEMORY_GRAPH_PATH` import if present
4. Remove any `from nima_core.storage.memory_graph import MemoryGraph` import if present

- [ ] **Step 6.5: Remove NIMA_MEMORY_GRAPH_PATH from config.py**

In `nima_core/config.py`, remove lines 205-209:
```python
NIMA_MEMORY_GRAPH_PATH: Path = Path(
    os.environ.get(
        "NIMA_MEMORY_GRAPH_PATH",
        str(NIMA_HOME / "memory" / "memory_graph.db"),
    )
)
```

> Note: migration 007 reads `NIMA_MEMORY_GRAPH_PATH` directly from `os.environ.get()` — it does not import from config — so this removal is safe.

- [ ] **Step 6.6: Remove memory_graph.py from MIGRATION_PENDING**

In `tests/storage/test_no_raw_sqlite_connect.py`, remove this line from the `MIGRATION_PENDING` set:

```python
    "nima_core/storage/memory_graph.py",
```

- [ ] **Step 6.7: Delete the three files**

```bash
rm nima_core/storage/memory_graph.py
rm tests/test_memory_graph.py
rm tests/test_memory_graph_ner.py
```

- [ ] **Step 6.8: Run guard test — expect PASS**

```bash
.venv/bin/python -m pytest tests/storage/test_migration_007.py::test_memory_graph_module_is_deleted tests/storage/test_migration_007.py::test_graph_repository_still_importable -v 2>&1 | tail -10
```

Expected: `2 passed`.

- [ ] **Step 6.9: Commit**

```bash
git add -A
git commit -m "feat(storage): dissolve MemoryGraph class — GraphRepository is sole graph API"
```

---

## Task 7: Full Test Suite

- [ ] **Step 7.1: Run full suite**

```bash
.venv/bin/python -m pytest tests/ -x -q 2>&1 | tail -30
```

Expected: all previously-passing tests still pass. Any new failures must be fixed before proceeding.

- [ ] **Step 7.2: Verify MIGRATION_PENDING stale-entry guard**

```bash
.venv/bin/python -m pytest tests/storage/test_no_raw_sqlite_connect.py -v 2>&1 | tail -15
```

Expected: all pass — no stale entries in MIGRATION_PENDING.

- [ ] **Step 7.3: Final commit if any fixes were needed**

```bash
git add -A
git commit -m "fix(storage): resolve test failures after database consolidation"
```

---

## Success Criteria

- [ ] `from nima_core.storage.memory_graph import MemoryGraph` raises `ImportError`
- [ ] `from nima_core.storage import GraphRepository` works
- [ ] `memory_graph.db` renamed to `.retired` on any bot that had it
- [ ] Migration 007 runs in `get_unified_conn` automatically (check log for "Auto-migration 007")
- [ ] `python scripts/ops/run_nima_migrations.py --merge-graph` runs cleanly
- [ ] `ExtractionStatus` and `NERStatus` imported in server.py and consolidator.py
- [ ] No bare `'enriched'` strings remain as extraction_status values in write paths
- [ ] `test_no_raw_sqlite_connect` passes (no stale MIGRATION_PENDING entries)
- [ ] Full test suite passes
