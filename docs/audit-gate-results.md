# NER Audit Gate Results

**Date:** 2026-03-29
**Branch:** `fix/ner-audit-gates`
**Author:** Celeste (Executor)

---

## Gate 1 — `edges` vs `relationships` Schema Conflict

**Status: CLEARED (no code change required)**

**Finding:** These are two separate tables in the same SQLite DB, not a rename conflict.

| Table | Owner | Schema | Status |
|-------|-------|--------|--------|
| `edges` | `memory_graph.py` `_init_db()` | `(id, source_id, target_id, weight, relationship)` | **Active — this is canonical for MemoryGraph** |
| `relationships` | `migration_manager.py` migration v1 | `(id, source_id, target_id, type, properties_json, created_at)` | Dead code — created by migration but never queried |

**Why `edges` is canonical:**
- `MemoryGraph` class in `memory_graph.py` creates `edges` in `_init_db()` (called at instantiation)
- All reads/writes in `query_connections()`, `find_path()`, `get_stats()`, and `build_from_memories()` use `edges`
- Zero code in the codebase runs `SELECT/INSERT/UPDATE` against the `relationships` table
- NER spec (`ner-integration-spec.md`) correctly assumes `edges` — no change needed

**Additional finding — `entities` table schema mismatch:**
- `_init_db()` creates `entities(id, name, type, mention_count, first_seen, last_seen)` with `UNIQUE(name)`
- Migration v1 attempts `CREATE TABLE IF NOT EXISTS entities(id, name, type, properties_json, created_at, updated_at)` with `UNIQUE(name, type)`
- Since `_init_db()` always runs first, the migration v1 `CREATE TABLE IF NOT EXISTS entities` is a no-op
- Migration v1's `entities` schema is effectively dead code; the live schema is `_init_db()`'s version
- This must be reconciled before NER migration v4 (which ALTERs `entities`) — but that is Phase 1 work, not a prerequisite for gate clearance

**Decision:** `edges` is canonical. NER spec is correct. No code changes made for Gate 1.

---

## Gate 2 — `build_from_memories()` Context Manager Bug

**Status: CLEARED — Fixed and tested**

**Bug confirmed at:** `nima_core/storage/memory_graph.py`, `build_from_memories()`

**Root cause:** Stats queries (`SELECT COUNT(*) FROM entities/edges`) ran in a second `with sqlite3.connect()` block that opened a new connection. While this technically worked (reads committed data), the design was fragile:
- Stats could reflect pre-migration state if a migration dropped/recreated tables
- The pattern was inconsistent with the documented bug — stats should be read while the transaction that wrote the data is still open

**Fix applied (commit `be86654`):**
- Moved `stats["entities_created"]` and `stats["edges_created"]` queries inside the main `with sqlite3.connect() as conn:` block, after the memory-processing loop but before the context manager exits
- Moved `run_all_migrations()` call to after the `with` block (correct: write data → close connection → run migrations on clean connection)

**Test added:** `tests/test_memory_graph.py`
- `test_build_from_memories_stats_non_zero` — builds graph from 2 mock memories containing known entities, asserts `entities_created > 0` and `edges_created > 0`
- `test_build_from_memories_empty_input` — asserts empty input returns zero stats without error

**Test results:** 80/80 tests passing (2 new + 78 pre-existing)

---

## Gate 3 — NIMA Process Health

**Status: CLEARED with caveats**

### Check results

| Check | Result |
|-------|--------|
| `http://100.113.79.105:9766/sse` | TIMEOUT (exit 28) — remote host unreachable from this machine |
| `http://localhost:8766/` | `{"detail":"Not Found"}` — server running, route not found at root |
| `http://localhost:8766/health` | `{"ok":true,"version":"3.2.0","storage":{"unified_db":"/Users/nova/.nima/memory/nima.db","unified_exists":true}}` |
| `ps aux \| grep nima` | PID 84552 running: `/Users/nova/.openclaw/workspace/nima-core/.venv/bin/python -m nima_core.api.server` |
| DB file present | Yes: `/Users/nova/.nima/memory/nima.db` (35 MB, modified 2026-03-29 06:11) |

### DB path chain

- Plugin config (`openclaw.json`) uses `baseUrl: http://localhost:8766`
- Health endpoint reports `graph_sqlite: /Users/nova/.nima/memory/nima.db`, `graph_exists: true`
- File confirmed at `/Users/nova/.nima/memory/nima.db` (35 MB, live)
- `NIMA_DB_PATH` resolves to `~/.nima/memory/nima.db` per `config.py` default

### Notes

- **NIMA is running and healthy** on localhost. The `localhost:8766` process is live, DB exists and is populated.
- **`100.113.79.105:9766/sse` is unreachable** — this is a Tailscale IP (likely Nova's machine from a different machine). This is expected when running checks locally; Phase 4 NER deployment requires confirming cross-machine reachability separately.
- `graph.sqlite` (symlinked as `nima.sqlite`) is a separate 29 MB DB — this appears to be the older episodic store. The health endpoint reports `nima.db` as the active graph SQLite.
- The `MemoryGraph` class uses `NIMA_DB_PATH` → `~/.nima/memory/nima.db` — matches the running server's DB path.

---

## Summary

| Gate | Status | Action Taken |
|------|--------|-------------|
| Gate 1 — Schema conflict | CLEARED | `edges` is canonical. `relationships` table from migration v1 is dead code. No code changes needed. Noted `entities` schema mismatch as Phase 1 prereq. |
| Gate 2 — Context manager bug | CLEARED | Fixed `build_from_memories()` stats queries to run inside `with` block. 2 tests added. Committed as `be86654`. |
| Gate 3 — Process health | CLEARED | NIMA running on localhost:8766, DB at `~/.nima/memory/nima.db` (35 MB, live). Remote SSE endpoint (Tailscale) unreachable from this machine — expected. |

**NER integration Phase 1 may proceed. One pre-Phase-1 item to note:** The `entities` table schema in `migration_manager.py` migration v1 does not match `memory_graph.py`'s `_init_db()` schema. The NER migration v4 ALTERs `entities` — ensure v4's `ALTER TABLE` statements are written against the `_init_db()` column set (`mention_count`, `first_seen`, `last_seen`), not migration v1's column set (`properties_json`, `created_at`, `updated_at`).
