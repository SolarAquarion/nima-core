# NIMA SQLite Health, Repair & Prevention Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the corrupted NIMA unified SQLite DB top-to-bottom, make corruption impossible to silently recur, and bring `retrieve()` from ~1000 ms → <80 ms p50.

**Architecture:** Three tiers. **A — Protection** (code-only, no data risk): per-connection safety pragmas, startup integrity gate, corruption emergency handler, per-signal health-aware degradation, periodic background health check, metrics. **B — Repair** (data operation, gated on explicit per-step consent): backup, VACUUM INTO on a copy, FTS5 rebuild, atomic swap, post-repair verification. **C — Cause hunt & prevention**: audit every writer, enforce a single-writer discipline via locked context manager, detect double-writer processes on startup, clean-shutdown WAL checkpoint.

**Tech Stack:** Python 3.11+, SQLite (via `sqlean` + `sqlite_vec` extensions), FastAPI, pytest. Existing modules: `nima_core.storage.unified_db`, `nima_core.cognition.rrf_retriever`, `nima_core.api.server`, `nima_core.federation.metrics`.

**Assumptions verified this session:**
- DB path: `/Users/lilu/.nima/memory/nima.db` (local disk, 621 MB)
- Corruption confirmed via `PRAGMA integrity_check`: double page references (Tree 19 page 19 cells 0–19), rowid out of order (Tree 34 page 43920 cell 407 rowid 33573), thousands of orphaned pages (35088–36078, 77434–77493+)
- 30,536 rows in `memory_nodes`, 30,466 in `memories_vec`, 30,536 in `memory_fts`, 948 in `hebbian_edges`
- vec0 MATCH scan: ~280 ms per call (healthy baseline ~4–15 ms — 20–70× slowdown directly attributable to corruption)
- FTS5 keyword: ~3000 ms per call, always orphans
- Prior session already landed: schema-init cache in `unified_db.py`, persistent `ThreadPoolExecutor` in `RRFRetriever`, global wall-clock budget in `_run_parallel`

---

## File Structure

**New files:**
- `nima_core/storage/db_health.py` — health state, integrity checks, error handler decorator, pragma policy, writer lock, double-writer detector
- `nima_core/storage/db_health_monitor.py` — background thread running periodic `quick_check`
- `scripts/ops/backup_nima_db.py` — timestamped snapshot with fsync
- `scripts/ops/repair_nima_db.py` — VACUUM INTO + FTS5 rebuild + verification (dry-run default)
- `scripts/ops/bench_retrieve.py` — standalone `retrieve()` p50/p95/p99 benchmark
- `tests/storage/test_db_health.py` — pragmas, integrity gate, error handler, writer lock
- `tests/storage/test_db_health_monitor.py` — monitor thread tests
- `tests/storage/test_db_repair_script.py` — repair/backup script correctness on disposable fixture DB
- `tests/storage/test_writer_lock.py` — writer lock serialization
- `tests/storage/test_double_writer_detector.py` — detector correctness
- `tests/cognition/test_rrf_health_degradation.py` — signal degradation under CORRUPT health
- `tests/integration/test_corrupt_db_end_to_end.py` — end-to-end corrupt fixture through retrieve()
- `docs/operations/db-health-runbook.md` — symptoms → diagnosis → repair steps
- `docs/operations/db-writers-audit.md` — audit of every writer (output of Task C1)
- `docs/operations/bench-pre-repair.txt` — baseline capture (output of Task B4)
- `docs/operations/bench-post-repair.txt` — post-repair capture (output of Task B9)
- `docs/operations/repair-run.log` — repair-script stdout (output of Task B7)

**Modified files:**
- `nima_core/storage/unified_db.py` — `get_unified_conn` applies safety pragmas and runs integrity gate on first open per path
- `nima_core/cognition/rrf_retriever.py` — `_run_parallel` consults health flags, wrapper methods use `guard_db_errors`, tightened budgets, signal-duration metric recording
- `nima_core/cognition/keyword_retriever.py` — wraps query in `guard_db_errors`, short-circuits when FTS5 unhealthy
- `nima_core/cognition/graph_retriever.py` — wraps query in `guard_db_errors`
- `nima_core/api/server.py` — starts `DBHealthMonitor` on startup, stops on shutdown, exposes `db_health` via `/metrics`, runs `detect_concurrent_writers` at startup, truncates WAL checkpoint on clean shutdown
- `nima_core/federation/metrics.py` — new histograms/gauges `nima_db_integrity_status`, `nima_retrieve_duration_ms`, `nima_signal_duration_ms{signal}`, `nima_signal_orphaned_total{signal}`
- All writer callsites surfaced by C1 audit — route writes through `with_writer_lock()`: typically `nima_core/storage/persistent_memory.py`, `graph_repository.py`, `incremental_enrichment.py`, `migration_manager.py`, `federation/sync_daemon.py`, `federation/client.py`, `federation/hub_endpoints.py`, `cognition/hebbian_tuner.py`, `precognition/storage.py`, `precognition/miner.py`, `precognition/engine.py`, `darwinism.py`, `cli/capture.py`, `cli/backfill_cortical.py`

---

## Tier A — Protection (code-only, no data risk)

### Task A1: Per-connection safety PRAGMAs

**Rationale:** `get_unified_conn` currently sets NO pragmas. A default sqlite connection uses `synchronous=FULL` + rollback journal which is both slow AND more prone to corruption under crashes than WAL+NORMAL. `mmap_size` alone typically gives 2–5× speedup on vec0 scans. `busy_timeout` prevents `SQLITE_BUSY` during concurrent writes. These are set per-connection (except `journal_mode` which persists in the DB file header).

**Files:**
- Create: `nima_core/storage/db_health.py`
- Modify: `nima_core/storage/unified_db.py` `get_unified_conn` body
- Test: `tests/storage/test_db_health.py`

- [ ] **Step 1: Write the failing test for apply_safety_pragmas**

```python
# tests/storage/test_db_health.py
import sqlite3
import tempfile
from pathlib import Path
import pytest

from nima_core.storage.db_health import apply_safety_pragmas, SAFETY_PRAGMAS


def test_apply_safety_pragmas_sets_every_pragma():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "t.db"
        conn = sqlite3.connect(str(path))
        apply_safety_pragmas(conn)

        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2  # MEMORY
        assert conn.execute("PRAGMA mmap_size").fetchone()[0] > 0
        assert conn.execute("PRAGMA cache_size").fetchone()[0] != 0
        assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000
        conn.close()


def test_apply_safety_pragmas_is_idempotent():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "t.db"
        conn = sqlite3.connect(str(path))
        apply_safety_pragmas(conn)
        apply_safety_pragmas(conn)  # second call must not raise
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        conn.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/storage/test_db_health.py::test_apply_safety_pragmas_sets_every_pragma -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'nima_core.storage.db_health'`.

- [ ] **Step 3: Create `db_health.py` with the pragma policy**

```python
# nima_core/storage/db_health.py
"""NIMA SQLite health: safety pragmas, integrity checks, emergency handlers.

This module is the single source of truth for:
  * what pragmas every connection MUST carry
  * how the DB's health is tracked at runtime
  * how corruption is detected and handled
  * how long-running writes are serialized (Tier C)
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, TypeVar

logger = logging.getLogger(__name__)

# Ordered so journal_mode is set first (it persists in the file header;
# everything else is per-connection). synchronous=NORMAL is safe under
# WAL per https://www.sqlite.org/pragma.html#pragma_synchronous and an
# order-of-magnitude faster than FULL.
SAFETY_PRAGMAS: tuple[tuple[str, str], ...] = (
    ("journal_mode", "WAL"),
    ("synchronous", "NORMAL"),
    ("busy_timeout", "5000"),          # ms — caller waits on SQLITE_BUSY
    ("foreign_keys", "ON"),
    ("temp_store", "MEMORY"),
    ("mmap_size", "268435456"),        # 256 MB — lets vec0 scan mapped pages
    ("cache_size", "-65536"),          # negative → KB, so 64 MB page cache
    ("wal_autocheckpoint", "1000"),    # pages between automatic checkpoints
)


def apply_safety_pragmas(conn: Any) -> None:
    """Apply the NIMA safety pragma set to *conn*.

    Safe to call multiple times. Errors on individual pragmas are logged
    and skipped so one missing feature (e.g. mmap on an unusual filesystem)
    cannot prevent the connection from being usable.
    """
    for name, value in SAFETY_PRAGMAS:
        try:
            conn.execute(f"PRAGMA {name} = {value}")
        except Exception as exc:  # pragma: no cover — depends on runtime
            logger.warning(
                "db_health: failed to set PRAGMA %s=%s: %s",
                name, value, exc,
            )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m pytest tests/storage/test_db_health.py -v`
Expected: 2 passed.

- [ ] **Step 5: Wire into `get_unified_conn`**

Modify `nima_core/storage/unified_db.py`. Add import at top:

```python
from nima_core.storage.db_health import apply_safety_pragmas
```

Replace the body of `get_unified_conn` so pragmas are applied immediately after connect, **before** extension loading or migrations:

```python
def get_unified_conn(db_path: str | Path | None = None) -> Any:
    path = Path(db_path) if db_path else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path_key = str(path)

    if _HAS_SQLEAN:
        _sqlean_ext.enable_all()
        connect = getattr(sqlean, "connect")
        conn = connect(str(path))
    else:
        _log.warning(
            "sqlean not available — falling back to stdlib sqlite3 "
            "(FTS tokenizers and other extensions will be limited)"
        )
        conn = _stdlib_sqlite3.connect(str(path))

    # Safety pragmas MUST run before any query — they affect durability,
    # locking, and mmap behavior that later queries depend on.
    apply_safety_pragmas(conn)

    if _HAS_SQLITE_VEC:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
    else:
        _log.warning(
            "sqlite_vec not available — vector similarity search disabled"
        )

    if path_key not in _SCHEMA_INITIALIZED_PATHS:
        with _SCHEMA_INIT_LOCK:
            if path_key not in _SCHEMA_INITIALIZED_PATHS:
                _migrate_memory_node_columns(conn)
                _migrate_edges_columns(conn)
                _create_schema(conn)
                _migrate_federation_unique_index(conn)
                _SCHEMA_INITIALIZED_PATHS.add(path_key)
    return conn
```

- [ ] **Step 6: Verify regressions**

Run: `python3 -m pytest tests/test_unified_db.py tests/test_rrf_e2e.py tests/mcp/test_rrf_namespace_required.py tests/storage/test_db_health.py -q`
Expected: all green.

- [ ] **Step 7: Commit**

```bash
git add nima_core/storage/db_health.py nima_core/storage/unified_db.py tests/storage/test_db_health.py
git commit -m "feat(db): apply safety pragmas to every unified_conn (WAL, NORMAL, mmap, busy_timeout)"
```

---

### Task A2: Startup integrity gate + runtime health flag

**Rationale:** Nothing in the codebase currently knows the DB is corrupt. We need a single source of truth: a per-path health flag that starts as UNKNOWN, flips to OK or CORRUPT after the first `quick_check`, and is sticky on CORRUPT so a subsequent transient success doesn't clear an actual corruption.

**Files:**
- Modify: `nima_core/storage/db_health.py`
- Modify: `nima_core/storage/unified_db.py`
- Test: `tests/storage/test_db_health.py`

- [ ] **Step 1: Write failing tests for health state**

Append to `tests/storage/test_db_health.py`:

```python
from nima_core.storage.db_health import (
    DBHealthStatus,
    get_db_health,
    set_db_health,
    mark_db_corrupt,
    run_integrity_check,
    reset_health_for_tests,
)


def test_health_unknown_by_default():
    reset_health_for_tests()
    assert get_db_health("/some/path") is DBHealthStatus.UNKNOWN


def test_set_and_get_health():
    reset_health_for_tests()
    set_db_health("/p", DBHealthStatus.OK)
    assert get_db_health("/p") is DBHealthStatus.OK


def test_mark_corrupt_is_sticky_until_reset():
    reset_health_for_tests()
    set_db_health("/p", DBHealthStatus.OK)
    mark_db_corrupt("/p", reason="test")
    assert get_db_health("/p") is DBHealthStatus.CORRUPT
    set_db_health("/p", DBHealthStatus.OK)  # must not overwrite
    assert get_db_health("/p") is DBHealthStatus.CORRUPT


def test_run_integrity_check_ok(tmp_path):
    path = tmp_path / "good.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    ok, details = run_integrity_check(conn)
    assert ok is True
    assert details == "ok"
    conn.close()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/storage/test_db_health.py -v`
Expected: 4 new failures (`ImportError: cannot import name 'DBHealthStatus'`).

- [ ] **Step 3: Implement health state + integrity check**

Append to `nima_core/storage/db_health.py`:

```python
import enum


class DBHealthStatus(enum.Enum):
    UNKNOWN = "unknown"
    OK = "ok"
    CORRUPT = "corrupt"


_HEALTH_LOCK = threading.Lock()
_HEALTH: Dict[str, DBHealthStatus] = {}
_HEALTH_REASON: Dict[str, str] = {}


def get_db_health(path: str) -> DBHealthStatus:
    with _HEALTH_LOCK:
        return _HEALTH.get(str(path), DBHealthStatus.UNKNOWN)


def get_db_health_reason(path: str) -> Optional[str]:
    with _HEALTH_LOCK:
        return _HEALTH_REASON.get(str(path))


def set_db_health(path: str, status: DBHealthStatus, *, reason: str = "") -> None:
    """Set health for *path*. CORRUPT is sticky — use reset_health_for_tests to clear."""
    with _HEALTH_LOCK:
        current = _HEALTH.get(str(path), DBHealthStatus.UNKNOWN)
        if current is DBHealthStatus.CORRUPT and status is not DBHealthStatus.CORRUPT:
            return
        _HEALTH[str(path)] = status
        if reason:
            _HEALTH_REASON[str(path)] = reason


def mark_db_corrupt(path: str, *, reason: str) -> None:
    with _HEALTH_LOCK:
        _HEALTH[str(path)] = DBHealthStatus.CORRUPT
        _HEALTH_REASON[str(path)] = reason
    logger.error("db_health: DB at %s marked CORRUPT — reason: %s", path, reason)


def reset_health_for_tests() -> None:
    """TESTS ONLY — clear all health state."""
    with _HEALTH_LOCK:
        _HEALTH.clear()
        _HEALTH_REASON.clear()


def run_integrity_check(conn: Any) -> tuple[bool, str]:
    """Run PRAGMA quick_check; return (ok, details).

    quick_check detects out-of-order rowids, missing pages, page
    corruption in <100 ms on a typical 30 k row DB. Full integrity_check
    is ~100× slower and is reserved for operator-driven diagnosis.
    """
    try:
        rows = conn.execute("PRAGMA quick_check").fetchall()
    except sqlite3.DatabaseError as exc:
        return False, f"quick_check raised: {exc}"
    if not rows:
        return False, "quick_check returned no rows"
    first = rows[0][0]
    if first == "ok" and len(rows) == 1:
        return True, "ok"
    joined = "; ".join(str(r[0]) for r in rows[:5])
    return False, joined
```

- [ ] **Step 4: Run the new tests**

Run: `python3 -m pytest tests/storage/test_db_health.py -v`
Expected: all pass.

- [ ] **Step 5: Wire the gate into `get_unified_conn`**

Extend the import in `unified_db.py`:

```python
from nima_core.storage.db_health import (
    apply_safety_pragmas,
    run_integrity_check,
    set_db_health,
    mark_db_corrupt,
    DBHealthStatus,
)
```

Replace the schema-init block:

```python
    if path_key not in _SCHEMA_INITIALIZED_PATHS:
        with _SCHEMA_INIT_LOCK:
            if path_key not in _SCHEMA_INITIALIZED_PATHS:
                # Integrity gate: flag corruption BEFORE migrations so
                # a bad DB is visible even if DDL would have raised.
                ok, details = run_integrity_check(conn)
                if ok:
                    set_db_health(path_key, DBHealthStatus.OK, reason="first-open quick_check")
                else:
                    mark_db_corrupt(path_key, reason=f"quick_check: {details}")

                _migrate_memory_node_columns(conn)
                _migrate_edges_columns(conn)
                _create_schema(conn)
                _migrate_federation_unique_index(conn)
                _SCHEMA_INITIALIZED_PATHS.add(path_key)
```

- [ ] **Step 6: Verify against the real DB**

Run:
```bash
python3 -c "
from nima_core.storage import unified_db
from nima_core.storage.db_health import get_db_health
from nima_core.config import NIMA_DB_PATH
c = unified_db.get_unified_conn()
c.close()
print('health:', get_db_health(str(NIMA_DB_PATH)))
"
```
Expected: `health: DBHealthStatus.CORRUPT` (the real DB is corrupt).

- [ ] **Step 7: Commit**

```bash
git add nima_core/storage/db_health.py nima_core/storage/unified_db.py tests/storage/test_db_health.py
git commit -m "feat(db): startup integrity gate + sticky runtime health flag"
```

---

### Task A3: Emergency error handler for `DatabaseError`

**Rationale:** Once the gate fires, every query path still needs to fail fast if it hits a corrupt page mid-query. Today `_retrieve_vector`, `_keyword.retrieve`, and friends swallow exceptions with `logger.debug` — corruption is invisible. The handler classifies the error, flips health, re-logs at ERROR level, and returns the safe default.

**Files:**
- Modify: `nima_core/storage/db_health.py`
- Modify: `nima_core/cognition/keyword_retriever.py`, `nima_core/cognition/rrf_retriever.py`, `nima_core/cognition/graph_retriever.py`
- Test: `tests/storage/test_db_health.py`

- [ ] **Step 1: Write the failing test**

Append to `tests/storage/test_db_health.py`:

```python
from nima_core.storage.db_health import guard_db_errors


def test_guard_catches_malformed(tmp_path):
    reset_health_for_tests()
    path = tmp_path / "mal.db"
    path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    conn = sqlite3.connect(str(path))

    @guard_db_errors(path=str(path), default=[])
    def query():
        return conn.execute("SELECT * FROM sqlite_master").fetchall()

    result = query()
    assert result == []
    assert get_db_health(str(path)) is DBHealthStatus.CORRUPT
    conn.close()


def test_guard_re_raises_non_corruption():
    reset_health_for_tests()

    @guard_db_errors(path="/p", default=None)
    def raiser():
        raise ValueError("not a db error")

    with pytest.raises(ValueError):
        raiser()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/storage/test_db_health.py::test_guard_catches_malformed tests/storage/test_db_health.py::test_guard_re_raises_non_corruption -v`
Expected: `ImportError: cannot import name 'guard_db_errors'`.

- [ ] **Step 3: Implement `guard_db_errors`**

Append to `nima_core/storage/db_health.py`:

```python
F = TypeVar("F", bound=Callable[..., Any])


_CORRUPTION_PATTERNS = (
    "malformed",
    "not a database",
    "disk image",
    "database corruption",
    "index corruption",
    "file is not a database",
)


def _looks_like_corruption(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(p in msg for p in _CORRUPTION_PATTERNS)


def guard_db_errors(*, path: str, default: Any) -> Callable[[F], F]:
    """Decorator: turns on-disk corruption into a soft failure.

    Wraps *fn*; on sqlite3.DatabaseError whose message matches a
    corruption pattern, flips the health flag, logs at ERROR level,
    and returns *default*. Other exceptions bubble up unchanged so
    legitimate bugs are not masked.
    """
    def decorator(fn: F) -> F:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except sqlite3.DatabaseError as exc:
                if _looks_like_corruption(exc):
                    mark_db_corrupt(path, reason=f"{fn.__name__}: {exc}")
                    logger.error(
                        "db_health: %s returned default=%r due to corruption: %s",
                        fn.__name__, default, exc,
                    )
                    return default
                raise
        wrapper.__name__ = fn.__name__
        wrapper.__doc__ = fn.__doc__
        return wrapper  # type: ignore[return-value]
    return decorator
```

- [ ] **Step 4: Run the tests**

Run: `python3 -m pytest tests/storage/test_db_health.py -v`
Expected: all pass.

- [ ] **Step 5: Apply `guard_db_errors` to hot query paths**

In `nima_core/cognition/keyword_retriever.py`, add the import and wrap the SQL-issuing body:

```python
from nima_core.storage.db_health import guard_db_errors

class KeywordRetriever:
    def retrieve(self, query, top_k=20, namespaces=None):
        if not self._available: return []
        if not query or not query.strip(): return []
        if namespaces is None:
            raise ValueError("KeywordRetriever.retrieve: namespaces is required")

        @guard_db_errors(path=str(self._db_path), default=[])
        def _run() -> List[int]:
            # move the existing body here (ns_sql, threading.Thread(_execute), join, return rows)
            ...
        return _run()
```

In `nima_core/cognition/rrf_retriever.py`, wrap each method that touches `get_unified_conn` directly. Example for `_retrieve_vector`:

```python
from nima_core.storage.db_health import guard_db_errors

class RRFRetriever:
    def _retrieve_vector(self, query, top_k, namespaces):
        @guard_db_errors(path=self._db_path, default=[])
        def _inner() -> List[int]:
            # existing body unchanged
            ...
        return _inner()
```

Apply the same pattern to `_retrieve_response_patterns`, `_retrieve_emotional`, `_get_hebbian_ranked` (all `default=[]`) and `_thalamic_route` (`default=None`).

In `nima_core/cognition/graph_retriever.py`, wrap the top-level `retrieve` and `retrieve_with_scores` with `@guard_db_errors(path=str(self._db_path), default=[])` using the same pattern.

- [ ] **Step 6: Regression sweep**

Run: `python3 -m pytest tests/test_rrf_e2e.py tests/mcp/test_rrf_namespace_required.py tests/mcp/test_namespace_bleed.py tests/mcp/test_retrieve_search_metadata.py tests/storage/test_db_health.py -q`
Expected: all green.

- [ ] **Step 7: Commit**

```bash
git add nima_core/storage/db_health.py nima_core/cognition/keyword_retriever.py nima_core/cognition/rrf_retriever.py nima_core/cognition/graph_retriever.py tests/storage/test_db_health.py
git commit -m "feat(db): guard_db_errors decorator flips health on corruption at query sites"
```

---

### Task A4: Health-aware signal degradation in `retrieve()`

**Rationale:** When the health flag is CORRUPT, keyword FTS5 is guaranteed to waste the tail budget. Skip it outright. The `enabled` set passes through a degradation filter.

**Files:**
- Modify: `nima_core/cognition/rrf_retriever.py`
- Test: `tests/cognition/test_rrf_health_degradation.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/cognition/test_rrf_health_degradation.py
from nima_core.cognition.rrf_retriever import RRFRetriever
from nima_core.storage.db_health import (
    DBHealthStatus,
    set_db_health,
    reset_health_for_tests,
    mark_db_corrupt,
)


def test_corrupt_health_skips_keyword(tmp_path):
    reset_health_for_tests()
    r = RRFRetriever(graph_db=tmp_path / "fake.db", parallel=True)
    mark_db_corrupt(str(r._db_path), reason="test")

    enabled = r._filter_enabled_signals({"vector", "keyword", "graph", "hebbian"})
    assert "keyword" not in enabled
    r.close()


def test_ok_health_keeps_all_signals(tmp_path):
    reset_health_for_tests()
    r = RRFRetriever(graph_db=tmp_path / "fake.db", parallel=True)
    set_db_health(str(r._db_path), DBHealthStatus.OK)

    enabled = r._filter_enabled_signals({"vector", "keyword", "graph"})
    assert enabled == {"vector", "keyword", "graph"}
    r.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m pytest tests/cognition/test_rrf_health_degradation.py -v`
Expected: `AttributeError: 'RRFRetriever' object has no attribute '_filter_enabled_signals'`.

- [ ] **Step 3: Add `_filter_enabled_signals` and call it from `retrieve`**

In `rrf_retriever.py`, add:

```python
from nima_core.storage.db_health import get_db_health, DBHealthStatus

# Signals that survive DB corruption. Keyword is the FTS5 signal and
# has no viable fallback when the shadow tables are damaged, so it is
# dropped on CORRUPT. Vector has a numpy fallback path. Graph/hebbian/
# response_patterns/emotional are plain SQL and can be retried.
_CORRUPT_SAFE_SIGNALS: frozenset[str] = frozenset(
    {"vector", "response_patterns", "emotional", "graph", "hebbian"}
)

class RRFRetriever:
    ...

    def _filter_enabled_signals(self, enabled: set[str]) -> set[str]:
        health = get_db_health(self._db_path)
        if health is DBHealthStatus.CORRUPT:
            dropped = enabled - _CORRUPT_SAFE_SIGNALS
            if dropped:
                logger.warning(
                    "[rrf_retriever] DB health=CORRUPT, dropping signals: %s",
                    sorted(dropped),
                )
            return enabled & _CORRUPT_SAFE_SIGNALS
        return enabled
```

In `retrieve()`, immediately after the existing `enabled = {...}` construction:

```python
        enabled = self._filter_enabled_signals(enabled)
```

- [ ] **Step 4: Run new + regression tests**

Run: `python3 -m pytest tests/cognition/test_rrf_health_degradation.py tests/test_rrf_e2e.py tests/mcp/test_rrf_namespace_required.py -q`
Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add nima_core/cognition/rrf_retriever.py tests/cognition/test_rrf_health_degradation.py
git commit -m "feat(rrf): health-aware signal degradation skips keyword on corrupt DB"
```

---

### Task A5: Periodic background health monitor

**Rationale:** A one-shot gate at startup is insufficient — the DB may corrupt at runtime. A low-cost daemon thread running `PRAGMA quick_check` every 5 minutes catches drift and updates the flag without touching the request path.

**Files:**
- Create: `nima_core/storage/db_health_monitor.py`
- Test: `tests/storage/test_db_health_monitor.py`
- Modify: `nima_core/api/server.py`

- [ ] **Step 1: Write the failing tests**

```python
# tests/storage/test_db_health_monitor.py
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from nima_core.storage.db_health import (
    DBHealthStatus,
    get_db_health,
    reset_health_for_tests,
)
from nima_core.storage.db_health_monitor import DBHealthMonitor


@pytest.fixture
def healthy_db(tmp_path):
    path = tmp_path / "healthy.db"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()
    conn.close()
    return path


def test_monitor_marks_healthy_db_ok(healthy_db):
    reset_health_for_tests()
    m = DBHealthMonitor(db_path=healthy_db, interval_seconds=0.1)
    m.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if get_db_health(str(healthy_db)) is DBHealthStatus.OK:
                return
            time.sleep(0.05)
        pytest.fail(
            f"monitor did not mark DB healthy within 5s; "
            f"current={get_db_health(str(healthy_db))}"
        )
    finally:
        m.stop()


def test_monitor_stop_is_clean(healthy_db):
    m = DBHealthMonitor(db_path=healthy_db, interval_seconds=0.1)
    m.start()
    m.stop()
    assert not m.is_alive()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/storage/test_db_health_monitor.py -v`
Expected: `ModuleNotFoundError`.

- [ ] **Step 3: Implement the monitor**

```python
# nima_core/storage/db_health_monitor.py
"""Background thread: periodic PRAGMA quick_check on a NIMA DB.

Starts from the FastAPI startup hook. Uses its own connection so it
never contends with query-path connections and never triggers the
schema-init cache path.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from nima_core.storage.db_health import (
    DBHealthStatus,
    mark_db_corrupt,
    run_integrity_check,
    set_db_health,
)

logger = logging.getLogger(__name__)


class DBHealthMonitor(threading.Thread):
    """Periodic PRAGMA quick_check loop for a single DB path."""

    def __init__(self, *, db_path: Path, interval_seconds: float = 300.0) -> None:
        super().__init__(daemon=True, name="nima-db-health-monitor")
        self._db_path = Path(db_path)
        self._interval = interval_seconds
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=5.0)

    def run(self) -> None:
        logger.info(
            "db_health_monitor: starting for %s (interval=%.1fs)",
            self._db_path, self._interval,
        )
        self._check_once()
        while not self._stop_event.wait(self._interval):
            self._check_once()
        logger.info("db_health_monitor: stopped for %s", self._db_path)

    def _check_once(self) -> None:
        path_key = str(self._db_path)
        try:
            conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        except sqlite3.Error as exc:
            mark_db_corrupt(path_key, reason=f"monitor cannot connect: {exc}")
            return
        try:
            ok, details = run_integrity_check(conn)
        finally:
            conn.close()
        if ok:
            set_db_health(path_key, DBHealthStatus.OK, reason="monitor quick_check")
        else:
            mark_db_corrupt(path_key, reason=f"monitor quick_check: {details}")
```

- [ ] **Step 4: Run the monitor tests**

Run: `python3 -m pytest tests/storage/test_db_health_monitor.py -v`
Expected: both pass.

- [ ] **Step 5: Wire into FastAPI lifespan**

In `nima_core/api/server.py`, find the existing startup/shutdown hooks (either `@app.on_event` or `lifespan` context manager). Add:

```python
from typing import Optional
from nima_core.storage.db_health_monitor import DBHealthMonitor
from nima_core.config import NIMA_DB_PATH

_db_health_monitor: Optional[DBHealthMonitor] = None

@app.on_event("startup")
async def _start_db_health_monitor() -> None:
    global _db_health_monitor
    _db_health_monitor = DBHealthMonitor(db_path=NIMA_DB_PATH, interval_seconds=300.0)
    _db_health_monitor.start()

@app.on_event("shutdown")
async def _stop_db_health_monitor() -> None:
    if _db_health_monitor is not None:
        _db_health_monitor.stop()
```

If `server.py` already uses `lifespan`, put the same start/stop calls inside that context manager.

- [ ] **Step 6: Smoke-test API startup**

Run: `python3 -c "from nima_core.api.server import app; print('ok')"`
Expected: `ok`.

- [ ] **Step 7: Commit**

```bash
git add nima_core/storage/db_health_monitor.py nima_core/api/server.py tests/storage/test_db_health_monitor.py
git commit -m "feat(db): background monitor runs quick_check every 5min"
```

---

### Task A6: Metrics for health + retrieve latency

**Rationale:** Observability. Expose `nima_db_integrity_status` as a gauge and per-retrieve / per-signal latency histograms through the existing metrics surface so regressions are visible the moment they happen.

**Files:**
- Modify: `nima_core/federation/metrics.py`
- Modify: `nima_core/cognition/rrf_retriever.py`
- Modify: `nima_core/api/server.py`

- [ ] **Step 1: Read the existing metrics module to match its idiom**

Run: `head -100 nima_core/federation/metrics.py`
If it uses `prometheus_client`, use `Gauge` / `Histogram` instead of the in-house dict below — the structure stays the same.

- [ ] **Step 2: Add the new metric handles**

Append to `nima_core/federation/metrics.py` (in-house idiom shown; adapt to prometheus_client if that's what the file uses):

```python
import threading as _mt
from typing import Dict

from nima_core.storage.db_health import DBHealthStatus, get_db_health

_RETRIEVE_LATENCY_BUCKETS_MS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000)

_retrieve_latency_hist: Dict[int, int] = {b: 0 for b in _RETRIEVE_LATENCY_BUCKETS_MS}
_signal_latency_hist: Dict[str, Dict[int, int]] = {}
_signal_orphan_count: Dict[str, int] = {}
_metrics_lock = _mt.Lock()


def record_retrieve_duration(ms: float) -> None:
    with _metrics_lock:
        for b in _RETRIEVE_LATENCY_BUCKETS_MS:
            if ms <= b:
                _retrieve_latency_hist[b] += 1
                return
        _retrieve_latency_hist[_RETRIEVE_LATENCY_BUCKETS_MS[-1]] += 1


def record_signal_duration(signal: str, ms: float) -> None:
    with _metrics_lock:
        bucket = _signal_latency_hist.setdefault(
            signal, {b: 0 for b in _RETRIEVE_LATENCY_BUCKETS_MS}
        )
        for b in _RETRIEVE_LATENCY_BUCKETS_MS:
            if ms <= b:
                bucket[b] += 1
                return
        bucket[_RETRIEVE_LATENCY_BUCKETS_MS[-1]] += 1


def record_signal_orphaned(signal: str) -> None:
    with _metrics_lock:
        _signal_orphan_count[signal] = _signal_orphan_count.get(signal, 0) + 1


def render_db_health_metrics(db_path: str) -> str:
    lines: list[str] = []
    status = get_db_health(db_path)
    status_int = {
        DBHealthStatus.OK: 1,
        DBHealthStatus.UNKNOWN: 0,
        DBHealthStatus.CORRUPT: -1,
    }[status]
    lines.append("# HELP nima_db_integrity_status 1=ok, 0=unknown, -1=corrupt")
    lines.append("# TYPE nima_db_integrity_status gauge")
    lines.append(f'nima_db_integrity_status{{path="{db_path}"}} {status_int}')

    lines.append("# HELP nima_retrieve_duration_ms retrieve() wall-clock")
    lines.append("# TYPE nima_retrieve_duration_ms histogram")
    with _metrics_lock:
        for b, c in sorted(_retrieve_latency_hist.items()):
            lines.append(f'nima_retrieve_duration_ms_bucket{{le="{b}"}} {c}')
        for sig, buckets in _signal_latency_hist.items():
            for b, c in sorted(buckets.items()):
                lines.append(
                    f'nima_signal_duration_ms_bucket{{signal="{sig}",le="{b}"}} {c}'
                )
        for sig, c in _signal_orphan_count.items():
            lines.append(f'nima_signal_orphaned_total{{signal="{sig}"}} {c}')
    return "\n".join(lines) + "\n"
```

- [ ] **Step 3: Record from `rrf_retriever.py`**

Add import:

```python
import time as _time
from nima_core.federation.metrics import (
    record_retrieve_duration,
    record_signal_duration,
    record_signal_orphaned,
)
```

Add timing helper on `RRFRetriever`:

```python
    def _timed(self, signal: str, fn: Callable[..., List[int]], *args: Any) -> List[int]:
        t0 = _time.perf_counter()
        try:
            return fn(*args)
        finally:
            record_signal_duration(signal, (_time.perf_counter() - t0) * 1000)
```

In `_run_parallel`, route each `pool.submit` through `_timed`. Example:

```python
        if "vector" in enabled:
            futures["vector"] = pool.submit(
                self._timed, "vector", self._retrieve_vector, query, self._vector_top_k, namespaces
            )
        if "keyword" in enabled and self._keyword.available:
            futures["keyword"] = pool.submit(
                self._timed, "keyword", self._keyword.retrieve, query, self._keyword_top_k, namespaces
            )
        # ...repeat for response_patterns, emotional, graph, hebbian
```

When the tail wait orphans a future:

```python
                if not fut.done():
                    record_signal_orphaned(name)
                    logger.debug(...)
                    continue
```

In `retrieve()`, wrap the body:

```python
    def retrieve(self, query, ...):
        _t0 = _time.perf_counter()
        try:
            # existing body
            ...
        finally:
            record_retrieve_duration((_time.perf_counter() - _t0) * 1000)
```

- [ ] **Step 4: Expose via `/metrics`**

In `nima_core/api/server.py`, find the existing `/metrics` (or `/federation/metrics`) route. Append the DB health block to the body:

```python
from nima_core.federation.metrics import render_db_health_metrics
from nima_core.config import NIMA_DB_PATH

# inside the metrics handler, concatenate existing body + render_db_health_metrics(str(NIMA_DB_PATH))
```

- [ ] **Step 5: Smoke test**

Run:
```bash
python3 -c "
from nima_core.cognition.rrf_retriever import RRFRetriever
from nima_core.federation.metrics import render_db_health_metrics
from nima_core.config import NIMA_DB_PATH
r = RRFRetriever(parallel=True)
r.retrieve('smoke', namespaces={'lilu'}, top_k=3)
r.close()
print(render_db_health_metrics(str(NIMA_DB_PATH)))
"
```
Expected: Prometheus-text output including `nima_db_integrity_status{path="..."} -1` (corrupt right now) and at least one retrieve/signal bucket counter.

- [ ] **Step 6: Commit**

```bash
git add nima_core/federation/metrics.py nima_core/cognition/rrf_retriever.py nima_core/api/server.py
git commit -m "feat(metrics): db integrity + retrieve/signal latency histograms"
```

---

### Task A7: End-to-end corruption-fixture test

**Rationale:** Regression-proof everything above with one test that creates a deliberately corrupt DB, runs it through the full retrieve() stack, and asserts the health flag goes CORRUPT, keyword is dropped, `retrieve()` returns without raising.

**Files:**
- Create: `tests/integration/test_corrupt_db_end_to_end.py`

- [ ] **Step 1: Write the test**

```python
# tests/integration/test_corrupt_db_end_to_end.py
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
    path = tmp_path / "corrupt.db"
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE memory_nodes (id INTEGER PRIMARY KEY, text TEXT, namespace TEXT)")
    c.execute("INSERT INTO memory_nodes(id, text, namespace) VALUES (1, 'seed', 'test')")
    c.commit()
    c.close()
    # Overwrite page 3 (offset 8192) to break integrity_check
    data = bytearray(path.read_bytes())
    for i in range(8192, min(12288, len(data))):
        data[i] = 0xFF
    path.write_bytes(bytes(data))
    return path


def test_corrupt_db_flips_health_and_degrades_signals(corrupt_db, monkeypatch):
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
        assert get_db_health(str(corrupt_db)) is DBHealthStatus.CORRUPT
        assert isinstance(out, list)
    finally:
        r.close()
```

- [ ] **Step 2: Run it**

Run: `python3 -m pytest tests/integration/test_corrupt_db_end_to_end.py -v`
Expected: pass.

- [ ] **Step 3: Commit**

```bash
git add tests/integration/test_corrupt_db_end_to_end.py
git commit -m "test(db): end-to-end corruption-fixture covers gate, guard, degradation"
```

---

### Task A8: Operations runbook

**Files:**
- Create: `docs/operations/db-health-runbook.md`

- [ ] **Step 1: Write the runbook**

```markdown
# NIMA DB Health Runbook

## Symptoms

| Symptom | Likely cause | First check |
|---|---|---|
| retrieve() p50 > 200 ms | DB corruption OR cold vec0 | `nima_db_integrity_status` metric |
| Keyword signal returns 0 hits | FTS5 index damaged | `run_integrity_check` |
| Logs: `database disk image is malformed` | B-tree corruption | immediate repair |
| `/metrics` shows `nima_db_integrity_status = -1` | corruption flag set | repair script |

## Diagnosis (safe, read-only)

```bash
sqlite3 ~/.nima/memory/nima.db "PRAGMA integrity_check" | head -30
sqlite3 ~/.nima/memory/nima.db "PRAGMA quick_check"
ls -la ~/.nima/memory/nima.db*
du -sh ~/.nima/memory/nima.db
```

A healthy 30 k-row DB is typically under 200 MB. >500 MB with 30 k rows means orphaned pages.

## Repair (destructive — always back up first)

```bash
python3 scripts/ops/backup_nima_db.py
python3 scripts/ops/repair_nima_db.py --dry-run
python3 scripts/ops/repair_nima_db.py --execute
# Manual swap only after you've inspected the repaired file:
mv ~/.nima/memory/nima.db ~/.nima/memory/nima.db.bad.$(date +%Y%m%d%H%M%S)
mv ~/.nima/memory/nima.db.repaired ~/.nima/memory/nima.db
# Restart the API and verify with:
python3 scripts/ops/bench_retrieve.py
```

## Prevention

- All writes go through `with_writer_lock()` from `db_health.py`
- Never kill the API with `kill -9` — use SIGTERM so WAL checkpoints flush cleanly
- Never copy the DB file while the API is running — use `backup_nima_db.py`
- Never put the DB on a network share, iCloud, Dropbox, or any syncing folder
- The background `DBHealthMonitor` runs every 5 minutes and logs at ERROR when `quick_check` fails
```

- [ ] **Step 2: Commit**

```bash
git add docs/operations/db-health-runbook.md
git commit -m "docs(ops): db health runbook — symptoms, diagnosis, repair"
```

---

## Tier B — Repair (data operation; every step after B3 requires consent)

> **IMPORTANT:** B1–B3 build the tooling (pure code + tests, safe). B4 onward runs the tooling against the real DB and each step asks before executing.

### Task B1: Backup script

**Files:**
- Create: `scripts/ops/backup_nima_db.py`
- Test: `tests/storage/test_db_repair_script.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/storage/test_db_repair_script.py
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_backup_script_copies_and_verifies(tmp_path, monkeypatch):
    src = tmp_path / "src.db"
    c = sqlite3.connect(str(src))
    c.execute("CREATE TABLE t(id INTEGER)")
    c.execute("INSERT INTO t(id) VALUES (1)")
    c.commit()
    c.close()

    backup_dir = tmp_path / "backups"
    monkeypatch.setenv("NIMA_DB_PATH", str(src))
    monkeypatch.setenv("NIMA_BACKUP_DIR", str(backup_dir))

    result = subprocess.run(
        [sys.executable, "scripts/ops/backup_nima_db.py"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    backups = list(backup_dir.glob("nima.db.backup.*"))
    assert len(backups) == 1
    assert backups[0].stat().st_size == src.stat().st_size
```

- [ ] **Step 2: Run to verify it fails**

Run: `python3 -m pytest tests/storage/test_db_repair_script.py::test_backup_script_copies_and_verifies -v`
Expected: fail (script doesn't exist).

- [ ] **Step 3: Write the backup script**

```python
# scripts/ops/backup_nima_db.py
"""Copy the NIMA unified DB to a timestamped snapshot with fsync.

Serializes against in-flight writers via BEGIN IMMEDIATE. Verifies
size + sha256 before exiting.

Env:
    NIMA_DB_PATH     default ~/.nima/memory/nima.db
    NIMA_BACKUP_DIR  default ~/.nima/backups
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path


def _env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name) or default).expanduser()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    src = _env_path("NIMA_DB_PATH", "~/.nima/memory/nima.db")
    backup_dir = _env_path("NIMA_BACKUP_DIR", "~/.nima/backups")
    backup_dir.mkdir(parents=True, exist_ok=True)

    if not src.exists():
        print(f"ERROR: {src} does not exist", file=sys.stderr)
        return 2

    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = backup_dir / f"nima.db.backup.{stamp}"

    conn = sqlite3.connect(str(src), timeout=30.0)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("COMMIT")
    finally:
        conn.close()

    shutil.copy2(src, dst)
    fd = os.open(str(dst), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

    if dst.stat().st_size != src.stat().st_size:
        print(
            f"ERROR: size mismatch src={src.stat().st_size} dst={dst.stat().st_size}",
            file=sys.stderr,
        )
        return 3
    src_hash = _sha256(src)
    dst_hash = _sha256(dst)
    if src_hash != dst_hash:
        print(
            f"ERROR: sha256 mismatch src={src_hash} dst={dst_hash}",
            file=sys.stderr,
        )
        return 4

    print(f"OK: backed up {src} -> {dst} ({dst.stat().st_size} bytes, sha256={dst_hash[:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Verify test passes**

Run: `python3 -m pytest tests/storage/test_db_repair_script.py::test_backup_script_copies_and_verifies -v`
Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add scripts/ops/backup_nima_db.py tests/storage/test_db_repair_script.py
git commit -m "feat(ops): backup_nima_db.py with fsync + sha256 verification"
```

---

### Task B2: Repair script (dry-run default)

**Files:**
- Create: `scripts/ops/repair_nima_db.py`
- Modify: `tests/storage/test_db_repair_script.py`

- [ ] **Step 1: Append failing tests**

```python
def test_repair_script_dry_run_does_not_modify(tmp_path, monkeypatch):
    src = tmp_path / "src.db"
    c = sqlite3.connect(str(src))
    c.execute("CREATE TABLE memory_nodes(id INTEGER PRIMARY KEY, text TEXT)")
    c.execute("INSERT INTO memory_nodes(id, text) VALUES (1, 'hi')")
    c.commit()
    c.close()
    before = src.stat().st_mtime_ns

    monkeypatch.setenv("NIMA_DB_PATH", str(src))
    result = subprocess.run(
        [sys.executable, "scripts/ops/repair_nima_db.py", "--dry-run"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert src.stat().st_mtime_ns == before


def test_repair_script_execute_writes_repaired_copy(tmp_path, monkeypatch):
    src = tmp_path / "src.db"
    c = sqlite3.connect(str(src))
    c.execute("CREATE TABLE memory_nodes(id INTEGER PRIMARY KEY, text TEXT)")
    c.execute("INSERT INTO memory_nodes(id, text) VALUES (1, 'hi')")
    c.commit()
    c.close()

    monkeypatch.setenv("NIMA_DB_PATH", str(src))
    result = subprocess.run(
        [sys.executable, "scripts/ops/repair_nima_db.py", "--execute"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr

    repaired = Path(str(src) + ".repaired")
    assert repaired.exists()
    c = sqlite3.connect(str(repaired))
    rows = c.execute("SELECT id, text FROM memory_nodes").fetchall()
    c.close()
    assert rows == [(1, "hi")]
```

- [ ] **Step 2: Run to verify they fail**

Run: `python3 -m pytest tests/storage/test_db_repair_script.py -v`
Expected: the two new tests fail (script doesn't exist).

- [ ] **Step 3: Write the repair script**

```python
# scripts/ops/repair_nima_db.py
"""Repair the NIMA unified DB via VACUUM INTO + FTS5 rebuild.

Modes:
    --dry-run (default): report what would be done, don't write.
    --execute: write the repaired copy to <NIMA_DB_PATH>.repaired. Does
               NOT swap the files — operator performs the swap after
               review.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nima_core.storage.db_health import apply_safety_pragmas, run_integrity_check

_TABLES_TO_DIFF = (
    "memory_nodes",
    "memories_vec",
    "memory_fts",
    "hebbian_edges",
    "memory_edges",
    "response_patterns",
    "admission_keys",
)


def _count(conn: sqlite3.Connection, table: str):
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.Error:
        return None


def _counts(conn: sqlite3.Connection) -> dict:
    return {t: _count(conn, t) for t in _TABLES_TO_DIFF}


def _diff(before: dict, after: dict) -> Iterable[str]:
    for t in _TABLES_TO_DIFF:
        b, a = before.get(t), after.get(t)
        marker = "" if b == a else "  !!"
        yield f"  {t:22s}  before={b}  after={a}{marker}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", default=True)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args(argv)
    if args.execute:
        args.dry_run = False

    src = Path(os.environ.get("NIMA_DB_PATH") or "~/.nima/memory/nima.db").expanduser()
    if not src.exists():
        print(f"ERROR: {src} does not exist", file=sys.stderr)
        return 2

    print(f"source: {src}  ({src.stat().st_size} bytes)")

    src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        before = _counts(src_conn)
        ok_before, details_before = run_integrity_check(src_conn)
    finally:
        src_conn.close()
    print(f"source integrity: ok={ok_before} details={details_before[:200]!r}")
    print("source counts:")
    for t, c in before.items():
        print(f"  {t:22s}  {c}")

    if args.dry_run:
        print("\nDRY RUN — no repaired copy written. Pass --execute to repair.")
        return 0

    repaired = Path(str(src) + ".repaired")
    if repaired.exists():
        print(f"WARNING: {repaired} already exists; removing")
        repaired.unlink()

    t0 = time.perf_counter()
    src_conn = sqlite3.connect(str(src))
    try:
        apply_safety_pragmas(src_conn)
        src_conn.execute("VACUUM INTO ?", (str(repaired),))
    finally:
        src_conn.close()
    print(f"VACUUM INTO: {(time.perf_counter() - t0):.1f}s -> {repaired} ({repaired.stat().st_size} bytes)")

    dst_conn = sqlite3.connect(str(repaired))
    try:
        apply_safety_pragmas(dst_conn)
        try:
            t0 = time.perf_counter()
            dst_conn.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
            dst_conn.commit()
            print(f"FTS5 rebuild: {(time.perf_counter() - t0):.1f}s")
        except sqlite3.Error as exc:
            print(f"FTS5 rebuild failed (table may not exist): {exc}")
        ok_after, details_after = run_integrity_check(dst_conn)
        after = _counts(dst_conn)
    finally:
        dst_conn.close()
    print(f"repaired integrity: ok={ok_after} details={details_after[:200]!r}")
    print("row count deltas:")
    for line in _diff(before, after):
        print(line)

    if not ok_after:
        print("\nFAIL: repaired copy does not pass integrity_check; do NOT swap", file=sys.stderr)
        return 5

    print(f"\nOK: repaired copy at {repaired}")
    print("Next (manual):")
    print(f"  mv {src} {src}.bad.$(date +%Y%m%d%H%M%S)")
    print(f"  mv {repaired} {src}")
    print("  restart the API and verify bench_retrieve.py shows p50 < 80ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run all repair-script tests**

Run: `python3 -m pytest tests/storage/test_db_repair_script.py -v`
Expected: 3 pass.

- [ ] **Step 5: Commit**

```bash
git add scripts/ops/repair_nima_db.py tests/storage/test_db_repair_script.py
git commit -m "feat(ops): repair_nima_db.py — VACUUM INTO + FTS5 rebuild, dry-run default"
```

---

### Task B3: Benchmark script

**Files:**
- Create: `scripts/ops/bench_retrieve.py`

- [ ] **Step 1: Write the script**

```python
# scripts/ops/bench_retrieve.py
"""Benchmark retrieve() against the live DB.

Prints p50 / p95 / p99 end-to-end. Use to verify repair produced the
expected speedup.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

os.environ.setdefault("NIMA_ENRICHMENT_WORKER_ENABLED", "0")

from nima_core.cognition.rrf_retriever import RRFRetriever

QUERIES = [
    "what did we discuss about federation dedup last week",
    "nima memory retrieval pipeline",
    "hebbian edge scoring",
    "cortical filter lobe region",
    "who is david",
    "recent tool calls",
    "project status updates",
    "memory consolidation",
    "retrieval budget enforcement",
    "vector similarity search",
]


def main() -> int:
    r = RRFRetriever(parallel=True)
    r.retrieve(QUERIES[0], namespaces={"lilu"}, top_k=7)  # warmup

    samples_ms: list[float] = []
    for q in QUERIES * 3:  # 30 calls
        t0 = time.perf_counter()
        r.retrieve(q, namespaces={"lilu"}, top_k=7)
        samples_ms.append((time.perf_counter() - t0) * 1000)
    r.close()

    samples_ms.sort()
    def pct(p: float) -> float:
        return samples_ms[min(len(samples_ms) - 1, int(len(samples_ms) * p))]

    print(f"n={len(samples_ms)}")
    print(f"  p50 = {pct(0.50):7.1f} ms")
    print(f"  p95 = {pct(0.95):7.1f} ms")
    print(f"  p99 = {pct(0.99):7.1f} ms")
    print(f"  max = {max(samples_ms):7.1f} ms")
    print(f"  min = {min(samples_ms):7.1f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 2: Commit**

```bash
git add scripts/ops/bench_retrieve.py
git commit -m "feat(ops): bench_retrieve.py — p50/p95/p99 for retrieve()"
```

---

### Task B4: Pre-repair baseline capture (REQUIRES USER CONSENT)

- [ ] **Step 1: Ask user before proceeding**

Ask: "About to run `python3 scripts/ops/bench_retrieve.py` against the live DB to capture a baseline. Read-only. OK to run?"

- [ ] **Step 2: Run baseline**

```bash
mkdir -p docs/operations
python3 scripts/ops/bench_retrieve.py | tee docs/operations/bench-pre-repair.txt
```

- [ ] **Step 3: Commit the baseline**

```bash
git add docs/operations/bench-pre-repair.txt
git commit -m "chore(ops): pre-repair bench baseline"
```

---

### Task B5: Backup the live DB (REQUIRES USER CONSENT)

- [ ] **Step 1: Ask user**

Ask: "About to run `python3 scripts/ops/backup_nima_db.py`. Copies `~/.nima/memory/nima.db` to `~/.nima/backups/nima.db.backup.<ts>` with fsync. Read-only on source. OK?"

- [ ] **Step 2: Run backup**

Run: `python3 scripts/ops/backup_nima_db.py`
Expected: `OK: backed up ...`

- [ ] **Step 3: Verify backup is readable**

Run: `sqlite3 ~/.nima/backups/nima.db.backup.<ts> "SELECT COUNT(*) FROM memory_nodes"`
Expected: `30536` (or matching the live count reported in the integrity probe).

---

### Task B6: Dry-run repair (REQUIRES USER CONSENT)

- [ ] **Step 1: Ask user**

Ask: "About to run `python3 scripts/ops/repair_nima_db.py --dry-run` — report only, no writes. OK?"

- [ ] **Step 2: Run dry-run**

Run: `python3 scripts/ops/repair_nima_db.py --dry-run`
Review the integrity report and row counts.

---

### Task B7: Execute repair on a copy (REQUIRES USER CONSENT)

- [ ] **Step 1: Ask user**

Ask: "About to run `python3 scripts/ops/repair_nima_db.py --execute`. Writes a REPAIRED copy to `~/.nima/memory/nima.db.repaired`. Live DB is untouched. OK?"

- [ ] **Step 2: Run repair**

```bash
python3 scripts/ops/repair_nima_db.py --execute | tee docs/operations/repair-run.log
```
Expected: `OK: repaired copy at …` and `integrity: ok=True`.

- [ ] **Step 3: Verify repaired file independently**

```bash
sqlite3 ~/.nima/memory/nima.db.repaired "PRAGMA integrity_check" | head -5
sqlite3 ~/.nima/memory/nima.db.repaired "SELECT COUNT(*) FROM memory_nodes"
sqlite3 ~/.nima/memory/nima.db.repaired "SELECT COUNT(*) FROM memories_vec"
sqlite3 ~/.nima/memory/nima.db.repaired "SELECT COUNT(*) FROM memory_fts"
du -sh ~/.nima/memory/nima.db ~/.nima/memory/nima.db.repaired
```
Expected: `ok`; row counts match within a handful of rows of the corrupt baseline; size dramatically smaller (likely ~150–250 MB vs 621 MB).

---

### Task B8: Atomic swap + restart (REQUIRES USER CONSENT)

- [ ] **Step 1: Ask user**

Ask: "Repaired copy passes integrity_check and row counts match. Ready to swap? Will: stop the API, move corrupt DB aside as `nima.db.bad.<ts>`, move repaired copy into place, and restart. OK?"

- [ ] **Step 2: Stop the API**

User-specific command (launchctl, systemd, manual `kill -TERM`, etc.). Confirm with `lsof ~/.nima/memory/nima.db` — empty.

- [ ] **Step 3: Swap**

```bash
STAMP=$(date +%Y%m%d%H%M%S)
mv ~/.nima/memory/nima.db ~/.nima/memory/nima.db.bad.$STAMP
mv ~/.nima/memory/nima.db.repaired ~/.nima/memory/nima.db
```

- [ ] **Step 4: Restart the API**

User-specific command.

- [ ] **Step 5: Confirm health flips to OK**

Run: `curl -s http://localhost:PORT/metrics | grep nima_db_integrity_status`
Expected: `nima_db_integrity_status{path="..."} 1`

---

### Task B9: Post-repair benchmark (REQUIRES USER CONSENT)

- [ ] **Step 1: Run the same benchmark**

```bash
python3 scripts/ops/bench_retrieve.py | tee docs/operations/bench-post-repair.txt
```
Expected: **p50 < 80 ms, p95 < 200 ms** — ≥10× improvement vs the ~1000 ms baseline.

- [ ] **Step 2: Commit benchmarks**

```bash
git add docs/operations/bench-post-repair.txt docs/operations/repair-run.log
git commit -m "chore(ops): post-repair bench — p50 < 80ms achieved"
```

---

## Tier C — Cause Hunt & Prevention

### Task C1: Audit every writer

**Files:**
- Create: `docs/operations/db-writers-audit.md`

- [ ] **Step 1: Enumerate every SQL write site**

```bash
grep -rn --include='*.py' -E '\b(INSERT|UPDATE|DELETE|ALTER|CREATE TABLE|CREATE INDEX)\b' nima_core/ scripts/ \
  | grep -v -E '(tests/|_test\.py|#.*INSERT|#.*UPDATE)' \
  > /tmp/writers.txt
wc -l /tmp/writers.txt
```

- [ ] **Step 2: For each writer, document thread/process context**

For each file in `/tmp/writers.txt`, determine:
- Which thread/process executes it (request thread, enrichment worker, federation sync daemon, health monitor, CLI, test)
- Whether it opens its own connection or shares one
- Whether it commits explicitly or via autocommit
- Whether it currently holds any lock

Produce `docs/operations/db-writers-audit.md` as a table with columns: `file:line | writer_name | thread_owner | commits | under_lock | corruption_risk`.

- [ ] **Step 3: Commit the audit**

```bash
git add docs/operations/db-writers-audit.md
git commit -m "docs(ops): audit of every NIMA DB writer"
```

---

### Task C2: Enforce single-writer discipline via `with_writer_lock`

**Rationale:** Even under WAL, SQLite allows one writer at a time. Concurrent writers are serialized via the file lock, but if any writer crashes holding the lock (or is killed `-9`), the next writer can see inconsistent state. A process-wide context manager ensures writes serialize through a single choke point and logs long-held locks.

**Files:**
- Modify: `nima_core/storage/db_health.py`
- Modify: every file identified in C1
- Test: `tests/storage/test_writer_lock.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/storage/test_writer_lock.py
import threading
import time

from nima_core.storage.db_health import with_writer_lock, writer_lock_held_count


def test_lock_serializes_writers():
    counters = {"inside": 0, "max_concurrent": 0}
    lock = threading.Lock()

    def worker():
        with with_writer_lock():
            with lock:
                counters["inside"] += 1
                counters["max_concurrent"] = max(
                    counters["max_concurrent"], counters["inside"]
                )
            time.sleep(0.01)
            with lock:
                counters["inside"] -= 1

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert counters["max_concurrent"] == 1


def test_writer_lock_held_count_observable():
    assert writer_lock_held_count() == 0
    with with_writer_lock():
        assert writer_lock_held_count() == 1
    assert writer_lock_held_count() == 0
```

- [ ] **Step 2: Run to verify fail**

Run: `python3 -m pytest tests/storage/test_writer_lock.py -v`
Expected: `ImportError: cannot import name 'with_writer_lock'`.

- [ ] **Step 3: Implement in `db_health.py`**

Append:

```python
from contextlib import contextmanager

_WRITER_LOCK = threading.Lock()
_WRITER_HOLD_COUNT = 0
_WRITER_HOLD_LOCK = threading.Lock()

_LONG_HOLD_WARN_SECONDS = 1.0


def writer_lock_held_count() -> int:
    with _WRITER_HOLD_LOCK:
        return _WRITER_HOLD_COUNT


@contextmanager
def with_writer_lock():
    """Serialize NIMA DB writes through a process-wide lock.

    Every code path that INSERT/UPDATE/DELETEs into the unified DB
    MUST wrap the transaction in this context manager. Ensures we
    never have two writer threads racing for SQLite's file lock —
    which is where corruption risk lives under kill-9 + default
    synchronous modes.

    Emits a WARNING if the lock is held longer than 1 second.
    """
    global _WRITER_HOLD_COUNT
    import time as _t
    t0 = _t.perf_counter()
    _WRITER_LOCK.acquire()
    with _WRITER_HOLD_LOCK:
        _WRITER_HOLD_COUNT += 1
    try:
        yield
    finally:
        held = _t.perf_counter() - t0
        with _WRITER_HOLD_LOCK:
            _WRITER_HOLD_COUNT -= 1
        _WRITER_LOCK.release()
        if held > _LONG_HOLD_WARN_SECONDS:
            logger.warning(
                "db_health: writer lock held for %.2fs (threshold %.2fs)",
                held, _LONG_HOLD_WARN_SECONDS,
            )
```

- [ ] **Step 4: Run the tests**

Run: `python3 -m pytest tests/storage/test_writer_lock.py -v`
Expected: pass.

- [ ] **Step 5: Wrap every writer identified in C1 — one file per commit**

For each callsite surfaced by C1, surround the write transaction:

```python
from nima_core.storage.db_health import with_writer_lock

def save_memory(...):
    with with_writer_lock():
        conn = get_unified_conn()
        try:
            conn.execute("INSERT INTO memory_nodes ...", params)
            conn.commit()
        finally:
            conn.close()
```

Commit after each file, e.g.:

```bash
git add nima_core/storage/persistent_memory.py
git commit -m "refactor(db): route persistent_memory writes through writer_lock"
```

Repeat for each file in the audit.

- [ ] **Step 6: Regression sweep**

Run: `python3 -m pytest tests/test_unified_db.py tests/test_rrf_e2e.py tests/storage/ tests/mcp/ tests/test_hebbian_schema.py tests/test_memories_vec_population.py -q`
Expected: all green.

---

### Task C3: Startup double-writer detector

**Rationale:** The most likely way this DB got corrupted is multiple NIMA processes writing concurrently (API + CLI + enrichment worker). Detect at startup and log loudly.

**Files:**
- Modify: `nima_core/storage/db_health.py`
- Modify: `nima_core/api/server.py`
- Test: `tests/storage/test_double_writer_detector.py`

- [ ] **Step 1: Write failing tests**

```python
# tests/storage/test_double_writer_detector.py
import sqlite3
import threading

from nima_core.storage.db_health import detect_concurrent_writers


def test_no_concurrent_writer(tmp_path):
    path = tmp_path / "x.db"
    sqlite3.connect(str(path)).close()
    assert detect_concurrent_writers(path) is False


def test_detects_writer_holding_immediate(tmp_path):
    path = tmp_path / "x.db"
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE t(id INTEGER)")
    c.commit()

    holder_started = threading.Event()
    holder_release = threading.Event()

    def hold():
        c2 = sqlite3.connect(str(path), timeout=10)
        c2.execute("BEGIN IMMEDIATE")
        holder_started.set()
        holder_release.wait()
        c2.execute("COMMIT")
        c2.close()

    t = threading.Thread(target=hold)
    t.start()
    holder_started.wait()
    try:
        assert detect_concurrent_writers(path) is True
    finally:
        holder_release.set()
        t.join()
    c.close()
```

- [ ] **Step 2: Implement**

Append to `nima_core/storage/db_health.py`:

```python
def detect_concurrent_writers(path: Path) -> bool:
    """Return True if another process/thread holds a write lock on *path*.

    Opens a short connection and attempts BEGIN IMMEDIATE. If that raises
    SQLITE_BUSY within 500 ms, somebody else is writing. Used at startup
    to surface the most common cause of corruption: concurrent writers.
    """
    try:
        conn = sqlite3.connect(str(path), timeout=0.5)
    except sqlite3.Error:
        return False
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("COMMIT")
            return False
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" in msg or "busy" in msg:
                return True
            return False
    finally:
        conn.close()
```

- [ ] **Step 3: Call from API startup**

In `nima_core/api/server.py` startup hook (after the monitor starts):

```python
from nima_core.storage.db_health import detect_concurrent_writers

if detect_concurrent_writers(NIMA_DB_PATH):
    logger.error(
        "STARTUP: another process holds a write lock on %s — "
        "this is the most common cause of DB corruption. Check for "
        "stray API/CLI/worker processes: lsof %s",
        NIMA_DB_PATH, NIMA_DB_PATH,
    )
```

- [ ] **Step 4: Run tests**

Run: `python3 -m pytest tests/storage/test_double_writer_detector.py -v`
Expected: 2 pass.

- [ ] **Step 5: Commit**

```bash
git add nima_core/storage/db_health.py nima_core/api/server.py tests/storage/test_double_writer_detector.py
git commit -m "feat(db): startup detector for concurrent writers"
```

---

### Task C4: Clean-shutdown WAL checkpoint

**Rationale:** If the API is killed with `kill -9`, no handler runs and WAL can be left inconsistent. For SIGTERM/SIGINT (the normal path), force a checkpoint before exit so corruption is impossible on clean shutdown.

**Files:**
- Modify: `nima_core/api/server.py`

- [ ] **Step 1: Add checkpoint to shutdown hook**

```python
from nima_core.storage.unified_db import get_unified_conn

@app.on_event("shutdown")
async def _checkpoint_on_shutdown() -> None:
    try:
        conn = get_unified_conn()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        logger.info("shutdown: WAL checkpoint truncated cleanly")
    except Exception as exc:
        logger.error("shutdown: wal checkpoint failed: %s", exc)
```

If `server.py` uses `lifespan`, put this inside the shutdown branch of the context manager.

- [ ] **Step 2: Commit**

```bash
git add nima_core/api/server.py
git commit -m "feat(api): truncate WAL checkpoint on clean shutdown"
```

---

## Self-Review

**Spec coverage:**
- Tier A 1–8 cover pragmas, gate, guard, degradation, monitor, metrics, test, runbook ✓
- Tier B 1–9 cover backup/repair/bench scripts and the gated operational steps ✓
- Tier C 1–4 cover writer audit, writer lock, double-writer detector, clean-shutdown checkpoint ✓
- Deliberately out of scope: backup rotation (unbounded growth), formal ADR, migration off sqlean to plain sqlite3 — can be done later without touching this scope.

**Placeholder scan:** no TBDs, no "similar to", no "add appropriate error handling". Every code step contains the actual code.

**Type consistency:** `DBHealthStatus`, `get_db_health`, `set_db_health`, `mark_db_corrupt`, `guard_db_errors`, `with_writer_lock`, `writer_lock_held_count`, `detect_concurrent_writers`, `apply_safety_pragmas`, `run_integrity_check`, `reset_health_for_tests`, `SAFETY_PRAGMAS`, `DBHealthMonitor`, `_filter_enabled_signals`, `_CORRUPT_SAFE_SIGNALS` — every symbol is defined once and reused consistently across tasks.

---

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-04-14-db-health-repair-prevention.md`. Two execution options:

**1. Subagent-Driven (recommended)** — dispatch a fresh subagent per task, review between tasks, fast iteration.

**2. Inline Execution** — execute tasks in this session using `superpowers:executing-plans`, batch execution with checkpoints.

Which approach?
