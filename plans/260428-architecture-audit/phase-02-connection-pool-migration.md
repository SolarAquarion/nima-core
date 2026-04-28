# Phase 2 — Connection Pool Migration

**Priority:** High (closes raw-sqlite3 bypass; prerequisite for deleting connection_pool.py)
**Status:** pending
**Effort:** ~3 h

---

## Context

The audit (§7.2) called `connection_pool.py` dead code. It is not. Two files use it:

| File | Sites | Risk |
|------|-------|------|
| `nima_core/storage/hebbian_updater.py` | 7 | Medium — hot path; called on every retrieval |
| `nima_core/storage/protocol_store.py` | 1 | Low — internal storage helper |

`SQLiteConnectionPool.get_connection()` calls raw `sqlite3.connect`, bypassing
`_CheckpointOnCloseConn`. This means Hebbian writes and protocol_store reads can leave
WAL frames that make `nima.db` unreadable by stdlib consumers after the process exits
(the same bug fixed in Sessions A and B for other modules).

**Also:** `nima_core/__init__.py` re-exports `get_pool` in `__all__` — remove after migration.

---

## Related Files

- `nima_core/connection_pool.py:9,51,137` — `SQLiteConnectionPool`, `get_connection()`, `get_pool()`
- `nima_core/storage/hebbian_updater.py:37,114,198,259,316,344,405,419` — all import + usage sites
- `nima_core/storage/protocol_store.py:24,68,73` — import + usage site
- `nima_core/__init__.py:20,48` — re-export to remove
- `tests/storage/test_no_raw_sqlite_connect.py` — gate test; must pass after migration

---

## Implementation Steps

### 1. Migrate `hebbian_updater.py`

All 7 `with get_pool(self.db_path).get_connection() as conn:` blocks become:

```python
with open_nima_db(self.db_path) as conn:
```

Add import at top: `from nima_core.storage.open import open_nima_db`
Remove: `from nima_core.connection_pool import get_pool`

**Note:** `open_nima_db` returns a context manager that auto-closes (and checkpoints)
on exit — same interface as `get_connection()`. The `with` block is identical.

Verify each site individually: some call `.commit()` explicitly. Under `open_nima_db`,
writes inside `with_writer_lock` auto-commit at the outermost frame. Check whether
`HebbianGraphUpdater` methods acquire `with_writer_lock` themselves or rely on the
caller. If reads-only, no lock needed; if writes, wrap in `with writer_lock(self.db_path):`.

### 2. Migrate `protocol_store.py`

Single site at line 68:
```python
pool_conn = get_pool(self.db_path).get_connection()
# ... uses self.conn
```

Replace with `open_nima_db`. Remove `from nima_core.connection_pool import get_pool` and
the bare `import sqlite3` (if it's only used for `sqlite3.Row` — check; may need to keep
for `Row` type only).

### 3. Clean `nima_core/__init__.py`

Remove line 20: `from .connection_pool import get_pool`
Remove `"get_pool"` from `__all__` (line 48).

### 4. Delete `connection_pool.py`

After step 3: `git rm nima_core/connection_pool.py`

### 5. Verify

```bash
grep -r "from nima_core.connection_pool\|import connection_pool" nima_core/ tests/
# must return nothing

.venv/bin/python -m pytest tests/storage/test_no_raw_sqlite_connect.py -v
# must pass

.venv/bin/python -m pytest tests/ -q --tb=line --ignore=tests/test_ner_validation.py
# full suite must pass
```

---

## Todo

- [ ] Read `hebbian_updater.py` fully — identify which methods write vs read only
- [ ] Migrate `hebbian_updater.py` (7 sites) to `open_nima_db`
- [ ] Migrate `protocol_store.py` (1 site) to `open_nima_db`
- [ ] Remove `connection_pool` re-export from `nima_core/__init__.py`
- [ ] Delete `connection_pool.py`
- [ ] Run `test_no_raw_sqlite_connect.py` — confirm zero violations
- [ ] Run full test suite — confirm no regressions

---

## Risks

- `HebbianGraphUpdater` is on the hot retrieval path. If `open_nima_db` has higher
  per-call overhead than raw `sqlite3.connect`, co-activation updates could add latency.
  Mitigation: `HebbianGraphUpdater` already batches writes; profile if needed.
- `protocol_store.py` uses `sqlite3.Row` for row access — ensure `open_nima_db` sets
  `row_factory` or adapt accordingly.

---

## Success Criteria

- `grep -r "connection_pool" nima_core/` returns zero results
- `test_no_raw_sqlite_connect.py` passes with zero violations
- Full test suite passes
- `nima.db` is stdlib-readable after a Hebbian-write-only process exits (manual spot-check)
