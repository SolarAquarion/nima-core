# NIMA Database Consolidation — Session A Design Spec

**Date:** 2026-04-27  
**Branch:** feature/master-architecture-plan-session-a  
**Status:** Approved  
**Sections:** Architecture Plan §1, §2, §7

---

## Problem Statement

Two SQLite databases run in parallel:
- `nima.db` — primary, all new writes go here via `unified_db.py` / `GraphRepository`
- `memory_graph.db` — legacy, `MemoryGraph` class still writes here

Both have the same four tables (`entities`, `edges`, `memory_entities`, `ner_extraction_log`). They never sync. Any code reading enrichment status, edges, or entity links must decide which DB to query — this caused real test failures. The `MemoryGraph` class and `GraphRepository` are two APIs for the same concepts.

Additionally, multiple bots across separate machines all have this split-brain state and need the same fix applied automatically on update.

---

## Design

### Approach: Hybrid auto-migration + non-fatal fallback + ops CLI

Migration 007 runs automatically on startup via the existing migration runner. On failure it logs and lets the bot start anyway. The same migration is exposed as an ops CLI command for manual re-run and audit.

---

## Section 1: Migration 007 — Data Merge

**File:** `nima_core/storage/migrations/007_merge_memory_graph.py`

**Registration:** Add to `_MIGRATIONS` in `nima_runner.py` as `version=7`.

### Algorithm

```
run(conn, db_path) → dict
  1. Resolve source path from os.environ.get("NIMA_MEMORY_GRAPH_PATH") or
     default: Path(db_path).parent / "memory_graph.db"
  2. If source does not exist → return {"skipped": "no_source_file"}
  3. If source.with_suffix(".db.retired") exists → return {"skipped": "already_migrated"}
  4. Validate: open source with stdlib sqlite3.connect, run PRAGMA integrity_check
     → if result != [("ok",)]: log warning, return {"skipped": "corrupt_source", "error": result}
  5. ATTACH source AS mg (using same conn)
  6. INSERT OR IGNORE into each of the 4 tables from mg.*:
       entities, edges, memory_entities, ner_extraction_log
  7. Collect row counts merged per table via changes()
  8. DETACH mg
  9. Rename source → source.parent / "memory_graph.db.retired"
  10. Write JSON audit alongside retired file: merged_at, rows_per_table, source_path, outcome
  11. Return audit dict

  On ANY exception:
    - Log at WARNING level with full traceback
    - Leave memory_graph.db untouched
    - Return {"skipped": "error", "error": str(e)}
    - Do NOT re-raise (non-fatal)
```

### Robustness guarantees

| Scenario | Behaviour |
|---|---|
| `memory_graph.db` absent | Skip silently — bot never had it |
| `memory_graph.db.retired` present | Skip — already ran |
| `memory_graph.db` corrupt | Skip with warning — file untouched |
| Duplicate rows in `nima.db` | `INSERT OR IGNORE` — idempotent |
| Mid-migration crash | `memory_graph.db` untouched — re-runs cleanly next start |
| Non-standard `NIMA_MEMORY_GRAPH_PATH` | Respected via env var |
| Permission error on rename | Logged, bot starts anyway |

### Tables merged (4)

| Source table | Target table | Conflict strategy |
|---|---|---|
| `mg.entities` | `entities` | `INSERT OR IGNORE` |
| `mg.edges` | `edges` | `INSERT OR IGNORE` |
| `mg.memory_entities` | `memory_entities` | `INSERT OR IGNORE` |
| `mg.ner_extraction_log` | `ner_extraction_log` | `INSERT OR IGNORE` |

---

## Section 2: Kill MemoryGraph

### Files changed

| File | Action |
|---|---|
| `nima_core/storage/memory_graph.py` | **Delete** |
| `nima_core/storage/__init__.py` | Remove `MemoryGraph` export; keep `GraphRepository` |
| `nima_core/dream/consolidator.py` | Replace `MemoryGraph` call sites with `GraphRepository` equivalents |
| `nima_core/api/server.py` | Remove remaining `MemoryGraph` import |
| `nima_core/config.py` | Remove `NIMA_MEMORY_GRAPH_PATH` constant (007 reads it directly from `os.environ`) |

### Caller audit

- `storage/__init__.py` — export only
- `consolidator.py` — entity/edge write calls → `GraphRepository`
- `server.py` — import only (no direct usage after consolidator change)

`GraphRepository` becomes the sole graph write API. No new class needed.

### NEREnrichmentWorker

The background worker in `memory_graph.py` is superseded by the enrichment worker in `server.py`. Delete with the file — no replacement needed.

---

## Section 3: Connection Layer Cleanup

**Scope:** Minimal. `_create_nima_conn` already routes through `open_nima_db` correctly.

**One fix:** `server.py:2292` — raw `sqlite3.connect` call. Replace with `open_nima_db`.

**Deferred:** Collapsing all 15 `_create_nima_conn` call sites into a module-level `_open_db()` pattern — low urgency, separate pass.

---

## Section 4: Status Machine Constants

**File:** `nima_core/storage/status_constants.py` (new, ~30 lines)

```python
class ExtractionStatus:
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    ERROR = "error"

class NERStatus:
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    ENRICHED = "enriched"  # distinct from ExtractionStatus.DONE intentionally
    ERROR = "error"
```

**Callsites to update:** `unified_db.py`, `consolidator.py`, `server.py` — replace all bare string literals with these constants.

**Not changed:** `test_no_raw_sqlite_connect.py` ALLOWED/MIGRATION_PENDING sets.

---

## Section 5: Ops CLI

**Command:** `python scripts/ops/run_nima_migrations.py --merge-graph`

Calls `007_merge_memory_graph.run()` directly and pretty-prints the audit dict. Allows operators to:
- Re-run migration on machines where auto-run failed
- Verify outcome via audit JSON
- Confirm `.retired` file presence

---

## Rollout Across Bots

No manual steps required on most machines. When a bot updates `nima-core` and restarts:
1. `get_unified_conn` triggers migration runner
2. Migration 007 detected as pending
3. Merge runs, `memory_graph.db` → `.retired`
4. Bot continues normally

For bots where auto-migration fails: operator runs `nima-ops merge-graph-db`, reads audit output, resolves (usually a permissions or path issue).

---

## Files Created / Modified / Deleted

| File | Change |
|---|---|
| `nima_core/storage/migrations/007_merge_memory_graph.py` | Create |
| `nima_core/storage/migrations/nima_runner.py` | Add version=7 to `_MIGRATIONS` |
| `nima_core/storage/status_constants.py` | Create |
| `nima_core/storage/memory_graph.py` | **Delete** |
| `nima_core/storage/__init__.py` | Remove `MemoryGraph` export |
| `nima_core/storage/graph_repository.py` | No change (already correct) |
| `nima_core/storage/unified_db.py` | Replace bare status strings with constants |
| `nima_core/dream/consolidator.py` | Replace `MemoryGraph` → `GraphRepository`; use constants |
| `nima_core/api/server.py` | Remove `MemoryGraph` import; fix line 2292 raw `sqlite3.connect`; use constants |
| `nima_core/config.py` | Remove `NIMA_MEMORY_GRAPH_PATH` |
| `scripts/ops/nima-ops.py` | Add `merge-graph-db` subcommand (create file if absent) |

---

## Success Criteria

- [ ] `memory_graph.db` does not exist after a fresh bot restart (renamed to `.retired`)
- [ ] All graph writes go through `GraphRepository` / `unified_db.py`
- [ ] `from nima_core.storage.memory_graph import MemoryGraph` raises `ImportError`
- [ ] `from nima_core.storage import GraphRepository` works
- [ ] Migration 007 is idempotent — running twice produces same result
- [ ] `status_constants.py` imported in all status-checking code; no bare `'pending'`/`'done'`/`'enriched'` strings remain in write paths
- [ ] `test_no_raw_sqlite_connect` still passes
- [ ] Full test suite passes

---

## Risks

| Risk | Mitigation |
|---|---|
| Bot with very large `memory_graph.db` — merge takes time | `INSERT OR IGNORE` is fast for SQLite; acceptable on startup |
| Machine has custom `NIMA_MEMORY_GRAPH_PATH` pointing elsewhere | Migration reads env var directly before config module loads |
| `consolidator.py` uses `MemoryGraph` method not on `GraphRepository` | Audited during implementation; add to `GraphRepository` if needed |
| Tests that patch `MemoryGraph` | Update patches to `GraphRepository` |
