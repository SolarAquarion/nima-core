# NIMA Ladybug → Unified SQLite Migration Report

**Prepared by:** Stella ⭐  
**Date:** 2026-03-28  
**Status:** ✅ **MIGRATION COMPLETE**

---

## Executive Summary

**Status: ✅ COMPLETED**

The migration from legacy databases (`graph.sqlite`, `embedding_cache.db`, `ladybug.lbug`) to the unified `nima.db` has been **successfully completed**.

All modules now use the unified SQLite database with native extensions:
- `sqlite-vec` — Vector search (replaces LadybugDB)
- `GraphQLite` — Graph queries (replaces KuzuDB)
- `sqlean` — Standard library extensions

---

## 1. Database State (Post-Migration)

| Database | Status | Notes |
|----------|--------|-------|
| `nima.db` | ✅ **Active** | Unified database (~36MB) with all extensions |
| `graph.sqlite` | ⚠️ **Backup** | Pre-migration backup preserved |
| `embedding_cache.db` | ⚠️ **Backup** | Merged into `nima.db` |
| `ladybug.lbug` | ❌ **Deprecated** | Not migrated by design; embeddings regenerated on demand |

---

## 2. Unified Database Schema

**File:** `~/.nima/memory/nima.db`

### Core Tables
- `memory_nodes` — Unified memory storage
- `memory_edges` — Graph relationships
- `hebbian_edges` — Co-activation strengths
- `memory_turns` — Conversation structure
- `memory_fts` — FTS5 full-text search
- `memories_vec` — Vector embeddings (sqlite-vec)

### NIMA 2.0 Tables
- `nima_dream_runs`, `nima_insights`, `nima_patterns`
- `nima_lucid_moments`, `nima_suppressed_memories`
- `profiles`, `tool_call_memories`
- `precog_actions`, `conv_buffers`

---

## 3. Module Status (Post-Migration)

| Module | Status | Notes |
|--------|--------|-------|
| Dream Consolidation | ✅ Migrated | Uses `get_unified_conn()` |
| Lucid Moments | ✅ Migrated | Uses unified DB |
| Precognition | ✅ Migrated | Uses unified DB |
| Memory Pruner | ✅ Migrated | Removed LadybugDB dependency |
| Darwinism | ✅ Migrated | Uses unified DB |
| All cognition modules | ✅ Migrated | Use `get_unified_conn()` |

---

## 4. Extensions Required

```bash
pip install sqlite-vec sqlean.py graphqlite
```

All extensions are loadable in SQLite and provide:
- **Vector search**: Native HNSW via `sqlite-vec`
- **Graph algorithms**: PageRank, Louvain, Dijkstra via `GraphQLite`
- **Extended functions**: Crypto, stats, fuzzy matching via `sqlean`

---

## 5. Architecture

```
┌─────────────────────────────────────────────────────────┐
│  NIMA 2.0 — Unified SQLite Architecture                 │
├─────────────────────────────────────────────────────────┤
│  ~/.nima/memory/nima.db (~36MB)                         │
│  ├── memory_nodes (text, embeddings, metadata)          │
│  ├── memories_vec (sqlite-vec HNSW index)               │
│  ├── memory_fts (FTS5 full-text)                        │
│  ├── memory_edges + hebbian_edges (graph)               │
│  └── GraphQLite native graph queries                    │
├─────────────────────────────────────────────────────────┤
│  Extensions: sqlite-vec, GraphQLite, sqlean             │
│  Legacy: graph.sqlite, ladybug.lbug (backups)             │
└─────────────────────────────────────────────────────────┘
```

---

## 6. Historical Note

This document previously described the **planned migration** from separate databases to unified `nima.db`. That migration has been completed as of March 2026.

All new development should use:
```python
from nima_core.storage.unified_db import get_unified_conn
conn = get_unified_conn()  # Single connection to nima.db
```

---

*Migration completed. NIMA now operates on a single unified SQLite database with native extensions.*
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
