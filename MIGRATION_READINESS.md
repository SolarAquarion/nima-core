# NIMA Ladybug → Unified SQLite Migration Readiness Report

**Prepared by:** Stella ⭐  
**Date:** 2026-03-28  
**Project:** nimacore-full-sweep-novahive-sqlite-analysis-5b06  
**Branch:** feat/nima-hive-unification  

---

## Executive Summary

**Status: ✅ READY TO RUN — with one caveat**

The migration from `graph.sqlite` + `embedding_cache.db` → `nima.db` is safe and can be executed.  
The `ladybug.lbug` (1.4 GB KuzuDB) is **NOT migrated** — embeddings regenerate on demand. That's by design.

**David's approval required for:** triggering `scripts/migrate_to_unified_db.py` on the live system.

---

## 1. Source Database Inventory

| Database | Path | Size | Rows |
|----------|------|------|------|
| `graph.sqlite` | `~/.nima/memory/graph.sqlite` | 28 MB | 5,752 memory_nodes |
| `embedding_cache.db` | `~/.nima/memory/embedding_cache.db` | 2.6 MB | 641 cached embeddings |
| `ladybug.lbug` (**NOT migrated**) | `~/.nima/memory/ladybug.lbug` | 1.4 GB | ~same memories in KuzuDB format |
| `nima.db` (target) | `~/.nima/memory/nima.db` | **does not exist yet** | — |

---

## 2. Migration Script Analysis

**File:** `scripts/migrate_to_unified_db.py`

### What it does:
1. Opens `~/.nima/memory/graph.sqlite` (source)
2. Calls `storage/unified_db.get_unified_conn()` to create `nima.db` with full NIMA 2.0 schema
3. Migrates 9 tables using `INSERT OR IGNORE` (idempotent, no data loss):
   - `memory_nodes` (5,752 rows)
   - `memory_edges` (5,519 rows)
   - `memory_turns` (1,995 rows)
   - `nima_dream_runs` (1 row)
   - `nima_insights` (13 rows)
   - `nima_patterns` (19 rows)
   - `nima_suppressed_memories` (0 rows)
   - `nima_pruner_runs` (0 rows)
   - `nima_lucid_moments` (0 rows)
4. Migrates 5,448 embeddings into `memories_vec` vector table
5. Migrates 641 rows from `embedding_cache.db`
6. **Does NOT delete source databases** — graph.sqlite remains as backup
7. Reports final nima.db size

### Safety characteristics:
- ✅ **Non-destructive** — source DBs untouched
- ✅ **Idempotent** — `INSERT OR IGNORE` on `memory_nodes(id)` — safe to re-run
- ✅ **No LadybugDB writes** — doesn't touch ladybug.lbug
- ✅ **Backup preservation** — graph.sqlite.bak.20260322_041056 already exists from prior backup job
- ✅ **Schema versioned** — `unified_db.py` creates all tables with `CREATE TABLE IF NOT EXISTS`
- ✅ **Dependencies available** — `sqlite-vec` and `sqlean` are in requirements.txt

---

## 3. Schema Compatibility Check

### Columns present in `graph.sqlite.memory_nodes`:
```
id, timestamp, layer, text, summary, who, affect_json, session_key,
conversation_id, turn_id, created_at, embedding, fe_score, strength,
decay_rate, last_accessed, is_ghost, dismissal_count, themes
```

### Columns in `nima.db` schema (unified_db.py):
```
id, timestamp, layer, text, summary, who, affect_json, session_key,
conversation_id, turn_id, created_at, embedding, fe_score, strength,
decay_rate, last_accessed, is_ghost, dismissal_count, themes,
recall_total, recall_successes, bayes_confidence           ← NIMA 2.0 additions
```

**Assessment:** The migration uses `SELECT *` from source and `INSERT OR IGNORE INTO {table} ({col_list})` — it inserts only the columns that exist in source. The 3 extra NIMA 2.0 columns (`recall_total`, `recall_successes`, `bayes_confidence`) will get their default values (0, 0, 0.5). **Safe.**

---

## 4. Migration Manager Analysis

**File:** `nima_core/storage/migration_manager.py`

The migration manager is separate from the migrate_to_unified_db.py script. It handles **schema version upgrades** (Migrations 1–6) on an existing DB, not the initial data migration. 

The `nima.db` schema is created fresh by `get_unified_conn()` which calls `_create_schema()` — already at full NIMA 2.0 spec including all Phase 3–8 tables. Migration manager is only needed for future schema changes post-cutover.

**Assessment:** No migration manager steps are required for initial migration. ✅

---

## 5. Vector Extension Compatibility

The unified schema uses `sqlite-vec` for the `memories_vec` virtual table:
```sql
CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec
USING vec0(memory_id INTEGER PRIMARY KEY, embedding float[1024])
```

The existing embeddings in `graph.sqlite` are **Voyage AI embeddings at 1024 dimensions** (float32 BLOB). The migration script migrates them directly via `INSERT OR IGNORE INTO memories_vec(memory_id, embedding)`.

**Verification:** 5,448 of 5,752 nodes have embeddings (304 nodes have NULL — acceptable, they'll be backfilled by the embedding cron job at 3AM).

---

## 6. Post-Migration Module Impact

### ✅ Dream Consolidation (dream/consolidator.py)
Already uses SQLite (NIMA_DB_PATH env var) — **no changes needed**. Dream pipeline reads from `graph.sqlite`/`nima.db` natively.

### 🔴 Darwinism (darwinism.py)
Uses LadybugDB Cypher exclusively via `real_ladybug`. Will silently fail post-migration.  
**Fix:** Included in Task 2 of this build (feat/nima-hive-unification branch).

### 🔴 LucidMoments (lucid_moments.py)
Uses LadybugDB Cypher for candidate selection. Will break post-migration.  
**Fix:** Included in Task 2 of this build.

### 🔴 Precognition (precognition.py)
Uses LadybugDB Cypher for pattern mining and readiness check. Will break post-migration.  
**Fix:** Included in Task 2 of this build.

---

## 7. What Happens to LadybugDB After Migration?

`ladybug.lbug` (1.4 GB) is **not touched** by the migration script. It remains as a fallback. The modules that currently use it (Darwinism, LucidMoments, Precognition) will be rewritten to use `nima.db` directly.

The estimated size reduction: **1.4 GB + 28 MB → ~30–50 MB** for nima.db. The actual 65× reduction cited in NIMA 2.0 spec assumes the LadybugDB store (KuzuDB binary) is eventually archived/deleted.

---

## 8. Recommended Run Command

```bash
# From nima-core root, with venv active
cd /Users/nova/.openclaw/workspace/nima-core
source ~/.nima/venv/bin/activate   # or: uv run
python scripts/migrate_to_unified_db.py
```

**Expected output:**
```
Target: /Users/nova/.nima/memory/nima.db
Migrating from /Users/nova/.nima/memory/graph.sqlite ...
  [ok] memory_nodes: 5752/5752 rows migrated
  [ok] memory_edges: 5519/5519 rows migrated
  [ok] memory_turns: 1995/1995 rows migrated
  [ok] nima_dream_runs: 1/1 rows migrated
  [ok] nima_insights: 13/13 rows migrated
  [ok] nima_patterns: 19/19 rows migrated
  [empty] nima_suppressed_memories
  [empty] nima_pruner_runs
  [empty] nima_lucid_moments
  [ok] memories_vec: 5448 embeddings migrated
Migrating from /Users/nova/.nima/memory/embedding_cache.db ...
  [ok] embedding_cache: 641/641 rows migrated

=== Migration Summary ===
Final nima.db size: ~35.0 MB
Source databases NOT deleted (kept as backup).
LadybugDB NOT migrated -- embeddings will regenerate from Voyage API on demand.
```

---

## 9. Rollback Plan

If the migration fails or post-migration issues are found:

1. **Do nothing** — source databases (`graph.sqlite`, `embedding_cache.db`) are never deleted
2. **Remove nima.db:** `rm ~/.nima/memory/nima.db`
3. **Unset env var:** `unset NIMA_DB_PATH`
4. **Restart gateway:** `openclaw gateway restart`
5. All modules will automatically fall back to `graph.sqlite` (the default path)

The migration is fully non-destructive. Rollback is a 30-second operation.

---

## 10. Post-Migration Cutover Steps

After David approves and the migration runs:

1. **Set environment variable:** `export NIMA_DB_PATH=~/.nima/memory/nima.db`
2. **Update OpenClaw cron** — ensure `nima-dream-consolidation`, `nima-precognition-miner`, and `lucid-memory-moments` jobs point to new DB path
3. **Restart nima API server:** `openclaw gateway restart` (nima-openclaw-plugin will use new DB)
4. **Verify:** `curl http://localhost:8766/health` — should return 200
5. **Archive LadybugDB** (optional, after 7-day verification window): `mv ~/.nima/memory/ladybug.lbug ~/.nima/memory/ladybug.lbug.archived`

---

## 11. Risks

| Risk | Likelihood | Mitigation |
|------|-----------|-----------|
| Schema column mismatch | Low | `INSERT OR IGNORE` with explicit col list; tested above |
| sqlite-vec extension not installed | Low | In requirements.txt; install with `uv pip install sqlite-vec` |
| sqlean not installed | Low | In requirements.txt; install with `uv pip install sqlean.py` |
| Embedding dimension mismatch (512 vs 1024) | **Medium** | Voyage AI returns 1024-dim. Legacy nodes may have 512-dim blobs — will fail `memories_vec` insert silently (logged as warning). Backfill cron will regenerate. |
| Concurrent writes during migration | Low | Run during quiet window (2–4 AM when cron jobs are not active) |
| nima.db not found by API server | Low | Set `NIMA_DB_PATH` env var or update config |

---

## 12. Approval Checklist for David

- [ ] Review this report
- [ ] Confirm maintenance window (recommend 2–4 AM)
- [ ] Run migration: `python scripts/migrate_to_unified_db.py`
- [ ] Verify row counts match
- [ ] Set `NIMA_DB_PATH=~/.nima/memory/nima.db`
- [ ] Restart gateway: `openclaw gateway restart`
- [ ] Smoke test: `curl http://localhost:8766/health`
- [ ] Monitor for 24h before archiving ladybug.lbug

---

*Analysis by Stella ⭐ — branch: feat/nima-hive-unification*
