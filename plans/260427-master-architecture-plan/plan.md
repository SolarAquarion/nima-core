# NIMA Core — Master Architecture Plan
**Date:** 2026-04-27  
**Status:** Overview only — implementation in subsequent sessions  
**Origin:** Post-session synthesis after fixing 30 test failures + architectural review

---

## Context

This plan synthesises findings from today's test-fix session with Pinky's stated intent to simplify the codebase — particularly around migration scripts, cognitive modules (precognition, lucid memories), and the retrieval/backend processing pipeline. None of the work below is scoped for implementation now; this is the map for the next several sessions.

---

## Section Index

| # | Section | Urgency | Scope |
|---|---------|---------|-------|
| 1 | [Database Consolidation](#1-database-consolidation) | HIGH | nima.db + memory_graph.db → one |
| 2 | [Storage & Connection Layer](#2-storage--connection-layer) | HIGH | single DB accessor, migration auto-apply |
| 3 | [Migration Script Consolidation](#3-migration-script-consolidation) | MEDIUM | collapse ops scripts, auto-apply on start |
| 4 | [Dream Pipeline: Consolidator Duality](#4-dream-pipeline-consolidator-duality) | MEDIUM | somni_consolidator vs consolidator |
| 5 | [Cognitive Modules Reanalysis](#5-cognitive-modules-reanalysis) | MEDIUM | precognition, lucid memories, darwinism |
| 6 | [Retrieval Architecture](#6-retrieval-architecture) | MEDIUM | RRF, keyword, reranker, affect-guided |
| 7 | [Backend Processing Pipeline](#7-backend-processing-pipeline) | LOW-MED | enrichment worker, NER backfill |
| 8 | [Federation Hardening](#8-federation-hardening) | LOW | SQLite fallbacks, sync robustness |

---

## 1. Database Consolidation

### Current state
Two SQLite databases running in parallel:
- `nima.db` — `memory_nodes`, `entities`, `edges`, `memory_entities`, `ner_extraction_log`, federation tables
- `memory_graph.db` (legacy) — its own `memory_entities`, `edges`, entity graph

The `MemoryGraph` class writes to `memory_graph.db`. The `DreamConsolidator` and server write to `nima.db`. They share conceptual data (entities, edges, enrichment status) but never sync. This caused real bugs today: `mark_enriched` wrote to `nima.db`, tests read from `memory_graph.db`, assertions failed.

### The problem
- Any code that reads enrichment status, edges, or entity links must decide which DB to query
- Test isolation requires patching two paths
- Backfill scripts targeting one DB don't affect the other
- `MemoryGraph` is a class wrapping `memory_graph.db`; `unified_db.py` functions wrap `nima.db` — two APIs for the same concepts

### Proposed direction
**Merge `memory_graph.db` into `nima.db` as migration 007.**  
The `MemoryGraph` class becomes a query layer over `nima.db` (or is dissolved into `unified_db.py`). A one-time migration imports existing `memory_graph.db` data. After that there is one DB, one connection path, one truth.

**Confirmed 2026-04-27:** No external consumers (plugins, ClawHub, etc.) point at `memory_graph.db` directly. Safe to proceed with merge in Session B without a migration period.

---

## 2. Storage & Connection Layer

### Current state
Three ways to open `nima.db` inside `nima_core/`:
1. `open_nima_db(path)` — hardened, sqlean, WAL, checkpoint-on-close ✓
2. `get_unified_conn(path)` — schema-init + migration detection, also sqlean ✓
3. `_create_nima_conn()` in `server.py` — a third path, not always patched in tests ✗

The sqlean-vs-stdlib invariant (must not use `sqlite3.connect` on nima.db) is enforced only by `test_no_raw_sqlite_connect`. It's invisible at call sites. We hit it three times in one session.

### Proposed direction
- **Kill `_create_nima_conn` in server.py.** Replace with a module-level `_db_path: Path` that tests can override, and a single `_open_db()` call that goes through `open_nima_db`. One patchable point.
- **`get_unified_conn` should auto-apply pending migrations** in dev/test mode (gated by `NIMA_STRICT_MIGRATIONS=1` or by environment). Silently-pending migrations are a foot-gun.
- **Add a runtime assertion** in `open_nima_db` that the caller is not using plain `sqlite3` — or make the function importable from `__init__` so it's the obvious path.

---

## 3. Migration Script Consolidation

### Current state
Migrations live in two places:
- `nima_core/storage/migrations/` — schema migrations 002–006 (versioned, runner-managed)
- `scripts/ops/` — a growing set of one-off backfill scripts (`backfill_embeddings.py`, `backfill_memory_type.py`, `backfill_spatial.py`, `backfill_memory_kernels.py`, etc.)
- `scripts/` root — more backfills (`rebuild_graph_with_ner.py`, `reprocess_affect_llm.py`, etc.)

The ops scripts use raw `sqlite3.connect` (all in `MIGRATION_PENDING`). None are versioned. Some are now stale (they target columns or tables that have since changed).

The `nima_runner.py` is 346 lines — it's grown from a simple runner into a multi-role module (run, detect, guard, CLI).

### Proposed direction
**Two categories, two homes:**

1. **Schema migrations** (structural, must run once, idempotent) → stay in `migrations/`, versioned, auto-applied by `get_unified_conn` on first connect.
2. **Data backfills** (populate new columns on existing rows) → convert to `migration_data_NNN_*.py` files in the same folder, registered in `nima_runner.py`, run separately via `python -m nima_core.storage.migrations backfill`.

**Collapse the `scripts/ops/` scatter** into a single `scripts/ops/nima-ops.py` CLI with subcommands (`backfill-embeddings`, `backfill-ner`, `repair-db`, etc.). This makes ops discoverable and removes the stdlib-sqlite scattered pattern.

**Retire stale scripts** — `rebuild_graph_with_ner.py`, `reprocess_affect_llm.py`, and others targeting `knowledge_relations` (now dropped) should be deleted or archived.

---

## 4. Dream Pipeline: Consolidator Duality

### Current state
Two consolidators exist side-by-side:
- `nima_core/dream/consolidator.py` — the active one, handles NER backfill, entity graph writes, SOMNI
- `nima_core/dream/somni_consolidator.py` — appears to be an older/parallel SOMNI path, still imported

`DreamConsolidator` is imported from `consolidator.py` in tests. `somni_consolidator.py` still has significant code (VSA blending, uncertainty, etc.) and is referenced somewhere. Today's test failures were partly caused by calling the wrong consolidator for NER backfill assertions.

There's also `dream_consolidation.py` at the top level of `nima_core/` — a third entry.

### Proposed direction
**Audit and collapse to one.**  
Map what each file uniquely owns:
- `consolidator.py`: NER backfill, entity/edge writes, episodic → memory_nodes pipeline
- `somni_consolidator.py`: VSA blending, uncertainty scoring, SOMNI-specific paths
- `dream_consolidation.py`: possibly a thin wrapper or an old entry point

If SOMNI functionality is still needed, fold it as a method/module of `consolidator.py`. Delete `dream_consolidation.py` if it's a wrapper. One `DreamConsolidator`, one import path.

---

## 5. Cognitive Modules Reanalysis

### Current state
`nima_core/cognition/` has ~30 modules. Several are worth examining:

**Precognition** (`nima_core/precognition/`):
- `engine.py`, `miner.py`, `predictor.py`, `scoring.py`, `storage.py`, `context_generator.py`
- Runs as a background process (`__main__.py`), writes to a separate `precog.db`
- Today we found `miner.py`'s relation query was pointing at the now-dropped `knowledge_relations` table — it was silently returning nothing. Fix was already applied (rewired to `edges`).
- The precog signal feeds retrieval (intent prediction) but how much weight it actually carries in production is unclear

**Lucid Memories** (`nima_core/lucid_moments.py`):
- Generates "lucid" summary memories from patterns
- Uses raw `sqlite3.connect` (in `MIGRATION_PENDING`)
- Unclear whether the output is actually surfaced to users — worth auditing whether it's actively consumed

**Darwinism** (`nima_core/darwinism.py`):
- Memory "survival of the fittest" — decays weak memories, strengthens recalled ones
- Uses `is_ghost` column which is missing from some test schemas (saw "no such column: is_ghost" today)
- Complex scoring that may be over-engineered for current usage

**Memory Kernel Extractor** (`nima_core/cognition/memory_kernel_extractor.py`):
- Extracts "kernels" (distilled facts) from memories
- Has the `extraction_status` bug we fixed today (`'enriched'` → `'done'`)
- The kernel concept (core_fact column) is good but the extraction pipeline needs a status audit

**Sparse Block / VSA** (`cognition/sparse_block_memory.py`, `sparse_block_vsa.py`):
- Experimental vector symbolic architecture path
- `somni_consolidator.py` uses it; silently swallows import errors
- Likely not on the hot path — worth deciding: invest or remove

### Proposed direction

**Precognition:** Audit whether precog signals measurably improve retrieval quality. If yes, make it a first-class citizen (clear interface, metrics). If no, simplify or remove the background process.

**Lucid Memories + Darwinism:** Both operate on `memory_nodes` in ways that conflict with the enrichment worker. Map the full lifecycle: create → enrich (NER) → strengthen (hebbian) → decay (darwinism) → lucid summary. Ensure no two processes race on the same rows. Define explicit ownership per stage.

**Kernel Extractor:** Define `extraction_status` as constants (`PENDING`, `DONE`, `ERROR`). Ensure the enrichment worker and dream consolidator don't both try to run extraction on the same memory.

**VSA / Sparse Block:** Decision point — actively maintain or deprecate. The import-error-swallowing in somni_consolidator.py suggests it's already half-abandoned.

---

## 6. Retrieval Architecture

### Current state
Retrieval is handled by multiple overlapping systems:
- `rrf_retriever.py` — Reciprocal Rank Fusion across vector + keyword + graph signals
- `keyword_retriever.py` — FTS5-based keyword search
- `reranker.py` — cross-encoder reranking (hits an external model)
- `cortical_filter.py` — pre-filter before retrieval (fast discard)
- `graph_retriever.py` — entity-graph-based retrieval
- `precog_actions.py` — precog signal injection into retrieval
- Affect-guided boost in `server.py` (post-retrieval score adjustment)
- Federation RRF (`hub_rrf`) for cross-node retrieval

The cortical pre-filter runs before RRF. Reranker runs after. Affect boost runs after that. The precog signal feeds in somewhere in the middle.

Today's test suite shows the keyword retriever's namespace SQL filter was using a stale two-step JOIN that was replaced with a two-step query — and the test was still asserting the old JOIN pattern.

### Proposed direction

**Map the full retrieval pipeline as a single document.** Right now it's split across 6+ modules with no canonical description of the order of operations.

**Proposed pipeline:**
```text
User query
  → Cortical pre-filter (fast noise removal)
  → Precog signal enrichment (intent amplification)
  → Parallel: [Vector search | FTS5 keyword | Graph traversal]
  → RRF fusion
  → Cross-encoder reranker (optional, latency trade-off)
  → Affect resonance boost (if session affect vector present)
  → Namespace/permission filter
  → Return
```

**Identify what to simplify:** The reranker adds latency (cold Ollama starts caused test timeouts). Consider making it optional with a flag (`NIMA_RERANK=0` for fast mode). The precog signal path is complex — evaluate whether it contributes enough lift to justify the background process cost.

---

## 7. Backend Processing Pipeline

### Current state
Multiple async/background processes write to `nima.db` concurrently:
1. **Enrichment worker** (in `server.py`) — scans `memory_nodes` where `extraction_status = 'pending'`, runs kernel extraction + embedding
2. **NER backfill** (in `consolidator.py`) — scans `memory_nodes` where `ner_status = 'pending'`, runs NER extraction
3. **Darwinism** — decays/strengthens memories by score
4. **Lucid moments** — generates summary memories
5. **Hebbian tuner** — updates edge weights
6. **Dream consolidation** — runs nightly, integrates episodes into memory_nodes

These processes share the same `memory_nodes` table with no explicit ownership protocol. The `@_writer` lock serialises writes at the Python level but the status column semantics are the only thing preventing double-processing. Today's bug: `extraction_status = 'enriched'` vs `'done'` silently caused the enrichment worker to re-process already-processed rows.

### Proposed direction

**Define a memory lifecycle state machine:**
```text
memory_nodes.extraction_status:
  'pending' → enrichment worker picks it up
  'in_progress' → claimed (prevents double-claim)
  'done' → enrichment complete
  'error' → failed, retry eligible

memory_nodes.ner_status:
  'pending' → NER backfill picks it up
  'in_progress' → claimed
  'enriched' → NER complete (keep 'enriched' here — distinct from extraction)
  'error' → failed
```

**Define explicit process ownership per column.** No two background processes should write the same status column. Document this in `unified_db.py` near the schema.

**Consolidate the enrichment worker and NER backfill** into a single `EnrichmentPipeline` that runs stages in sequence per memory. Right now they're separate scanners that race.

---

## 8. Federation Hardening

### Current state
Today we added SQLite fallbacks to `_retrieve_pg`, `_narrative_impl`, and the `forget` endpoint in `hub_endpoints.py`. Before today, 13 federation tests were silently failing because those paths had no fallback.

The federation layer has:
- `hub_endpoints.py` — HTTP endpoints for retrieve, forget, narrative, dedup
- `sync_daemon.py` — background sync between nodes
- `pg_storage.py` / `pg_graph.py` — PG-backed storage (optional)
- `hub_embedding_worker.py` — embedding worker for hub nodes

The SQLite fallback pattern is now inconsistent: some endpoints have it, others don't. The sync daemon has no fallback. JWT bootstrap is fragile in tests.

### Proposed direction

**Audit every PG call path** in `hub_endpoints.py` and `sync_daemon.py` for SQLite fallback coverage. Create a shared decorator or context manager:
```python
@pg_with_sqlite_fallback(fallback_fn=_sqlite_retrieve)
async def _retrieve_pg(req, claims):
    ...
```

This makes the PG-try/SQLite-fallback pattern impossible to forget on new endpoints.

**Fix sync daemon test isolation** — JWT bootstrap state leaks between tests. The daemon should accept an injectable `jwt_store` rather than reading from disk paths directly.

---

## Priority Sequence for Next Sessions

**Session A (highest impact, lowest risk):**
- Section 2: Kill `_create_nima_conn`, single DB accessor
- Section 3: Consolidate `scripts/ops/` scatter into CLI
- Section 7: Define status machine constants

**Session B (architecture):**
- Section 1: Database consolidation (nima.db + memory_graph.db)
- Section 4: Dissolve consolidator duality

**Session C (cognitive):**
- Section 5: Precognition audit (keep vs simplify) + lifecycle ownership
- Section 6: Retrieval pipeline document + reranker optional flag

**Session D (federation):**
- Section 8: PG fallback decorator + sync daemon isolation

---

## Files to Read at Session Start

To get context fast next time, read:
- `nima_core/storage/unified_db.py` (lines 1–100, schema area)
- `nima_core/api/server.py` (lines 1–60, top-level DB setup)
- `nima_core/dream/consolidator.py` (lines 380–534, NER backfill)
- `nima_core/precognition/engine.py` (full — understand what it does)
- `nima_core/lucid_moments.py` (full — decide keep vs remove)
- `tests/storage/test_no_raw_sqlite_connect.py` (ALLOWED + MIGRATION_PENDING sets)
