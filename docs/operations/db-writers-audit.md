# NIMA DB Writers Audit

Every code path that issues `INSERT`, `UPDATE`, `DELETE`, `ALTER`, or
`CREATE TABLE/INDEX` against the unified NIMA SQLite DB. Used to
identify who races with whom and where `with_writer_lock()` must wrap
the transaction.

## How this was generated

```
Grep -r nima_core/ scripts/ -g '*.py' \
  -E '\b(INSERT INTO|UPDATE [a-z]|DELETE FROM|ALTER TABLE|CREATE TABLE IF NOT EXISTS|CREATE INDEX)\b'
```

33 files in total (24 in `nima_core/`, 9 in `scripts/`).

## Writer table

| File | Writer | Thread owner | Under writer_lock? | Risk |
|---|---|---|---|---|
| `nima_core/storage/unified_db.py` | `_create_schema`, `_migrate_*` | startup (main), once per path | single-threaded at startup | safe |
| `nima_core/storage/memory_graph.py` | `store_memory`, `store_edge`, `update_memory` | request thread | **needs wrap** | high (hot path) |
| `nima_core/storage/protocol_store.py` | `save_protocol` | request thread | **needs wrap** | medium |
| `nima_core/storage/hebbian_updater.py` | `upsert_edge`, `decay_edges` | request thread + enrichment worker | **needs wrap** | high |
| `nima_core/storage/migrations/manager.py` | migration runner | startup | safe (via manager) | safe |
| `nima_core/storage/migrations/helpers.py` | `alter_*` helpers | called from manager | safe | safe |
| `nima_core/storage/migrations/executor.py` | DDL execution | startup | safe | safe |
| `nima_core/storage/migrations/definitions.py` | individual migration SQL | startup | safe | safe |
| `nima_core/api/server.py` | `_memorize` path | request thread (FastAPI) | ✅ **wrapped via open_nima_db** (PR #290) | primary write path; routes through `open_nima_db` which uses `writer_lock` |
| `nima_core/federation/hub_endpoints.py` | `/federation/ingest` | request thread (FastAPI) | **needs wrap** | high |
| `nima_core/federation/sync_daemon.py` | leaf → hub sync | background task | **needs wrap** | high (concurrent w/ request writers) |
| `nima_core/federation/jwt.py` | `admission_keys` insert/revoke | admin request thread | **needs wrap** | medium |
| `nima_core/precognition/storage.py` | precognition writes | enrichment worker | **needs wrap** | medium |
| `nima_core/precognition.py` | precognition engine writes | enrichment worker | **needs wrap** | medium |
| `nima_core/lucid_moments.py` | lucid moments insert | dream runner | **needs wrap** | medium |
| `nima_core/dream_db_sync.py` | dream sync inserts | dream runner | **needs wrap** | medium |
| `nima_core/dream/somni_consolidator.py` | consolidation writes | dream runner | **needs wrap** | medium |
| `nima_core/dream/db_operations.py` | dream DB helpers | dream runner | **needs wrap** | medium |
| `nima_core/dream/consolidator.py` | consolidator writes | dream runner | **needs wrap** | medium |
| `nima_core/cognition/synthesis_memory.py` | synthesis writes | request thread | **needs wrap** | medium |
| `nima_core/cognition/reranker.py` | feedback writes | request thread | **needs wrap** | low |
| `nima_core/cognition/profile_manager.py` | profile writes | request thread | **needs wrap** | low |
| `nima_core/cognition/case_memory.py` | case memory writes | request thread | **needs wrap** | low |
| `nima_core/cognition/boundary_detector.py` | boundary writes | request thread | **needs wrap** | low |
| `scripts/ops/repair_nima_db.py` | `VACUUM INTO` + FTS5 rebuild | operator CLI | operator-owned — API MUST be stopped | operator-gated |
| `scripts/init_db.py` | schema create | operator CLI, one-shot | operator-owned | safe |
| `scripts/migrate_*.py` | one-shot migrations | operator CLI | operator-owned; run with API stopped | safe |
| `scripts/backfill_*.py` | backfill writes | operator CLI | **high risk if API running** | high |

## Concurrent writer surface (corruption-risk set)

These write paths can run at the same time in the same process:

1. **FastAPI request threads** (`_memorize`, `/federation/ingest`, cognition writes) — multiple at once when uvicorn has concurrent requests.
2. **Enrichment worker task** (`_enrichment_worker_loop` in `server.py`) — runs continuously in the background on the event loop.
3. **Federation sync daemon** (`_sync_daemon_loop`) — separate asyncio task.
4. **Dream runner + somni consolidator** — periodic background tasks.
5. **Precognition engine** — enrichment worker calls it.

Between 1 and 5, multiple writers can hold open transactions simultaneously,
and that's the set where corruption lives. The fix (Task C2) is
`with_writer_lock()` — a process-wide mutex that serializes every
writer through a single choke point so at most one transaction is
pending at a time.

## Cross-process writer surface

These write from separate processes that may run while the API is up:

1. `scripts/backfill_*.py` — backfill scripts. **Never run these while the API is up.**
2. `scripts/init_db.py` — one-shot; not a risk if API has already opened the DB.
3. `scripts/ops/repair_nima_db.py` — operator-gated; API must be stopped per runbook.

The Task C3 `detect_concurrent_writers` probe runs `BEGIN IMMEDIATE`
at startup and logs at ERROR if another process holds the write lock.
This surfaces the cross-process case before damage accumulates.

## Scope of enforcement in this PR

Wrapping every callsite with `with_writer_lock()` is mechanical and
tedious. The realistic sequencing:

1. Ship the context manager + tests (Task C2 first half — DONE).
2. Wrap the highest-risk callsites first: `api/server.py _memorize`,
   `federation/sync_daemon.py`, `federation/hub_endpoints.py`,
   `storage/memory_graph.py`, `storage/hebbian_updater.py`.
3. Convert the long tail in follow-up PRs using this doc as the
   tracking checklist.

The protection from A1/A3/A4/A5 (safety pragmas, integrity gate,
guard_db_errors, signal degradation, monitor) + C3/C4 (double-writer
detector, clean shutdown WAL checkpoint) is enough to **detect and
recover** from corruption. C2's full deployment is defense-in-depth
that prevents most corruption vectors; the audit above is the plan
for rolling it out file by file.
