# NIMA Core — High-Level Architecture Audit (Apr 2026)

**Repository:** `/home/secondbrain/.openclaw/workspace/nima-core`
**Audit date:** 2026-04-28
**Scope:** Storage, retrieval, processing, plugin/hook, env, federation, tech-debt
**Audience:** Next-session deep-dive reference. Assumes Python 3.9+, FastAPI, sqlean+sqlite_vec, optional PostgreSQL+AGE.

---

## 0. One-paragraph executive summary

NIMA Core is a single-file SQLite (`nima.db`) memory system that funnels every connection through one hardened entry point (`open_nima_db` / `get_unified_conn`), runs WAL with caller-honored busy-timeout, and overlays sqlean + sqlite_vec extensions inside a `_CheckpointOnCloseConn` wrapper that flushes the WAL back into stdlib-readable form on close. The retrieval pipeline is a 6-to-7 signal Reciprocal Rank Fusion (RRF) over a thalamic spatial pre-filter, with a synchronous keyword-first path that can short-circuit vector search, an optional cross-encoder reranker behind a 500 ms latency gate, and per-namespace fail-closed enforcement at every signal site. Background processing splits into four owners — enrichment worker (`extraction_status`), NER backfill (`ner_status`), SOMNI/Dream consolidation, and Darwinism/Hebbian tuners — wired together by lifespan-managed asyncio tasks. The OpenClaw plugin is a single ES module (`nima-openclaw-plugin/index.js`) that drives `/memorize` on user-message, `/retrieve` on prompt-build, and a final batch memorize on agent-end, attributing each row via a `who` derived from subagent IDs, configured agent name, or persona. Federation is a hub/leaf JWT (Ed25519) topology where leaves write locally and hub processes the full cognitive stack against PostgreSQL+AGE with a `pg_with_sqlite_fallback` decorator that gracefully degrades to local SQLite. Known debt: `db_health.detect_concurrent_writers` uses a 500 ms `BEGIN IMMEDIATE` probe with known false negatives, and several shell scripts in `/scripts/` shadow Python entry points. `connection_pool.py` was removed in this PR; `hebbian_updater.py` and `protocol_store.py` were migrated to `open_nima_db`.

---

## 1. Storage Layer

### 1.1 Connection topology — single hardened path

**Canonical files**

| File | Role |
|---|---|
| `nima_core/storage/open.py` | Public `open_nima_db()` and `writer_lock()` — every caller routes through here |
| `nima_core/storage/unified_db.py` | `get_unified_conn()` — the underlying sqlean+sqlite_vec construction |
| `nima_core/storage/db_health.py` | `apply_safety_pragmas()`, `with_writer_lock`, integrity gating, drift detector |
| `nima_core/storage/__init__.py` | Re-exports `open_nima_db`, `writer_lock`, `fetch_as_dicts`, `WriteQueue` |

**Connection construction sequence** (`unified_db.py:348-451`):

1. Resolve path → `NIMA_DB_PATH` (default `~/.nima/memory/nima.db`).
2. If `sqlean` available: open `sqlean.connect(path)`, wrap in `_CheckpointOnCloseConn`. Else: stdlib `sqlite3.connect`, wrap in `_StdlibConnWrapper` (because stdlib Connection rejects attribute assignment AND weak references — wrapper is the only way to thread `_nima_db_path` through to `with_writer_lock`).
3. Stamp `conn._nima_db_path = str(path)` so any helper using `db_path_of(conn)` can find it.
4. `apply_safety_pragmas(conn)` from `db_health.py:474`.
5. `install_drift_detector(conn)` — opt-in via `NIMA_WRITE_LOCK_STRICT=1`, hooks `set_trace_callback` to warn when a write SQL fires outside `with_writer_lock`.
6. If `sqlite_vec` available: under `_EXTENSION_LOAD_LOCK`, call `enable_load_extension(True)` → `sqlite_vec.load(conn)` → `enable_load_extension(False)`.
7. **First-time-per-path-per-process only** (gated by `_SCHEMA_INITIALIZED_PATHS`): run `PRAGMA quick_check`. If OK, run `_migrate_memory_node_columns`, `_migrate_edges_columns`, `_create_schema`, `_migrate_federation_unique_index`, `_warn_if_nima_migrations_pending`, and `_try_merge_graph_db` (auto-migration 007). If corrupt, mark CORRUPT and skip migrations. Result is cached forever per-process — tests must call `reset_schema_init_cache()`.
8. Register `json_changed_fields` SQL function on every connection.

### 1.2 SAFETY_PRAGMAS

`db_health.py:461-471`:

| Pragma | Value | Reason |
|---|---|---|
| `journal_mode` | WAL | Persists in file header; concurrent reads + single writer |
| `synchronous` | NORMAL | Safe under WAL per SQLite docs; ~10× faster than FULL |
| `busy_timeout` | 5000 ms | Default; `open_nima_db(timeout=…)` overrides via second `PRAGMA busy_timeout` after the call |
| `foreign_keys` | ON | Cascades + RESTRICT enforcement |
| `temp_store` | MEMORY | Avoids tmpfs pollution |
| `mmap_size` | 256 MB | 2-5× speed-up on vec0 mmap-heavy scans |
| `cache_size` | -65536 (64 MB) | Hot pages stay resident |
| `wal_autocheckpoint` | 1000 pages | Bounded WAL during steady state |
| `journal_size_limit` | ~6 MB | PowerSync-recommended cap to keep WAL small |

### 1.3 sqlean / sqlite_vec stack

- `sqlean.extensions.enable_all()` is called **once at import time** (`unified_db.py:58-61`). Earlier code called it on every connection, which mutated the SQLite global extension registry mid-FTS5 query and produced bus errors. The single-call pattern is critical and should not be reverted.
- `sqlite_vec` exposes `vec0` virtual table at `memories_vec(memory_id INTEGER PRIMARY KEY, embedding float[768])` (`unified_db.py:1138-1139`). `MATCH` operator with `ORDER BY distance LIMIT N` produces brute-force HNSW-like top-K in ~18 ms for 30 k rows.
- `_CheckpointOnCloseConn.close()` (`unified_db.py:310-345`):
  1. `PRAGMA mmap_size=0` — avoid SQLITE_IOERR on macOS when a checkpoint invalidates mmap-backed WAL pages.
  2. `PRAGMA journal_mode=DELETE` then `=WAL` — the most reliable WAL clear; SQLite checkpoints all frames into the main file and removes WAL+SHM as part of mode transition.
  3. Fallback: `PRAGMA wal_checkpoint(TRUNCATE)`.
- This is what makes `nima.db` readable by **stdlib** `sqlite3` after a sqlean+sqlite_vec writer closes — without the journal-mode round-trip, sqlite_vec shadow-table WAL frames produce "database disk image is malformed" on the next stdlib open.

### 1.4 Writer locks — three layers

| Layer | API | File | Scope |
|---|---|---|---|
| 1. Cross-process | `writer_lock()` context manager | `open.py:208-365` | `fcntl.flock` on `~/.nima/locks/writer.lock` (POSIX) or `msvcrt.locking` on byte 0 (Windows). Stale-lock auto-recovery rotates the inode if PID is dead. FD_CLOEXEC prevents fork-inheritance. |
| 2. In-process (threading) | `with_writer_lock(db_path=...)` context manager | `db_health.py:357-412` | `threading.RLock` (reentrant) + sidecar `<db>.writer.lock` `flock`. Logs warning if held > 1.0 s. |
| 3. Per-helper decorator | `@_writer` | `unified_db.py:90-121` | Wraps module-level write helpers; commits at outermost frame (`writer_lock_held_count() == 1`). |

The two flock layers are distinct: layer 1 lives in `~/.nima/locks/writer.lock` for batch CLI scripts, layer 2 lives next to the DB at `<path>.writer.lock` for the API process.

### 1.5 `memory_nodes` schema

Defined in `unified_db.py:606-662` plus auto-migrated columns in `_MEMORY_NODE_COLUMN_MIGRATIONS` (`unified_db.py:506-554`). Field groupings:

**Core conversation columns**
`id`, `timestamp`, `layer`, `text`, `summary`, `who`, `affect_json`, `session_key`, `conversation_id`, `turn_id`, `created_at`, `embedding (BLOB)`, `fe_score`, `strength`, `decay_rate`, `last_accessed`, `is_ghost`, `dismissal_count`, `themes`, `recall_total`, `recall_successes`, `bayes_confidence`.

**Pipeline status columns** — strict ownership
| Column | Default | Lifecycle | Owner |
|---|---|---|---|
| `extraction_status` | `'pending'` | `pending → in_progress → done \| error` (constants in `status_constants.py`; legacy code may write `'enriched'`, both treated as terminal) | Enrichment worker in `api/server.py` (`_extract_and_persist`, `_embed_nodes_sync`, `_enrichment_worker_loop`). **No other process may write this column.** |
| `ner_status` | `'pending'` | `pending → in_progress → enriched \| error` | NER backfill in `dream/consolidator.py::_backfill_ner_memories` AND hub-side in `federation/hub_ner_worker.py`; flipped by `GraphRepository.mark_ner_status` after `_ner_via_graph_repository`. |

These two columns are the central scheduler: the `_enrichment_worker_loop` scan key (`api/server.py:1849-1865`) uses them to identify stuck rows.

**Spatial / cortical columns** (set at write time by `_store_turn`):
- `lobe` — top-level domain via `classify_lobe(workspace_path, who)`
- `region` — semantic topic via `CorticalFilterEngine.detect_temporal_region(text)`
- `cortex` — memory-type class via `classify_cortex(memory_type)` (`facts/events/discoveries/preferences/advice`)

**Tenant / dedup columns**:
- `namespace TEXT DEFAULT ''` — **deliberately empty** to surface mistakes fast. No hardcoded tenant default; every insert must pass it explicitly.
- `dedup_hash TEXT` — `SHA256("{namespace}:{hour_bucket}:{text}")[:16]`. Two-hour rolling window (`_store_turn` checks current AND previous hour).
- `session_context`, `tags_json`, `importance`, `mcp_id`.

**SOMNI columns**:
`uncertainty REAL DEFAULT 0.5`, `consolidation_epoch INTEGER DEFAULT 0`, `last_consolidated`, `neighbor_mean_sim`.

**Federation columns**:
`origin_node`, `origin_local_id`, `federation_sync_status DEFAULT 'local'`, `federation_retry_count`, `federation_next_retry_at`, `federation_last_error`, `federation_forget_pending`, `hub_memory_id`, plus `UNIQUE (origin_node, origin_local_id)`.

**Indexes** (`unified_db.py:1078-1098`):
`idx_memory_nodes_layer`, `idx_memory_nodes_timestamp`, `idx_memory_nodes_who`, `idx_memory_nodes_workspace`, `idx_mn_lobe_region`, `idx_memory_nodes_namespace`, `idx_memory_nodes_namespace_dedup`, `idx_memory_nodes_mcp_id`, `idx_mn_cortex`, partial `idx_mn_region_ns WHERE region IS NOT NULL`, partial `idx_mn_cortex_ns WHERE cortex IS NOT NULL`, plus `idx_memory_nodes_origin_unique` (UNIQUE partial, federation idempotency).

### 1.6 Other primary tables

| Table | Purpose | Notes |
|---|---|---|
| `memory_edges` | Semantic edges between memories | `relation`, `weight`; FK to `memory_nodes(id)`. Plus `relationship`/`ner_source` columns added by migration. |
| `memory_turns` | Turn-level conversation structure | Joins `input_node_id` ↔ `output_node_id` via `turn_id UNIQUE`. |
| `memory_fts` | FTS5 virtual table | `tokenize='unicode61'`, `content=memory_nodes`, `content_rowid=id`. Sync triggers `memory_fts_ai/au/ad`. |
| `memories_vec` | sqlite_vec `vec0` virtual table | `memory_id INTEGER PRIMARY KEY, embedding float[768]`. Populated by `insert_memory_vec`. |
| `bayes_scores` | Per-node Beta-confidence | `node_id PK, prior, likelihood, posterior, updated_at`. |
| `hebbian_edges` | Co-activation strength | `(node_a, node_b) PK, weight, co_activations, last_updated TEXT`. |
| `embedding_cache` | Off-DB embedding cache mirror | text_hash PK, last_accessed, hit_count. |
| `nima_dream_runs`, `nima_insights`, `nima_patterns`, `nima_suppressed_memories`, `nima_pruner_runs`, `nima_lucid_moments` | Dream subsystem persistence | All bot-name scoped. |
| `profiles` | User profiles JSON | `data_json TEXT`. |
| `tool_call_memories` | Phase-3 tool-call attribution | FK to memory_nodes. |
| `entities`, `edges`, `entity_versions`, `memory_entities`, `knowledge_relations`, `memory_kernels` | Knowledge-graph stack | `entities.created_at/updated_at` are ISO-8601 TEXT; `edges` has `(source_id, target_id, relationship)` UNIQUE. |
| `ner_extraction_log`, `entity_processing_log` | Audit logs | `entity_processing_log.idempotent_key UNIQUE`. |
| `dream_vectors`, `somni_consolidation_runs`, `dream_memories` | SOMNI consolidation outputs | `dream_memories` carries its own `embedding BLOB`, `layer='dream'`. |
| `memory_affective_tags`, `entity_affective_profiles`, `response_patterns` | Affective Core | `response_patterns.pattern_key UNIQUE`. |
| `user_groups`, `admission_keys`, `admission_tokens`, `federation_pull_cursor` | Federation | See §6. |

### 1.7 Migration system

Two independent runners:

**A. Auto-migrations (run on first connect)**
- `_migrate_memory_node_columns()` and `_migrate_edges_columns()` — additive `ALTER TABLE ADD COLUMN` for forward-compat. Idempotent.
- `_migrate_federation_unique_index()` — gated on duplicate detection.
- `_try_merge_graph_db()` — auto-runs migration 007 (`storage/migrations/007_merge_memory_graph.py`) on first connect; merges legacy `memory_graph.db` into `nima.db` once and writes a `.retired` sentinel.

**B. Numbered migration runner** (`storage/migrations/nima_runner.py`)
Pending migrations live as standalone `NNN_name.py` modules each exposing a `migrate(nima_db_path, dry_run)` function. The auto-connector calls `_warn_if_nima_migrations_pending` (loud WARN, never blocks) so operators run `scripts/ops/run_nima_migrations.py` to apply.

Current numbered migrations:

| File | Purpose |
|---|---|
| `002_dedup_entities.py` | Entity table dedup |
| `003_reconcile_entities_schema.py` | Schema reconciliation |
| `004_cleanup_orphans.py` | Orphan cleanup |
| `005_federation_retry_columns.py` | Add `federation_retry_count`/`federation_next_retry_at` |
| `006_drop_knowledge_relations.py` | Removes legacy table |
| `007_merge_memory_graph.py` | Merge `memory_graph.db` → `nima.db` (auto-runs) |
| `008_follow_up_items.py` | Precognition follow-up items table |
| `009_normalize_extraction_status.py` | Normalize `extraction_status='enriched'` → `'done'` |

PostgreSQL hub migrations live separately in `storage/pg_migrations/*.sql` (see §6).

### 1.8 Federation tables (in nima.db, hub-side)

- `admission_keys` — `node_id PRIMARY KEY, ed25519_public_key, status, admitted_at, revoked_at`
- `admission_tokens` — single-use `token PK, node_id_hint, expires_at, consumed_at` for `/federation/admit`
- `user_groups` — `(user_id, group_namespace) PK, role, joined_at` — group-as-namespace fan-out
- `federation_pull_cursor` — leaf-side `hub_url PK, last_hub_id, updated_at`

---

## 2. Retrieval Pipeline

End-to-end orchestrator: `nima_core/api/server.py::retrieve` (line 604). Inside: `RRFRetriever.retrieve()` → `_retrieve_impl()` → `_run_parallel()` (default).

### 2.1 Cortical pre-filter (Thalamic Route)

**Files:** `cognition/cortical_filter.py:251-573`, `cognition/rrf_retriever.py:1710-1846`.

`CorticalFilterEngine` (`cortical_filter.py:251`) detects three regions from a query via pre-compiled regex:
- `detect_frontal_lobe(query)` — project/person/workspace context (with relationship-pattern routing)
- `detect_temporal_region(query)` — semantic topic
- `detect_parietal_cortex(query)` — memory type class

Results are memoized in a per-instance LRU (`_detect_cache`, 128 entries). `detect_all_regions()` returns `{lobe, region, cortex}` in a single pass.

`HippocampalQueryBuilder.build_spatial_query(lobe, region, cortex)` → `(WHERE clause, params)` with `is_ghost = 0` always added. Returns `(None, [])` for global search.

`_thalamic_route(query, namespaces)` (`rrf_retriever.py:1710`):
1. Calls `detect_all_regions()`.
2. Builds spatial SQL via `HippocampalQueryBuilder`.
3. Executes SQL against `memory_nodes` filtered by namespace + spatial clause.
4. Returns `set[int]` of memory IDs.
5. Cached in a per-retriever LRU `_thalamic_cache: dict[(query, sorted_namespaces), (timestamp, ids)]` (`rrf_retriever.py:1219-1251`). TTL applies; `invalidate_thalamic_cache(namespace=str|None)` supports per-namespace invalidation — a write to namespace `alice` only invalidates entries containing `alice`, with a global fallback (`_thalamic_global_invalidated_at: float`) when no namespace is given. Invalidation state is tracked in `_thalamic_ns_invalidated_at: dict[str, float]`; `_store_turn` passes `namespace=namespace`.

For relationship questions ("Who is X to you?"), routing is cross-persona: speaker's lobe is searched for memories about the subject, NOT the subject's own lobe (`cortical_filter.py:296-356`).

### 2.2 RRF signal stack — order of operations

`RRFRetriever._run_parallel()` (`rrf_retriever.py:1459`) runs the keyword-first protocol:

| Step | Signal | Mode | Cost | Source helper |
|---|---|---|---|---|
| 1 | `keyword` (FTS5 BM25) | **Sync, main thread** (~1-5 ms warm, ~900 ms cold scan) | Fires first | `KeywordRetriever.retrieve` (`cognition/keyword_retriever.py`) |
| 2 | `embed(query)` | Async on pool, parallel with keyword | ~28 ms warm | `embeddings.embed` |
| 3 | `vector` | Async | Skipped if keyword found ≥ `_keyword_vector_threshold` (8) hits; otherwise scoped to `keyword_ids` if any | `_retrieve_vector` (`rrf_retriever.py:675`) — three tiers: in-memory `EmbeddingCache.top_k`, `vec0` MATCH, full-scan numpy fallback |
| 4 | `response_patterns` | Async, only fires if `detect_affect_from_text(query)` non-empty | ~5 ms | `_retrieve_response_patterns` |
| 5 | `emotional` | Async, same gate as response_patterns | ~5 ms | `_retrieve_emotional` (7-D Panksepp affect signature) |
| 6 | `graph` (Hebbian 2-hop traversal) | Async, gated on `hebbian_edges > 50000` rows | ~7 ms | `GraphRetriever.retrieve_2hop` |
| 7 | `hebbian` (1-hop boost) | Async, gated on `hebbian_edges > 1500` rows | ~3 ms | `_get_hebbian_ranked` |
| 8 | `entity` (NER-backed) | Async, only if `NER_ENABLED=1` | varies | `_retrieve_entity` |

Two separate `ThreadPoolExecutor`s:
- `_pool` (max_workers=24, `rrf-fast` prefix) — vector, response_patterns, emotional, graph, hebbian, entity.
- `_slow_pool` (max_workers=256, `rrf-slow` prefix) — keyword (when run async). Generous headroom for 900 ms FTS5 orphan accumulation at high QPS.

**Wall-clock budgets** (`rrf_retriever.py:1456-1457`):
- `_VECTOR_BUDGET_SECONDS = 3.5` (must stay ≥ `embeddings._TIMEOUT=3.0`)
- `_TAIL_BUDGET_SECONDS = 0.50` (covers non-keyword tail signals; well under FastAPI's 30 s outer timeout)

Health gating: `_filter_enabled_signals` drops the keyword signal when DB health is `CORRUPT` (it'd burn its internal timeout returning nothing). `_CORRUPT_SAFE_SIGNALS` is the surviving set.

Every signal site wraps: `pool.submit(self._timed_signal(name, self._guarded(fn)), *args)`. `_guarded` runs under `guard_db_errors(path, default=[])` so a `DatabaseError` matching corruption patterns flips the health flag to `CORRUPT` and returns `[]` instead of crashing the pipeline.

### 2.3 RRF fusion

`reciprocal_rank_fusion(ranked_lists, k=60, weights=None)` (`rrf_retriever.py:329-355`):

```
score(memory_id) = Σ w_i / (k + rank_i + 1)
```

Per-list `weight=1.0` by default; `RRF_ENTITY_WEIGHT` (env var) can override the entity signal's weight.

### 2.4 Affect resonance boost

`api/server.py:706-723`. If caller provides `currentAffect` (7-element Panksepp vector), the API:
1. Fetches `retrieve_affectively_resonant_memories(conn, currentAffect)` from `unified_db.py`.
2. Adds `affectWeight * resonance_score` to each result's `score`.
3. Re-sorts.

Default `affectWeight=0.3`. Disabled by default — only fires when client sends the vector.

### 2.5 Cross-encoder reranker

**File:** `cognition/reranker.py` (`CrossEncoderReranker`, line 85). **API gate:** `api/server.py:725-733`.

Three-condition gate:
- `NIMA_RERANK=1` (server-wide, default ON)
- `req.skipRerank == False` (per-request; default `True` in `RetrieveRequest` for fast-path)
- `elapsed_first_stage < 500 ms` (latency guard — if first-stage ate the budget, don't pile on)

Two backends:
1. **Ollama** — `NIMA_LLM_MODEL` via `NIMA_LLM_BASE_URL/api/chat`, batched `BATCH_SIZE=10`, `max_time_per_call=2.0 s` speed gate (aborts batch).
2. **DeepInfra** — `Qwen/Qwen3-Reranker-4B` if `DEEPINFRA_API_KEY` present, 3 s timeout.

Availability cached for 10 s in class-level `_availability_cache`. Score cache table `reranker_cache(cache_key, score, model, created_at)` with 24 h TTL keyed by `(query_hash, backend, mem_id)`.

Over-retrieve calculation: `retrieve_k = max(req.topK * 3, 30)` when reranker can run, else `req.topK`.

### 2.6 Score normalization + confidence buckets

`CrossEncoderReranker.normalize_scores()` (line 134) and `confidence_bucket()` (line 168), called from `api/server.py:742-749`.

Normalization is min-max on the post-rerank `top_k` slice. Buckets are pinned by AC16:

| Normalized score | Confidence |
|---|---|
| `> 0.8` | `high` |
| `0.5 – 0.8` | `medium` |
| `< 0.5` | `low` |

Edge cases: single-element list → `1.0`; constant-score list → `0.0`. Normalized score and bucket are written into each result dict as `normalized_score` / `confidence`.

### 2.7 Namespace / permission filtering

**Fail-closed contract** (PR2a). Every signal SQL applies a namespace filter at the query site, **never** post-hoc:

- `_build_namespace_filter(namespaces)` (`rrf_retriever.py:124`) returns `(ns_sql, ns_params)`. Empty/None set raises `ValueError` before any SQL fires.
- Sentinel `NAMESPACE_ADMIN_ALL` short-circuits to `1=1` for trusted internal callers (admin queries). API explicitly rejects this value as a writable userId.
- API resolves the caller's authorized set via `mcp_server.namespace_resolver.resolve_read_namespaces(caller_user_id)` — typically `{user_id}`, optionally `{user_id, *groups}` from `user_groups` table or hub claim.
- Whitespace-only `userId` is treated as missing (PR2a round-3 hardening).
- For vector / vec0, post-filter via second `IN` query against `memory_nodes` because vec0 `MATCH` can't combine with arbitrary WHERE on joined tables — over-fetch ratio is `4×` to keep recall stable under heavy collisions.

### 2.8 Post-fusion adjustments

After RRF fusion, `_retrieve_impl` applies:
1. `_downweight_generic_prompts()` — multiplies score by 0.1 for memories matching `_GENERIC_RE` ("Hey! What's on your mind?" style boilerplate). Uses `EmbeddingCache.is_generic_prompt(mid)` for O(1) lookup; falls back to SQL.
2. `_apply_layer_boost()` — multiplier table per `layer`: `episodic=1.6`, `insight=1.5`, `milestone=1.4`, `core=1.4`, `semantic=1.3`, `contemplation=1.2`, `skill=1.1`, `procedural=1.1`. Layer mapping cached per memory_id with 30 s TTL.

### 2.9 Top-level handler timing

`api/server.py:670-686`: `loop.run_in_executor` wraps `retriever.retrieve` with `asyncio.wait_for(timeout=30.0)`. Timeout returns 503 (triggers nima-api.js circuit breaker on the plugin side).

---

## 3. Backend Processing Pipeline

Background workers, all coroutines or daemon threads owned by the FastAPI lifespan in `nima_core/api/server.py:147-298`.

### 3.1 Enrichment worker (`extraction_status` lifecycle)

**File:** `api/server.py::_enrichment_worker_loop` (line 1755).

Fires every `NIMA_ENRICHMENT_INTERVAL_SEC` (default 60 s), processes `NIMA_ENRICHMENT_BATCH` rows (default 10).

**Scan query** (lines 1844-1866) selects rows where:
- `text != ''`
- `timestamp < now - 60_000 ms` (60 s grace for the initial async task)
- `layer = 'input'`
- AND any of:
  - `extraction_status IS NULL` OR not in `('done', 'enriched')` — MemCell extraction missing
  - `embedding IS NULL` — sync embed failed (transient Ollama outage)
  - `ner_status != 'enriched'` — only when `NER_ENABLED`

For each stuck row, dispatches `_extract_and_persist`, `_ner_via_graph_repository`, and/or `_embed_nodes_sync` as fresh fire-and-forget tasks. The extraction functions are idempotent — they overwrite partial state.

**Circuit breaker:** after 3 consecutive failures (`_ENRICHMENT_WORKER_MAX_CONSEC_FAILURES`), exponential backoff up to 600 s (`_ENRICHMENT_WORKER_BACKOFF_MAX`). Skips iterations entirely while DB health is `CORRUPT`.

**Disabled when** `NIMA_ENRICHMENT_WORKER_ENABLED=0`.

**Path through**: `_extract_and_persist(memory_id, text)` (`api/server.py:2070`) calls `MemCellExtractor` (`cognition/memory_kernel_extractor.py`), persists to `memory_kernels` via `persist_to_db`, creates graph edges via `create_graph_edges_from_cell`, and finally writes `extraction_status='done'` (column constant `ExtractionStatus.DONE`).

### 3.2 NER backfill (`ner_status` lifecycle)

Two independent code paths share the same column.

**A. Online path:** `api/server.py::_ner_via_graph_repository` (line 2116). Called fire-and-forget from `_store_turn` line 1494. Calls `GraphRepository.add_memory_from_text(memory_id, text)` which runs NER LLM extraction → writes `entities` / `edges` rows in nima.db → flips `ner_status='enriched'` via `mark_ner_status`. On error, `mark_ner_status('error')`.

**B. Dream-time backfill:** `dream/consolidator.py::_backfill_ner_memories` (line 376). Runs as part of every nightly dream pass:
- Honors `NIMA_NER_BACKFILL_ENABLED` and `NIMA_NER_BACKFILL_LIMIT` (default 50).
- Skips when `dry_run`.
- Iterates memories where `ner_status != 'enriched'` and `text` non-empty.
- Per memory: NER extract → entities/edges write → `mark_ner_status('enriched')`.

**C. Hub-side worker:** `federation/hub_ner_worker.py::HubNERWorker` (line 39). Runs on the hub, consumes PostgreSQL `LISTEN/NOTIFY` from `pg_triggers`. Drains batches of `NIMA_HUB_NER_BATCH_SIZE` rows using `FOR UPDATE SKIP LOCKED` so multiple workers can coexist. Marks rows `'in_progress'` then writes results into AGE graph (`pg_graph`). Disabled by `NIMA_HUB_NER_ENABLED=0`.

### 3.3 Dream consolidation (SOMNI pipeline)

**Files:**
- `dream/consolidator.py` (892 lines) — `DreamConsolidator` (legacy + orchestrator)
- `dream/somni_consolidator.py` (701 lines) — `SOMNIConsolidator` (uncertainty-gated wrapper)
- `dream/uncertainty_scorer.py` — `UncertaintyScorer` with 5-component score
- `dream/pattern_detector.py`, `dream/insight_generator.py`, `dream/narrative_generator.py`

**Entry point:** `python -m nima_core.dream.consolidator` or `python -m nima_core.dream.somni_consolidator`. Cron-driven; not a daemon.

**SOMNI 5 uncertainty signals** (`uncertainty_scorer.py`):
1. `embedding isolation` (low-similarity neighbors) — weight `SOMNI_W_ISOLATION=0.30`
2. `recall frequency` (low recall_total) — weight `SOMNI_W_RECALL=0.20`
3. `Hebbian connectivity` (low edge weight sum) — weight `SOMNI_W_HEBBIAN=0.20`
4. `affect volatility` (high stdev of dominant_affect over `SOMNI_VOLATILITY_WINDOW_HOURS`) — weight `SOMNI_W_VOLATILITY=0.15`
5. `embedding drift` (delta vs neighbor mean) — weight `SOMNI_W_DRIFT=0.15`

Sum must be `1.0`. Persisted to `memory_nodes.uncertainty`.

**SOMNI three-phase run** (`somni_consolidator.py:74`):
1. `phase_reactivation` — re-fire query embed for top-percentile uncertain memories (`SOMNI_CONSOLIDATION_PERCENTILE=0.30`), build cohorts of related memories, return `_cohorts`.
2. `phase_integration` — for each cohort, run `_generate_dream_memories` (LLM-driven cluster summary) and write into `dream_memories` table; strengthen `hebbian_edges` between cohort members.
3. `phase_stabilization` — re-score uncertainty post-consolidation, update `consolidation_epoch` and `last_consolidated`, run `Darwinism.run_cycle(seeds=5)`.

Persists run metadata to `somni_consolidation_runs`. SQLite path is via `open_nima_db` (per Session-B fix mentioned in MEMORY).

**Legacy `DreamConsolidator.run()`** (`consolidator.py:633`) drives:
- Memory loading (`load_memories(conn, hours)` over `nima_dream_runs`)
- VSA blend (`blend_dream_vector` if numpy)
- Pattern detection (`PatternDetector.detect_patterns`)
- Insight generation (`InsightGenerator.generate_insights`)
- Narrative generation + markdown journal (`save_dream_markdown` to `~/.nima/dreams/`)
- DB writes to `nima_insights`, `nima_patterns`, `nima_dream_runs`
- Atomic JSON state files: `~/.nima/dreams/insights.json`, `patterns.json`, `dream_log.json`
- `dream_db_sync.sync_all()` — mirrors run output (insights/patterns/dream_runs/pruner) to alternate DBs

### 3.4 Darwinism / Hebbian tuner

**Files:** `nima_core/darwinism.py`, `nima_core/storage/hebbian_updater.py`.

**`DarwinianEngine.run_cycle(seeds=5)`** (`darwinism.py:349`): finds clusters of similar embeddings (cosine ≥ `DARWIN_THRESHOLD=0.85`), LLM-verifies duplicates, evolves each cluster (keeps strongest, ghosts the rest by setting `is_ghost=1`). Honors `DARWIN_MAX_CLUSTER=5` and `DARWIN_MIN_TEXT=20`. Called from SOMNI stabilization phase.

**`HebbianGraphUpdater`** (`hebbian_updater.py:50`):
- `update_from_query_result(activated_node_ids)` — Hebbian co-activation update on every retrieval (called by retrieve hot path)
- `get_hebbian_boost(candidates, top_results)` — returns dict of boost scores
- `decay_unused_edges(activated)` — periodic decay of unused edges
- `add_hebbian_edges_if_missing(node_ids)` — bootstrap edges between new nodes
- Writes go through `hebbian_edges` table; ordered pairs `(node_a, node_b)` with `node_a < node_b`.

### 3.5 Lucid moments

**File:** `nima_core/lucid_moments.py::LucidMoments`.

Surfaces a high-uncertainty / high-importance memory back to the user proactively. Run periodically (cron). Operations:
- `_open_source()` opens via `open_nima_db` (Session-B fix — was sqlite3.connect)
- `_score_memory()` weights uncertainty + importance + recency
- `_passes_safety()` checks for sensitive content
- `_is_good_timing()` checks recent activity
- `enrich(memory)` calls LLM to wrap into a natural-language surface
- `maybe_surface()` writes to `nima_lucid_moments` and `_strengthen_memory` boosts the source row

### 3.6 Memory kernel extractor

**File:** `cognition/memory_kernel_extractor.py::MemCellExtractor`.

Extracts `MemCell` (core_fact, memory_type, topic, importance_hint, affect_signal, entities_json, relations_json) from a memory text. Dual entry: `extract_sync` and `extract_batch` (`BATCH_SIZE` async chunks).

LLM provider via `nima_core.llm_client`; truncates to `MAX_TEXT_LENGTH=2000`. On LLM failure, falls back to `_heuristic_extract` (keyword heuristics) or `_passthrough_cell`.

Also exposes module-level helpers used at write time:
- `classify_lobe(workspace_path, who)` — derives top-level domain
- `classify_cortex(memory_type)` — maps to facts/events/discoveries/preferences/advice
- `infer_memory_type(text)` — keyword heuristics

### 3.7 Memory pruner

**File:** `nima_core/memory_pruner.py`. CLI: `python -m nima_core.memory_pruner --min-age N [--live]`.

File-based suppression registry at `~/.nima/memory/suppression_registry.json`. Distills aging conversations into compact gists via LLM (`distill_session_llm`), then suppresses originals (caller filters at read time). Restore via `--restore <id>`.

---

## 4. Plugin and Hook System

**Plugin entry:** `nima-openclaw-plugin/index.js` (~1000 lines, ES module). **Manifest:** `nima-openclaw-plugin/openclaw.plugin.json`. **API client:** `nima-openclaw-plugin/src/nima-api.js`. **Formatter:** `nima-openclaw-plugin/src/formatter.js`. **Author resolution:** `nima-openclaw-plugin/src/message-utils.js`.

### 4.1 Manifest contract

`openclaw.plugin.json` declares:
- `id: "nima-openclaw-plugin"`, `kind: "memory"`, `slot: "memory"`, `version: "4.0.0"`
- `contracts.hooks: [onMessageReceived, onBeforePromptBuild, onAfterModelResponse]`
- `server.startCommand: "python -m nima_core.api.server"`, `defaultPort: 8766`, `healthEndpoint: "/health"`
- `configSchema` exposes `topK`, `memoryTypes`, `retrieveMethod`, `userId`, `skipSubagents`, `skipHeartbeats`, `boundaryDetection`, `affectEnabled`, `identityName`, `baseline`, `formatMode` (`raw|structured|hybrid|compact`), and more.

### 4.2 Plugin module shape

Plain-module ES export pattern (matches working `skill-router` plugin). The earlier `definePluginEntry` from `openclaw/plugin-sdk` was undefined → swallowed crash. Now:

```js
export function register(api) { ... }
export const activate = register;
export default { id, name, register, activate };
```

`register(api)` capability detection (line 484-504) selects between two paths:
- **Modern (OpenClaw 3.x+):** `api.onMessageReceived` + `api.onBeforePromptBuild` + `api.onAfterModelResponse`. Uses `prompt.text`/`prompt.context` mutation pattern.
- **Legacy (OpenClaw 2.x):** `api.on('message_received'|'before_prompt_build'|'agent_end', handler)` + `ctx.inject(string)` pattern.

### 4.3 Hook lifecycle (modern path)

| Hook | When | Action |
|---|---|---|
| `onMessageReceived` ("nima-affect") | Every inbound message | `analyzeAffect(content)` (VADER) → `updateAffectStateSync(identityName, affects, intensity, baseline, conversationId)` writes `~/.nima/affect/affect_state_<identity>.json`. Fire-and-forget; min content length 2; skips `Pre-compaction` boilerplate. |
| `onBeforePromptBuild` ("nima-memory", priority 10) | Before every model call | 1. LLM affect classification (Ollama, 5 s timeout) with VADER fallback. 2. `runPrecogActionsSubcommandAsync("prepare")` then `("context")` injects `[Precognition]` block into `prompt.text`. 3. `loadDreamInsights()` reads `~/.nima/dreams/insights.json` + `patterns.json` and prepends. 4. `nimaApi.retrieve({query, topK, types, method, userId})` posts to `localhost:8766/retrieve`; response is rendered via `format(memories, {formatMode})` and prepended into `prompt.text` + `prompt.context.memories`. |
| `onAfterModelResponse` ("nima-memorize") | After model response | 1. Logs final affect drift. 2. If `memorizeEnabled`: build messages via `toNimaMessages(messages, ctx, {agentId})`, derive `workspacePath` from `ctx.workspaceDir` or session key, POST `/memorize` with `boundaryDetection`/`sessionEnded` flags. |

### 4.4 Legacy hook path

Important behavior in `registerLegacyHooks` (line 710):
- `message_received` performs **immediate user-message memorization** with `ctx._nimaImmediateMemorized = true` flag.
- `before_prompt_build` does same retrieval/precog injection via `ctx.inject(string)` (no `prompt.context` mutator).
- `agent_end` filters `m.role !== 'user'` from messages **only when** `ctx._nimaImmediateMemorized` is set, to avoid double-storage of user turns already captured. Tool calls also memorized here.

### 4.5 `who` attribution flow

The `who` column for assistant messages is derived in this order (`registerModernCapabilities` line 682, mirrored in legacy):

1. `subagentIdFrom(ctx)` — derives `subagent:<short-hex>` for spawned subagents (`isSubagent(ctx)` matches `:subagent:` in sessionKey OR `workspace-` in workspaceDir).
2. `cfg.agentId` — explicit override from plugin config.
3. `cfg.identityName` — persona (default `"nova"`, env `NIMA_IDENTITY_NAME` overrides).

User-message `who` defaults to `ctx.senderId || ctx.userId || "user"`.

This is what produces the multi-agent identities: `claude-code`, `claude-desktop`, `opencode`, `subagent:plan-executor`, `nova`, etc.

### 4.6 Skip filters

`shouldSkip(ctx, cfg)` (line 158):
- `cfg.skipSubagents=true` (default) skips subagent turns
- `cfg.skipHeartbeats=true` (default) skips `heartbeat`-marked sessions

### 4.7 Workspace path derivation

`deriveWorkspaceFromContext(ctx)` (line 165) tries:
1. `ctx.workspaceDir` directly.
2. Parses `sessionKey`: `agent:main:cron:<name>` → `cron-<name>`; `agent:<name>:...` → `<name>`.
3. Falls back to `ctx.conversationId || ctx.channelId || "general"`.

This becomes `memory_nodes.workspace_path` and feeds `classify_lobe`.

### 4.8 Affect state persistence

State path: `~/.nima/affect/affect_state_<safe-identity>.json` (or `~/.nima/affect/conversations/<safe-identity>_<safe-conv-id>.json` when conversation-scoped).

Mechanics: 7-D `[SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]` vector with archetype baselines (`guardian`, `explorer`, `warrior`, `sage`, `empath`, `stoic`); time-decay back to baseline (`DECAY_RATE=0.1` per hour); blend strength 0.8; momentum 0.3; baseline pull 0.005.

Behavioral overlay written to `~/.openclaw/workspace/AFFECT_OVERLAY.md` when deviation from baseline ≥ 0.05.

### 4.9 LLM affect classification

`classifyAffectLLM(text)` (line 72):
- POST `localhost:11434/v1/chat/completions` with `NIMA_LLM_MODEL` (default `ministral-3:14b-cloud`)
- 5 s `AbortController` timeout
- Strict JSON-only response template; falls back to VADER (`src/affect/vader-affect.js`) on timeout/parse failure

---

## 5. Environment Settings

Single source of truth: `nima_core/config.py`. Loads `~/.nima/.env` BEFORE reading any env vars (so dotenv values populate `os.environ.setdefault`). Warns once on legacy aliases (`NIMA_DB`, `NIMA_SQLITE_DB`, `LILU_WORKSPACE`, `NIMA_LLM_BASE`, `NIMA_LLM_KEY`).

### 5.1 Storage / paths

| Var | Default | Purpose |
|---|---|---|
| `NIMA_HOME` | `~/.nima` | Root for memory, dreams, locks, federation keys |
| `NIMA_DB_PATH` | `$NIMA_HOME/memory/nima.db` | Canonical DB |
| `NIMA_MEMORY_DIR` | `$NIMA_HOME/memory` | |
| `NIMA_DATA_DIR` | `$NIMA_HOME/memory` | |
| `NIMA_DREAMS_DIR` | `$NIMA_HOME/dreams` | |
| `OPENCLAW_WORKSPACE` | `~/.openclaw/workspace` | |
| `OPENCLAW_CONFIG` | `~/.openclaw/openclaw.json` | |
| `NIMA_WRITE_LOCK_STRICT` | unset | When `1`, enables drift detector that warns on writes outside `with_writer_lock` |

### 5.2 LLM / embeddings

| Var | Default | Purpose |
|---|---|---|
| `NIMA_LLM_PROVIDER` | `""` | `openai`, `ollama`, etc. |
| `NIMA_LLM_API_KEY` | `""` | |
| `NIMA_LLM_BASE_URL` | `""` | |
| `NIMA_LLM_MODEL` | `""` | NER, pruner, dream synthesis, reranker |
| `NIMA_DISTILL_MODEL` | `""` | Pruner-specific override |
| `NIMA_BOT_NAME` | `bot` | Per-bot scoping in dream tables |
| `NIMA_AFFECT_MODEL` | `""` | Hebbian pattern recording is disabled when unset (saves 18 s/request) |
| `NIMA_OLLAMA_BASE_URL` | `http://localhost:11434` | |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `VOYAGE_API_KEY` / `DEEPINFRA_API_KEY` | | |
| `NIMA_HMAC_KEY` | `""` | |

### 5.3 Retrieval tuning

| Var | Default | Purpose |
|---|---|---|
| `NIMA_RERANK` | `1` | Server-wide reranker switch |
| `NIMA_EMBEDDING_CACHE` | `1` | In-memory embedding-matrix cache |
| `NER_ENABLED` | `1` | Enables entity signal in RRF |
| `RRF_ENTITY_WEIGHT` | `1.0` | Entity-list weight in RRF fusion |
| `AFFECT_MODULATION_ENABLED` | `1` | |
| `OPENCLAW_SESSION_KEY` | `cron` | Default session_key for session-less calls |

### 5.4 Background processing

| Var | Default | Purpose |
|---|---|---|
| `NIMA_API_PORT` | `8766` | |
| `NIMA_API_HOST` | `127.0.0.1` | |
| `NIMA_REQUIRE_OLLAMA` | `0` | When `1`, fail loudly at boot if Ollama missing |
| `NIMA_DB_HEALTH_INTERVAL_SEC` | `300` | Background `quick_check` cadence |
| `NIMA_ENRICHMENT_WORKER_ENABLED` | `1` | |
| `NIMA_ENRICHMENT_INTERVAL_SEC` | `60` | |
| `NIMA_ENRICHMENT_BATCH` | `10` | |
| `NIMA_NER_BACKFILL_ENABLED` | `1` | |
| `NIMA_NER_BACKFILL_LIMIT` | `50` | Per dream-pass |
| `ENTITY_LIFECYCLE_MIN_COUNT` | unset | Lifecycle phase detection — None = disabled |

### 5.5 SOMNI / dream

| Var | Default | Purpose |
|---|---|---|
| `SOMNI_ENABLED` | `1` | |
| `SOMNI_CONSOLIDATION_PERCENTILE` | `0.30` | Top fraction of uncertain memories selected |
| `SOMNI_SLEEP_LEARNING_RATE` | `0.03` | |
| `SOMNI_NOISE_STD` | `0.02` | |
| `SOMNI_SLEEP_EPOCHS` | `3` | |
| `SOMNI_K_NEIGHBORS` | `10` | |
| `SOMNI_MAX_DREAM_MEMORIES` | `20` | |
| `SOMNI_MIN_CLUSTER_SIZE` | `3` | |
| `SOMNI_VOLATILITY_WINDOW_HOURS` | `2.0` | |
| `SOMNI_W_ISOLATION` | `0.30` | Must sum to 1.0 with the next four |
| `SOMNI_W_RECALL` | `0.20` | |
| `SOMNI_W_HEBBIAN` | `0.20` | |
| `SOMNI_W_VOLATILITY` | `0.15` | |
| `SOMNI_W_DRIFT` | `0.15` | |
| `NIMA_DREAM_HOURS` | `24` | Lookback window |
| `NIMA_DREAM_MAX_MEMORIES` | `500` | |
| `NIMA_MAX_INSIGHTS` | `500` | |
| `NIMA_MAX_PATTERNS` | `200` | |
| `NIMA_MAX_DREAM_LOG` | `100` | |
| `DARWIN_THRESHOLD` | `0.85` | Cosine-sim cluster threshold |
| `DARWIN_MAX_CLUSTER` | `5` | |
| `DARWIN_MIN_TEXT` | `20` | |
| `DELTA_DECAY_RATE` | `0.01` | |
| `DELTA_GHOST_THRESH` | `0.05` | |
| `DELTA_BATCH_SIZE` | `500` | |
| `DELTA_DRY_RUN` | `0` | |

### 5.6 Federation

| Var | Default | Purpose |
|---|---|---|
| `NIMA_FEDERATION_ROLE` | `disabled` | `disabled` / `leaf` / `hub` |
| `NIMA_FEDERATION_HUB_URL` | `""` | Leaf points at this; required for sync daemon |
| `NIMA_FEDERATION_NODE_ID` | `""` | Leaf identity; falls back into `userId` resolution |
| `NIMA_FEDERATION_ADMIN_NODE_ID` | `nima-hub-admin` | Hub admin's node_id |
| `NIMA_FEDERATION_KEY_PATH` | `$NIMA_HOME/federation/hub.key` | Ed25519 private key location |
| `NIMA_FEDERATION_SYNC_INTERVAL_SECS` | `10` | Push/pull cadence |
| `NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS` | `300` | Proactive refresh window |
| `NIMA_FEDERATION_JWT_TTL_SECS` | `86400` | New JWT lifetime |
| `NIMA_FEDERATION_PULL_LIMIT` | `100` | Per pull request |
| `NIMA_FEDERATION_DEDUP_ENABLED` | `1` | Hub-side near-dup collapse on `/federation/retrieve` |
| `NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD` | `0.92` | |
| `NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER` | `2` | Over-fetch ratio for survivors after dedup |
| `NIMA_GATEWAY_ID` | `""` | |
| `NIMA_HUB_NER_ENABLED` | `1` | |
| `NIMA_HUB_NER_BATCH_SIZE` | `10` | |
| `NIMA_HUB_GRAPH_NAME` | `nima_kg` | AGE graph name |
| `NIMA_HUB_ER_ENABLED` | `1` | Entity resolver |
| `NIMA_HUB_ER_BATCH_SIZE` | `25` | |
| `NIMA_HUB_ER_THRESHOLD_AUTO` | `0.85` | Auto-merge threshold |
| `NIMA_HUB_ER_THRESHOLD_REVIEW` | `0.65` | Flag-for-review threshold |
| `NIMA_HUB_ER_CROSS_NAMESPACE` | `0` | |
| `NIMA_PG_HOST` | `localhost` | |
| `NIMA_PG_PORT` | `5433` | |
| `NIMA_PG_DATABASE` | `nima` | |
| `NIMA_PG_USER` | `nima` | |
| `NIMA_PG_PASSWORD` | `""` | |

### 5.7 Monitoring

| Var | Default |
|---|---|
| `NIMA_MONITOR_BOT_TOKEN` | `""` |
| `NIMA_MONITOR_CHAT_ID` | `""` |

### 5.8 Misc

| Var | Default | Purpose |
|---|---|---|
| `NIMA_LOG_LEVEL` | `INFO` | |
| `NIMA_CAPTURE_CLI` | `scripts/capture.py` if present | Pruner shells out for LLM distillation |
| `NIMA_TRACKED_FILES` | `MEMORY.md,LILU_STATUS.md` | |

---

## 6. Federation Architecture

### 6.1 Topology

```
                  ┌──────────────────────────────────────┐
                  │               HUB NODE               │
                  │  PostgreSQL + Apache AGE (graph)     │
                  │  pgvector cosine retrieval           │
                  │  Hub NER worker → AGE                │
                  │  Hub embedding worker (NULL fill)    │
                  │  Hub entity resolver (auto-merge)    │
                  │  /federation/* endpoints (FastAPI)   │
                  └──┬─────────────────────────────────┬─┘
                     │push+pull, JWT-Bearer            │
                     │                                 │
              ┌──────▼──────┐                  ┌───────▼─────┐
              │  LEAF NODE  │                  │  LEAF NODE  │
              │  nima.db    │                  │  nima.db    │
              │  Sync daemon│                  │  Sync daemon│
              └─────────────┘                  └─────────────┘
```

Hub mounts `nima_core.federation.hub_endpoints.router` on the same FastAPI app at `/federation/*` (`api/server.py:318-321`). Leaf runs `_sync_daemon_loop` from `federation/sync_daemon.py` as a lifespan asyncio task.

### 6.2 JWT (Ed25519)

**File:** `nima_core/federation/jwt.py`.

- `load_or_create_ed25519_keypair(key_path)` — private key written `chmod 0600`. Path from `NIMA_FEDERATION_KEY_PATH`.
- `sign_jwt(payload, priv_bytes)` / `verify_jwt(token, pub_bytes, grace_seconds=0)` — JWS compact serialization, `EdDSA` alg, 60 s grace on `/token/refresh`.
- `decode_jwt_unverified(token)` — used by sync_daemon to peek at `exp` for proactive refresh.
- `RevocationList` — thread-safe in-memory list, 30 d TTL; backed by `admission_keys.status='revoked'` rows on disk.
- `generate_admission_token(node_id_hint, ttl_seconds=3600)` / `consume_admission_token(token)` — single-use admission tokens persisted in `admission_tokens` (so the mint CLI and the live hub can coordinate). Single-use enforced via SQL `WHERE consumed_at IS NULL AND expires_at >= ?` UPDATE plus in-process `_ADMISSION_LOCK`.

### 6.3 Hub endpoints

**File:** `nima_core/federation/hub_endpoints.py`. `APIRouter(prefix="/federation")`.

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /admit` | Body `admission_token` | Admit new leaf; consumes one-shot token, mints initial JWT, upserts `admission_keys` (PG primary + SQLite fallback) |
| `POST /token/refresh` | Bearer (60 s grace) | Mint new JWT for caller |
| `POST /ingest` | Bearer | Leaf pushes a memory; `origin_node` always pulled from claims (never body); `namespace` must match `claims.user_id` or be in `claims.groups` |
| `POST /retrieve` | Bearer | Multi-signal RRF over PG (`hub_rrf.retrieve_hub_rrf`) → fallback to PG vector (`pg_storage.retrieve_memories_pg`) → fallback to PG recent (`get_recent_memories_pg`) → fallback to local SQLite via `_retriever_factory()` |
| `POST /pull` | Bearer | Cursor-based delta pull for sync daemon |
| `POST /forget` | Bearer | Mark `federation_forget_pending=1` |
| `POST /revoke` | Bearer | Add node to revocation list |
| `GET /groups` | Bearer | Return caller's groups |
| `GET /metrics` | Bearer | Prometheus-style scrape |
| `POST /narrative` | Bearer | Window-day narrative aggregation |
| `GET /graph/entities` | Bearer | AGE graph dump |
| `GET /graph/neighbors/{name}` | Bearer | k-hop graph traversal |
| `GET /graph/cross_device` | Bearer | Cross-device entity links |

Every 401/403 path bumps `federation_auth_failures_total{reason}` via `metrics.record_auth_failure`. Reasons are bounded labels: `missing_header`, `expired`, `invalid`, `revoked`.

### 6.4 PG primary / SQLite fallback pattern

**File:** `nima_core/federation/pg_fallback.py`.

`pg_with_sqlite_fallback(pg_fn, sqlite_fn, warn_label)` wraps every endpoint that needs durable PG state. Usage decorator form:

```python
@pg_fallback(sqlite_fn=_sqlite_groups, warn_label="groups")
def _pg_groups(user_id: str) -> list:
    return pg_storage.get_user_groups_pg(user_id)
```

On any non-`(TypeError|ValueError|AssertionError)` exception, logs WARN with the label, opens `get_unified_conn(NIMA_DB_PATH)`, calls `sqlite_fn(conn, *args, **kwargs)`. `TypeError`/`ValueError`/`AssertionError` re-raise so genuine bugs aren't masked.

This is critical: hub-side endpoints can degrade to local SQLite if PostgreSQL is briefly unreachable, returning `federation_status="sqlite-fallback"` to the caller so the leaf knows it got degraded data.

### 6.5 Sync daemon (leaf push/pull)

**File:** `nima_core/federation/sync_daemon.py::_sync_daemon_loop`.

Runs every `_SYNC_INTERVAL` (default 10 s). Each iteration:
1. Bootstrap: read JWT from `$NIMA_FEDERATION_KEY_PATH.with_suffix(".jwt")` if `_JWT_TOKEN` is None.
2. Open one shared `httpx.AsyncClient` + one shared `get_unified_conn(NIMA_DB_PATH)` per iteration.
3. Proactive refresh: `_token_needs_refresh(token, NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS)` → call `/token/refresh` reusing client.
4. **Push phase** (`_run_push_phase`):
   - Re-queue rows with `federation_sync_status='failed' AND federation_retry_count < 10 AND federation_next_retry_at <= now`.
   - Fetch `LIMIT 100` rows where `federation_sync_status='pending'`.
   - For each, POST `/federation/ingest`. On 200 with valid `hub_memory_id`: `UPDATE federation_sync_status='synced', hub_memory_id=...`. On 401: `_refresh_token` then retry once. On other errors: exponential backoff `30s → 1h cap`, increment `federation_retry_count`, write `federation_last_error[:500]`.
5. **Pull phase** (`_run_pull_phase`):
   - Read cursor from `federation_pull_cursor` for `hub_url`.
   - POST `/federation/pull` with `{cursor, limit=NIMA_FEDERATION_PULL_LIMIT}`.
   - `_apply_pulled_memories` does `INSERT OR IGNORE` against unique `(origin_node, origin_local_id)` — re-pulls are no-ops. Skips rows whose `origin_node == local_node_id` as belt-and-suspenders.
   - Advance cursor to `payload.next_cursor`.

Network/timeout errors log at debug; HTTP 4xx/5xx log at WARN with truncated detail.

### 6.6 Dedup pattern

**File:** `nima_core/federation/dedup.py`.

`collapse_near_duplicates(results, embeddings_by_id, threshold)` — over-fetches `top_k * NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER` rows, computes pairwise cosine, collapses pairs ≥ threshold (default 0.92) into single result with `duplicate_count > 1` and `duplicate_origins` populated with the merged rows' origin_node values.

Records `record_dedup_event("missing_embedding"|"collapsed"|"exceptions")` for observability.

### 6.7 Hub PG schema

`storage/pg_migrations/` (4 numbered SQL files):

| File | Purpose |
|---|---|
| `001_federation_hub_schema.sql` | Core `memories`, `entity_inventory`, indexes |
| `002_hub_age_graph.sql` | AGE graph extension + nima_kg graph |
| `003_rls.sql` | Row-Level Security policies for namespace isolation |
| `004_entity_resolution.sql` | `entity_resolution_pairs` + pg_trgm trigger for ER worker seeding |

### 6.8 Hub-side workers (started by lifespan when `NIMA_FEDERATION_ROLE='hub'`)

| Worker | File | Purpose |
|---|---|---|
| `HubNERWorker` | `federation/hub_ner_worker.py` | Drains hub memories needing NER; LISTEN/NOTIFY on `nima_hub_ner` channel; `FOR UPDATE SKIP LOCKED` for multi-worker safety |
| `HubEmbeddingWorker` | `federation/hub_embedding_worker.py` | Backfills NULL embeddings for newly-ingested rows; batch_size 20 |
| `HubEntityResolver` | `federation/hub_entity_resolver.py` | Drains `entity_resolution_pairs` (seeded by trgm trigger on entity_inventory); auto-merges at `NIMA_HUB_ER_THRESHOLD_AUTO=0.85`, flags review at `NIMA_HUB_ER_THRESHOLD_REVIEW=0.65`. Combined score: `0.40*trgm + 0.25*token + 0.10*prefix + 0.25*graph` |

---

## 7. Architectural Decisions, Tech Debt, Open Questions

### 7.1 Intentional design decisions

| Decision | File:Line | Rationale |
|---|---|---|
| `sqlean.extensions.enable_all()` once at import time | `unified_db.py:58-61` | Per-connection call mutated SQLite global registry mid-FTS5 query → bus errors |
| `_SCHEMA_INITIALIZED_PATHS` per-process schema-init cache | `unified_db.py:31-43, 406-441` | Running migrations on every connection serialized parallel signal retrieval on the schema lock — sub-ms queries became multi-second hangs |
| `_CheckpointOnCloseConn.close()` does `DELETE→WAL` round-trip | `unified_db.py:310-345` | Without it, sqlite_vec shadow-table WAL frames make nima.db unreadable from stdlib sqlite3 |
| `namespace TEXT DEFAULT ''` not `'lilu'` | `unified_db.py:537-539` | Hardcoded tenant default silently mis-tenanted writes from non-default users |
| Empty namespace set raises `ValueError` | `rrf_retriever.py:1197-1201` | Fail-closed is the only safe default for multi-tenant |
| Vector over-fetch ratio `4×` after vec0 MATCH | `rrf_retriever.py:752-754` | vec0 can't combine MATCH with arbitrary WHERE; post-filter ratio empirically chosen for federation density |
| Reranker default `skipRerank=True` per-request | `api/server.py:431` | Latency-sensitive callers get fast path; client opts in to reranker |
| Reranker 500 ms first-stage gate | `api/server.py:728` | If first-stage already burned the budget, don't pile on |
| Two ThreadPoolExecutors (fast + slow) | `rrf_retriever.py:541-578` | FTS5 keyword's 900 ms tail orphans starved fast signals when sharing |
| `_thalamic_cache` invalidated per-namespace on local write | `rrf_retriever.py:501-510, server.py:1535-1539` | Cache otherwise hides freshly-written memories from spatial pre-filter; per-namespace invalidation avoids over-broad cache drops on multi-tenant writes |
| `_writer` decorator commits at outermost frame | `unified_db.py:111-119` | Reentrant writer-lock with single commit point preserves transaction integrity |
| All federation `origin_node` always from JWT claims, never body | `hub_endpoints.py:313-323` | Closes spoofing vector |
| Auto-migration 007 runs on first connect | `unified_db.py:454-465` | Eliminates separate ops step for users upgrading from `memory_graph.db`-era v3.x |

### 7.2 Known tech debt

**`connection_pool.py` removed (this PR).**
`nima_core/connection_pool.py` (166 lines, `SQLiteConnectionPool`) was dead code — no production paths used it — and was deleted in this PR. Alongside that cleanup, `hebbian_updater.py` (7 call sites) and `protocol_store.py` were migrated from raw `sqlite3.connect` to `open_nima_db`.

**`db_health.detect_concurrent_writers` 500 ms `BEGIN IMMEDIATE` probe.**
File: `db_health.py:420-447`. Opens a new stdlib connection with `timeout=0.5` and tries `BEGIN IMMEDIATE; COMMIT`. Returns True if it raises `SQLITE_BUSY`. Two known gaps:
- A reader holding a SHARED lock can mask an actual concurrent writer because `BEGIN IMMEDIATE` only waits for write locks.
- 500 ms is short enough that on a slow filesystem (NFS, network-mount) the probe can return False even though another writer is mid-transaction.
Currently logged at startup only; not used for live gating. Acceptable as-is since false negatives only delay corruption discovery.

**Shell scripts in `/scripts/` shadow Python entry points.**
Examples: `scripts/nima_claude_hook.py`, `scripts/nima_agent_hook.py`, `scripts/capture.py`. Some are user-facing CLIs, some are imported by `nima_core/cli/capture.py`. Inventory and consolidation deferred. Risk: divergence between Python module entry and shell script copy.

**`memory_graph.db` legacy file detection.**
Migration 007 auto-runs and writes a `.retired` sentinel; on a fresh install with no legacy file, this is a no-op. But the `_try_merge_graph_db` warning log fires `WARN` on any non-`("no_source_file", "already_migrated")` skip — could be noisy on edge cases.

**Dual `extraction_status` terminal values (`'done'` and `'enriched'`).**
`status_constants.ExtractionStatus.DONE = 'done'`, but the enrichment scan accepts BOTH `'done'` and `'enriched'` (`api/server.py:1861, 1880`). Older code wrote `'enriched'`; new code writes `'done'`. Should be normalized post-migration.

**Hardcoded paths in dream consolidator.**
`~/.nima/dreams/insights.json`, `~/.nima/dreams/patterns.json`, `~/.nima/dreams/dream_log.json` — atomic JSON writes. Plugin reads these directly via `loadDreamInsights()`. A move to single-DB-of-record is a Session-C item per memory.

**`hub_rrf.retrieve_hub_rrf` falls back to vector on any exception.**
Hub-side RRF (multi-signal vector + keyword + entity over PG/AGE) is best-effort. On failure, `hub_endpoints.py:443-450` warns and falls back to PG vector. If PG vector also fails: PG recent. If that fails: local SQLite via `_retriever_factory()`. Long fallback chain; correct behavior, but error path is hard to monitor. Each layer logs WARN.

**Plugin precognition CLI invoked via `execFile` per prompt build.**
`runPrecogActionsSubcommandAsync("prepare")` and `("context")` spawn Python subprocess per call (`index.js:441-461`, 8 s timeout). Not async-cached. Cost: ~50-200 ms per prompt build. A push-based / FFI replacement would shave latency. Tracked via `precognitions/prepare` HTTP endpoint (server-side cache with 4 h `PREP_TTL`) — plugin mostly uses this now via HTTP, but the subprocess fallback remains.

**Lifespan startup runs synchronous `_db_health_monitor.start()` before async warmups.**
`api/server.py:172-176`. The health monitor is a daemon thread, not async; if its first `quick_check` is slow, lifespan still proceeds. Edge case: corrupt DB at boot — `mark_db_corrupt` fires but warmup of `RRFRetriever` still attempts to open the same DB. Each retriever init is wrapped in try/except, but hot path now encounters CORRUPT health on every retrieve → drops keyword signal → degraded but functional.

### 7.3 Open questions for next session

1. **Resolved: `connection_pool.py` deleted.** `hebbian_updater.py` (7 sites) and `protocol_store.py` migrated to `open_nima_db`.
2. **Should `extraction_status` legacy `'enriched'` value be migrated to `'done'`** to remove the OR clause in scans?
3. **Hub-side fallback chain depth** — PG-RRF → PG-vector → PG-recent → local-SQLite is four layers deep. Is this all intentional, or is one layer redundant?
4. **Dream JSON state files** — are they source of truth or replicated to nima.db? Plugin reads from JSON; SOMNI writes to both. Consolidation question for §6 of master plan.
5. **`_keyword_vector_threshold=8`** — empirical value. Worth re-validating after recent FTS5 perf work?
6. **Reranker cache key includes backend identifier** but availability cache is class-level. Two reranker instances with different DeepInfra keys in the same process would share the Ollama-availability cache but not the score cache — correct, but undocumented.
7. **`writer_lock` cross-process flock auto-rotates stale lock file inode** when holder PID is dead (`open.py:309-336`). What happens if rotation races with another process creating the file? Brief window where two writers could both acquire — bounded by 5 s retry window. Has this been stressed under contention?
8. **Federation `pg_with_sqlite_fallback` swallows generic Exception** but re-raises `TypeError|ValueError|AssertionError`. Does this list cover all cases the operator wants surfaced? E.g. would a `psycopg2.errors.UniqueViolation` get masked into a SQLite fallback that silently succeeds?
9. **Hub-side AGE graph** — what's the recovery story if the AGE extension is uninstalled mid-flight on the PG primary? Worker logs WARN on `_graph_ok=False`; queries fail; no auto-recovery.
10. **Resolved: per-namespace invalidation implemented.** `invalidate_thalamic_cache(namespace=str|None)` added; a write to namespace `alice` only invalidates entries containing `alice`. `_store_turn` passes `namespace=namespace`. Global fallback (`_thalamic_global_invalidated_at`) retained for namespace-less invalidations.

---

## References

### Storage core
- `nima_core/storage/open.py` — single hardened entry point
- `nima_core/storage/unified_db.py:348-451` — `get_unified_conn` construction
- `nima_core/storage/unified_db.py:506-554` — `_MEMORY_NODE_COLUMN_MIGRATIONS`
- `nima_core/storage/unified_db.py:606-1099` — `_create_schema` DDL and indexes
- `nima_core/storage/db_health.py:357-412` — `with_writer_lock`
- `nima_core/storage/db_health.py:461-489` — `SAFETY_PRAGMAS`
- `nima_core/storage/status_constants.py` — `ExtractionStatus`, `NERStatus`
- `nima_core/storage/migrations/nima_runner.py` — numbered migration runner
- `nima_core/storage/migrations/007_merge_memory_graph.py` — auto-merged at first connect
- `nima_core/config.py` — single source of truth for env vars

### Retrieval
- `nima_core/api/server.py:604-794` — `/retrieve` handler (top-level orchestration)
- `nima_core/cognition/rrf_retriever.py:329-355` — `reciprocal_rank_fusion`
- `nima_core/cognition/rrf_retriever.py:1117-1391` — `RRFRetriever.retrieve` / `_retrieve_impl`
- `nima_core/cognition/rrf_retriever.py:1459-1700` — `_run_parallel` keyword-first protocol
- `nima_core/cognition/rrf_retriever.py:675-822` — `_retrieve_vector` (3-tier fast path)
- `nima_core/cognition/rrf_retriever.py:1710-1846` — `_thalamic_route` cortical pre-filter
- `nima_core/cognition/rrf_retriever.py:1899-1997` — `_apply_spatial_strategy` strict/boost/auto
- `nima_core/cognition/cortical_filter.py:251-507` — `CorticalFilterEngine`
- `nima_core/cognition/cortical_filter.py:510-624` — `HippocampalQueryBuilder`
- `nima_core/cognition/reranker.py:85-563` — `CrossEncoderReranker` (Ollama + DeepInfra)
- `nima_core/cognition/reranker.py:134-183` — `normalize_scores` + `confidence_bucket`
- `nima_core/cognition/keyword_retriever.py` — FTS5 BM25 sub-retriever
- `nima_core/cognition/graph_retriever.py` — Hebbian 2-hop traversal
- `nima_core/cognition/embedding_cache.py` — In-memory embedding matrix

### Background processing
- `nima_core/api/server.py:147-298` — FastAPI `_nima_lifespan`
- `nima_core/api/server.py:1314-1545` — `_store_turn` (write hot path)
- `nima_core/api/server.py:1755-1911` — `_enrichment_worker_loop`
- `nima_core/api/server.py:2070-2160` — `_extract_and_persist`, `_ner_via_graph_repository`
- `nima_core/cognition/memory_kernel_extractor.py` — `MemCellExtractor`, `classify_lobe/cortex`, `infer_memory_type`
- `nima_core/dream/consolidator.py:633` — `DreamConsolidator.run`
- `nima_core/dream/consolidator.py:376-531` — `_backfill_ner_memories`
- `nima_core/dream/somni_consolidator.py:74-218` — `SOMNIConsolidator.run` (3-phase)
- `nima_core/dream/uncertainty_scorer.py` — 5-component uncertainty
- `nima_core/darwinism.py:166-405` — `DarwinianEngine.run_cycle`
- `nima_core/storage/hebbian_updater.py:50-432` — `HebbianGraphUpdater`
- `nima_core/lucid_moments.py:64-525` — `LucidMoments`
- `nima_core/memory_pruner.py` — Distillation + suppression registry

### Plugin / hooks
- `nima-openclaw-plugin/openclaw.plugin.json` — Manifest
- `nima-openclaw-plugin/index.js:472-523` — `register/activate/default-export` plain-module pattern
- `nima-openclaw-plugin/index.js:526-707` — `registerModernCapabilities` (OpenClaw 3.x+)
- `nima-openclaw-plugin/index.js:710-913` — `registerLegacyHooks` (OpenClaw 2.x)
- `nima-openclaw-plugin/src/nima-api.js` — HTTP client to localhost:8766
- `nima-openclaw-plugin/src/formatter.js` — `format(memories, {formatMode})` rendering
- `nima-openclaw-plugin/src/message-utils.js` — `toNimaMessages`, `toNimaToolCalls`, `subagentIdFrom`

### Federation
- `nima_core/federation/hub_endpoints.py` — FastAPI router `/federation/*`
- `nima_core/federation/hub_endpoints.py:418-579` — `_retrieve_pg` four-layer fallback chain
- `nima_core/federation/sync_daemon.py` — Leaf push/pull daemon
- `nima_core/federation/jwt.py` — Ed25519 JWT, admission tokens, revocation list
- `nima_core/federation/pg_fallback.py` — `pg_with_sqlite_fallback` decorator
- `nima_core/federation/pg_storage.py`, `pg_graph.py`, `pg_listener.py`, `pg_triggers.py`
- `nima_core/federation/hub_rrf.py` — Hub-side RRF over PG
- `nima_core/federation/hub_ner_worker.py`, `hub_embedding_worker.py`, `hub_entity_resolver.py`
- `nima_core/federation/dedup.py:collapse_near_duplicates` — semantic near-dedup
- `nima_core/storage/pg_migrations/*.sql` — PG hub schema

### Misc
- `nima_core/dream_db_sync.py` — Dream output → alternate DB sync
- `nima_core/cognition/precog_actions.py` — `prepare()`, `get_prep_context()`, `get_active_precognitions()`
- `nima_core/precognition/engine.py` — `NimaPrecognition.run_mining_cycle`
- `nima_core/precognition/storage.py` — Precognition v2 schema with `status` constraint

