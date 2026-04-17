# Changelog

All notable changes to NIMA Core will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- **Claude Code native hooks** (`scripts/nima_claude_hook.py`) — Now auto-detects and parses both old (`~/.claude/transcripts/`) and new (`~/.claude/projects/`) transcript formats. Added support for `AssistantResponse` hook event (per-turn persistence) alongside existing `Stop` event. Hook now extracts messages from new Claude Code JSONL format with `type`, `message`, and nested content fields. [Documentation](docs/CLAUDE_CODE_HOOKS.md)

## [4.0.2] - 2026-04-17

### Added

- **Windows cross-platform writer lock** (PR #294) — `writer_lock` in `nima_core/storage/open.py` now uses `msvcrt.locking` on Windows and `fcntl.flock` on POSIX (macOS + Linux). Both backends release automatically on process exit, so SIGKILL / task-kill cannot leave a stale lock. Removes the previous POSIX-only restriction.
- **`NERExtractor.extract_with_confidence()`** — new extraction method that emits per-item confidence scores (0.0–1.0) via `SYSTEM_PROMPT_WITH_CONFIDENCE`. Items below `min_confidence` threshold are dropped before returning. Same return shape as `extract()` with an added `confidence` key per entity and relation.

### Changed

- **README redesigned** (PR #293) — complete rewrite covering Federation/Hive Mind Hub+Leaf architecture, Multi-Agent Memory Capture, SOMNI dream consolidation, and updated performance benchmarks.
- **Docs audit** — post-PR-289/290 documentation updated; completed specs and historical plans archived to `docs/archive/`.

## [4.0.1] - 2026-04-17

### Added
- **OpenClaw plugin hooks modernized** (PR #289) — Plain-module export pattern (`register(api)` / `export default { id, name, register, activate }`) replaces non-existent `definePluginEntry`. Modern hooks: `onMessageReceived`, `onBeforePromptBuild`, `onAfterModelResponse`. Legacy hooks: `message_received`, `before_prompt_build`, `agent_end`. Plugin loads from `~/.openclaw/extensions/` with `slot: "memory"` manifest.
- **Database connection hardening** (PR #290) — `_create_nima_conn` in `nima_core/api/server.py` now routes through `open_nima_db` (sqlean+sqlite_vec stack) instead of bare `sqlite3.connect`. `open_nima_db` honors caller-supplied timeout on writable connections. Fixes mmap race / disk I/O error bug from concurrent writers.
- **DB hardening (Tier 1) complete** — `open_nima_db` + `writer_lock` in `nima_core/storage/open.py`, `SAFETY_PRAGMAS`, `_CheckpointOnCloseConn`, CI guard in `tests/storage/test_no_raw_sqlite_connect.py`. MIGRATION_PENDING list in the test cleared.
- **Multi-agent capture standardization** — `scripts/nima_claude_hook.py`, `scripts/nima_agent_hook.py`, `scripts/opencode_hook.sh` — Claude Code + OpenCode + subagents all write with distinct `who` identities.
- **Federation sync daemon JWT bootstrap** — `nima_core/federation/sync_daemon.py` now loads JWT from disk at startup.
- **NER writes routed to nima.db** — All NER backfill/enricher writes route to `nima.db` (not `memory_graph.db`).
- **Write-time Person entity normalization** (`GraphRepository._normalize_entity_name()`) — underscores and hyphens between word characters are replaced with spaces for `Person` entities at upsert time (e.g. `"david_dorta"` → `"david dorta"`). Prevents near-duplicate Person entities from being stored.
- **`scripts/ner_backfill.py`** — parallel NER backfill using `ThreadPoolExecutor` (`--workers`, default 4). LLM calls run concurrently; DB writes are serialized via a lock. Supports `--model`, `--batch`, `--limit`, and `--dry-run` flags.
- **`scripts/normalize_person_entities.py`** — one-time Person entity near-duplicate cleanup. Phase 1 auto-merges entities whose names are identical after stripping non-alphanumeric characters (winner = highest `mention_count`). Phase 2 reports prefix/substring candidates for manual review. Phase 3 (`--purge-noise`) removes generic/pronoun entities (`you`, `me`, `i`, `user`, `family`, …).

### Fixed

- **Migration executor crash on schema_version re-insert** — changed `INSERT INTO schema_version` to `INSERT OR REPLACE` in `MigrationExecutor._record_migration()`. Previously, retrying a failed migration would crash with a UNIQUE constraint violation because the failed attempt had already inserted a `success=0` row.
- **Migration executor skips missing tables** — `_execute_sql_safely()` now guards both `ALTER TABLE ADD COLUMN` and `CREATE INDEX ON <table>` statements: if the target table does not exist in the current DB, the statement is silently skipped rather than raising `OperationalError`. Fixes migration 12 (`precognition_v2_schema`) when applied to `memory_graph.db` which does not contain the `precognitions` table.
- **`SchemaHelpers.get_create_index_table()`** — new static method parses `CREATE [UNIQUE] INDEX … ON table_name(…)` and returns the table name; used by the executor to skip index creation on non-existent tables.

- **Precognition REST endpoints** — `POST /precognitions/prepare` (fire-and-forget cache refresh) and `GET /precognitions?top_k=N` replace the previous subprocess call in the OpenClaw plugin. `top_k` is bounded `Query(5, ge=1, le=50)` to prevent resource exhaustion.
- **ContextGenerator wired into plugin** — compact format injected into `prompt.context.precognition`; rich format into `prompt.context.precognitionSystemBlock`.
- **Hebbian seeder** (`nima_core/precognition/hebbian_seeder.py`) — derives `hebbian_edges` from memory-node entity co-occurrence. Runs in engine when `COUNT(hebbian_edges) < 100`; idempotent, batch-insert via `executemany`.
- **`evaluated`, `expired`, `resolved` prediction outcomes** in `PrecognitionStorage.record_accuracy()` — previously only `hit`/`miss` were handled.
- **Schema cache mtime invalidation** in `precog_actions._precog_schema_has_source_predictors()` — re-probes `PRAGMA table_info` when DB file mtime changes, covering live migrations without process restart.

- OpenClaw plugin replaced subprocess `precog_actions` call with REST — eliminates Python subprocess spawn latency on every hook invocation.
- `preparePrecognitions()` fire-and-forget now logs non-ok status via `log.debug` instead of silently swallowing stale-cache signals.
- `/precognitions/prepare` error detail opaqued to `"prepare_failed"` — was leaking internal exception strings via HTTP response.
- `_PRECOG_HAS_SOURCES` module cache was never invalidated after live schema migrations; now keyed on DB file mtime.

## [4.0.0] - 2026-04-04

### Breaking Changes

- **LadybugDB backend removed** — `NIMA_DB_BACKEND`, `NIMA_LADYBUG_DB`, and `NIMA_USE_LADYBUG` env vars are no longer recognized. Unified SQLite is now the sole backend.
- **HiveBus removed** — Redis pub/sub class removed from `hive_mind.py`; Redis is no longer a dependency.
- **Store path changed** — `ladybug_store.py` → `unified_store.py`.
- **Recall path changed** — `ladybug_recall.py` → `unified_recall.py` (RRF 4-signal retrieval).
- **kuzu / real_ladybug / Redis dependencies** — no longer required and should be removed from any custom environments.

### Added

- **SOMNI-NIMA uncertainty-gated dream consolidation engine**
  - `UncertaintyScorer` with 5-signal scoring: embedding isolation, recall frequency, Hebbian connectivity, affect volatility, and embedding drift.
  - `SOMNIConsolidator`: three-phase consolidation pipeline (reactivation → integration → stabilization).
  - Dream memory generation from cluster Gaussians (generative replay).
  - Uncertainty-aware Darwinism fitness scoring.
  - Uncertainty-modulated decay rates.
  - Enhanced Lucid Moments scoring (certainty + consolidation recency).
  - Uncertainty-weighted precognition confidence.
- **PrecogActions** wired into the recall hook pipeline.
- **ResponseModulator** wired into response generation.
- **VSA dream vectors** stored in `dream_vectors` table; queryable via cosine similarity.
- **Precognition retrieval** now uses embedding cosine similarity (was bag-of-words).
- **15 `SOMNI_*` configuration parameters** added to `config.py`.
- **Graceful `sqlean` / `sqlite_vec` import fallback** — process no longer crashes when extensions are absent.
- **Migration v8** — `hebbian_edges` schema unification.
- **Migration v9** — SOMNI columns.
- **`dream_memories` table** for generative replay storage.
- **`somni_consolidation_runs` table** for consolidation run tracking.
- **49 new test files** covering all changes in this release.

### Changed

- Unified SQLite is now the sole storage backend; all LadybugDB code paths removed.
- **RRF retrieval** with 4 signals (vector ANN, FTS5 BM25, graph traversal, Hebbian boost) replaces LadybugDB hybrid search.
- `KeywordRetriever` now queries `memory_fts` (was `chunks_fts`).
- `hebbian_edges` schema unified to `node_a` / `node_b` / `co_activations` column names.
- `memories_vec` populated at store time via `insert_memory_vec()` (previously never written on store).
- `build_from_memories()` is now incremental (was a destructive full wipe).
- Darwinism runs on SQLite paths (was gated to `.lbug` only).
- 60+ direct `os.environ` reads consolidated into `config.py`.
- Connection pool adopted more broadly across the codebase.

### Removed

- LadybugDB / kuzu / real_ladybug code paths — 6 files deleted, 12+ modules cleaned.
- `HiveBus` class and Redis dependency.
- `ladybug_store.py`, `ladybug_recall.py`, `ladybug_guard.py`.
- `scripts/init_ladybug.py`, `scripts/migrate_sqlite_to_ladybug.py`.
- `tests/test_cypher_security.py`.
- `MIGRATION_READINESS.md`, `SKILL.md` (root-level artifacts).

### Fixed

- `hebbian_edges` schema mismatch between `unified_db.py` and `hebbian_updater.py`.
- `memories_vec` never populated at store time (zero INSERT statements existed).
- `KeywordRetriever` queried wrong FTS table (`chunks_fts` instead of `memory_fts`).
- Migration v7 `memories_vec` DDL missing `memory_id` column.
- Migration v8 references to non-existent columns (made idempotent).
- `unified_retrieve()` crashing without `sqlite_vec` (now graceful fallback).
- `dream_db_sync` permanent no-op on fresh installs.
- Entity lookup ignoring type in `(name, type)` uniqueness constraint.
- Failed NER attempts permanently blocking retries.
- Dream vector dimension mismatch producing bad similarity scores.
- `backfill_ner` offset pagination skipping rows.
- `delta_scorer` global `NIMA_DB_PATH` no-op reassignment.

## [3.1.0] - 2026-03-20

### Added
- **LadybugDB column migrations** (`init_ladybug.py`) — `MEMORYNODE_COLUMN_MIGRATIONS` list with idempotent `ALTER TABLE MemoryNode ADD IF NOT EXISTS` loop. Schema drift can no longer silently recur after install. Wired into `upgrade.sh` (Step 5) and `doctor.sh` (schema drift check).
- **`scripts/migrate_sqlite_to_ladybug.py`** — Idempotent one-shot SQLite → LadybugDB migration. Supports `--dry-run`, `--force`, `--verbose`. Batch size 100; skips by `id` (safe to re-run).
- **Canonical LLM env vars** (`nima_core/llm_config.py`) — `NIMA_LLM_PROVIDER`, `NIMA_LLM_API_KEY`, `NIMA_LLM_MODEL`, `NIMA_LLM_BASE_URL` as the single source of truth for all LLM config. Provider inferred from base URL when not set. Old provider-specific vars (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) preserved as silent-only fallbacks.
- **Readiness thresholds for cron jobs** — Lucid moments and precognition are now silent no-ops until sufficient data exists. Configurable via CLI flags:
  - Lucid moments: `--min-total-memories` (default 25), `--min-candidate-count` (default 3)
  - Precognition: `--min-memory-count` (default 25), `--min-pattern-count` (default 2), `--min-pattern-confidence` (default 0.35), `--min-prediction-confidence` (default 0.6)
  - Precog actions: `MIN_PRECOG_COUNT` (default 1), `MIN_PRECOG_CONFIDENCE` (default 0.6)
- **`allowSubagentRecall`** feature in `nima-recall-live` — sub-agents can read NIMA memories when flag is set; writes are always blocked for sub-agents.
- **Updated `.env.example`** — fully documents all current env vars with inline defaults and grouped sections.

### Fixed
- `ProtocolNode` schema: `INTEGER` → `INT64` (Kùzu does not accept `INTEGER` type).
- `INSTALL.md`: venv path corrected from `~/.nima/.venv` → `~/.nima/venv`.
- `before_response_send` hook removed from `nima-affect` (hook does not exist in OpenClaw); tone hint injection moved to `before_agent_start` via `formatAffectContext()`.
- Shell quoting bug in safe `.env` parser — replaced `source`/`.` with `grep | cut` to prevent arbitrary shell execution.
- `python3 -m pip` used throughout scripts instead of bare `pip`.
- Bare `except` blocks replaced with specific exception types; `print()` debug calls replaced with proper `logging` calls.
- Ghost export, recall dict, connection leak, and composite index issues.
- N+1 queries in `hebbian_updater` — `executemany` UPSERT + batch `IN` query.

### Changed
- `NIMA_DB_BACKEND` is now the canonical backend selector (`sqlite` | `ladybug`). Legacy vars `NIMA_STORE` and `NIMA_LADYBUG_ENABLED=true` map via fallback chain.
- `upgrade.sh` — `init_ladybug.py` gated on `NIMA_DB_BACKEND=ladybug`; decoupled from `HAS_SQLITE` gate.
- `doctor.sh` — schema drift now increments `ISSUES` counter; `NIMA_STORE` refs replaced with `NIMA_DB_BACKEND`.
- `install.sh` — added `--sqlite` / `--ladybug` / `--no-interactive` flags + interactive LadybugDB prompt (skipped when stdin is not a TTY).
- All LLM-using modules refactored to use `resolve_llm_config()` from `nima_core/llm_config.py`: `llm_client.py`, `lucid_moments.py`, `precognition.py`, `memory_pruner.py`, `dream/*`, `darwinism.py`, `config.py`.

## [3.0.4] - 2026-02-23

### Fixed
- Darwinian memory — ghost verification LLM call stability under high load
- nima-query CLI — correct handling of empty result sets
- install.sh — idempotent directory creation on fresh installs
- Various README and documentation alignment fixes

### Changed
- Version bump: 3.0.0 → 3.0.4
- All versions in README and SKILL.md aligned to 3.0.4

## [3.0.0] - 2026-02-23

### Added
- **Darwinian Memory** (`nima_core/darwinism.py`) — Clusters similar memories via cosine similarity, marks duplicates as ghosts via LLM verification. Survival-of-the-fittest approach: semantically redundant memories fade out over time.
- **Installer** (`install.sh`) — One-command setup: LadybugDB, hooks, directories, embedder config.
- **OpenClaw hooks bundled** — All three hooks (`nima-memory`, `nima-recall-live`, `nima-affect`) ship with `index.js` entry points in `openclaw_hooks/`.
- **nima-query CLI** — Unified database query interface across SQLite and LadybugDB backends.

### Changed
- All cognitive modules unified under single package import surface.
- README rewritten with full architecture diagram and configuration reference.
- Version bump: 2.5.0 → 3.0.0 (major — signals stable cognitive stack)

## [2.5.0] - 2026-02-21

### Added
- **Hive Mind** (`nima_core/hive_mind.py`) — Multi-agent memory sharing via shared DB + optional Redis pub/sub. `build_agent_context()` aggregates memories across agents; `capture_agent_result()` stores agent outputs.
- **Precognition** (`nima_core/precognition.py`) — Temporal pattern mining → predictive memory pre-loading. Mines recurring patterns from episodic memory; generates predictions for upcoming contexts.
- **Lucid Moments** (`nima_core/lucid_moments.py`) — Spontaneous surfacing of emotionally-resonant memories. Safety features: trauma filtering, quiet hours, daily caps.

### Changed
- Version bump: 2.4.0 → 2.5.0

## [2.4.0] - 2026-02-20

### Added
- **Dream Consolidation** (`nima_core/dream_consolidation.py`) — Nightly synthesis engine. Extracts insights and patterns from episodic memory via LLM; writes structured dream logs to `~/.nima/dreams/`.

### Changed
- Version bump: 2.3.0 → 2.4.0

## [2.3.0] - 2026-02-19

### Added
- **Memory Pruner** (`nima_core/memory_pruner.py`) — Episodic distillation engine. Distills old conversation turns into semantic gists via LLM, suppresses raw noise in 30-day limbo. Configurable: `NIMA_DISTILL_MODEL`, `NIMA_DB_PATH`, `NIMA_DATA_DIR`, `NIMA_CAPTURE_CLI`. Pure stdlib (no `anthropic` package needed).
- **Logging** (`nima_core/logging_config.py`) — Singleton logger with file + console handlers. `NIMA_LOG_LEVEL` env var.
- **Metrics** (`nima_core/metrics.py`) — Thread-safe counters, timings, gauges. `Timer` context manager. Tagged metric support.
- **Connection Pool** (`nima_core/connection_pool.py`) — SQLite connection pool with WAL mode, max 5 connections, thread-safe.
- **Ollama embedding support** — `NIMA_EMBEDDER=ollama` with `NIMA_OLLAMA_MODEL` configuration.

### Fixed
- `__init__.py` — `__all__` NameError (used before definition)
- Memory pruner — Cypher injection prevention via layer whitelist
- Connection pool — Thread-safe `_waiters` counter, no double-decrement
- Logging — Correct log directory path (`NIMA_DATA_DIR/logs`, not parent)
- Metrics — Tagged metrics no longer overwrite each other in `get_summary()`

### Changed
- Version bump: 2.2.0 → 2.3.0
- Python requirement: 3.8+ (was 3.11+)
- All hardcoded paths replaced with env vars for portability

## [2.2.0] - 2026-02-19

### Added
- **VADER Affect Analyzer** — Contextual sentiment replacing lexicon-based detection
- **4-Phase Noise Remediation** — Empty validation → heartbeat filter → dedup → metrics
- **Resilient hook wrappers** — Auto-retry with exponential backoff and jitter
- **Ecology scoring** — Memory strength, decay, recency, surprise, dismissal in recall
- **Suppression registry** — File-based memory suppression with 30-day limbo

### Fixed
- Null contemplation layer crash
- Duplicate VADER/emotion lexicon keys
- Negation logic (proper 2-word window)
- Hardcoded venv paths → dynamic `os.homedir()`
- `--who` CLI filter (was a no-op)
- `maxRetries` clamped ≥ 1 in resilient wrapper
- Debug logging gated behind `NIMA_DEBUG_RECALL`
- Division by zero in cleanup script
- Ruff E701 lint issues

### Changed
- Recall token budget: 500 → 3000
- Shebang: hardcoded path → `#!/usr/bin/env python3`
- Turn IDs: full millisecond timestamps

## [2.1.0] - 2026-02-17

### Added
- Pre-release of VADER and noise remediation (shipped in v2.2.0)

## [2.0.3] - 2026-02-15

### Security
- Fixed path traversal vulnerability in affect_history.py (CRITICAL)
- Fixed temp file resource leaks in 3 files (HIGH)

### Fixed
- Corrected non-existent `json.JSONEncodeError` → `TypeError`/`ValueError`
- Improved exception handling — replaced 5 generic catches with specific types

### Improved
- Better error visibility and debugging throughout

## [2.0.1] - 2026-02-14

### Fixed
- Thread-safe singleton with double-checked locking

### Security
- Clarified metadata requirements (Node.js, env vars)
- Added security disclosure for API key usage

## [2.0.0] - 2026-02-13

### Added
- **LadybugDB backend** with HNSW vector search (18ms query time)
- **Native graph traversal** with Cypher queries
- **nima-query CLI** for unified database queries
- SQL/FTS5 injection prevention
- Path traversal protection
- Temp file cleanup
- API timeouts (Voyage 30s, LadybugDB 10s)
- 348 unit tests with full coverage

### Performance
- 3.4x faster text search (9ms vs 31ms)
- 44% smaller database (50MB vs 91MB)
- 6x smaller context tokens (~30 vs ~180)

### Fixed
- Thread-safe singleton initialization

## [1.2.1] - 2026-02-10

### Added
- 8 consciousness systems (Φ, Global Workspace, self-awareness)
- Sparse Block VSA memory
- ConsciousnessCore unified interface

## [1.2.0] - 2026-02-08

### Added
- 4 Layer-2 composite affect engines
- Async affective processing
- Voyage AI embedding support

## [1.1.9] - 2026-02-05

### Fixed
- nima-recall hook spawning new Python process every bootstrap
- Performance: ~50-250x faster hook recall

---

## Release Notes Format

Each release includes:
- **Added** — New features
- **Changed** — Changes to existing functionality
- **Deprecated** — Soon-to-be removed features
- **Removed** — Removed features
- **Fixed** — Bug fixes
- **Security** — Security improvements
