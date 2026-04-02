# NIMA Unified SQLite Readiness Report

**Prepared by:** Stella ⭐  
**Date:** 2026-03-28  
**Status:** ✅ **CUTOVER COMPLETE**

---

## Executive Summary

NIMA now runs on a single SQLite-first runtime: `~/.nima/memory/nima.db`.

The old split-store era (`graph.sqlite`, `embedding_cache.db`, `ladybug.lbug`) is no longer the active runtime path. Legacy files may still exist as backups, but current modules, cron jobs, and health checks should all target `nima.db`. Native Python 3.14 is a validated runtime path; a dedicated `~/.nima/venv` is no longer required.

---

## 1. Canonical Runtime

- **Database:** `~/.nima/memory/nima.db`
- **Backend model:** Unified SQLite
- **Extensions:** `sqlite-vec`, `sqlean`, optional `GraphQLite`
- **Python runtime:** Native `python3` or project-local uv environment

### Active Tables
- `memory_nodes`
- `memory_edges`
- `memory_turns`
- `memory_fts`
- `memories_vec`
- `nima_insights`, `nima_patterns`, `nima_dream_runs`
- `nima_lucid_moments`, `nima_suppressed_memories`, `nima_pruner_runs`

---

## 2. Legacy Files

These may still be present after migration, but they are **not** part of the recommended runtime path:

| File | Current role |
|------|--------------|
| `graph.sqlite` | Legacy backup / migration source only |
| `embedding_cache.db` | Legacy backup / migration source only |
| `ladybug.lbug` | Legacy archive only; not used by the unified runtime |

If retained, label them clearly as backup/legacy artifacts.

---

## 3. Current Operator Guidance

### Recommended run style

```bash
cd /Users/nova/.openclaw/workspace/nima-core
python3 -m nima_core.api.server
```

Or, from a repo checkout using uv:

```bash
cd /Users/nova/.openclaw/workspace/nima-core
uv run python -m nima_core.api.server
```

### Migration verification

```bash
ls -lh ~/.nima/memory/nima.db
sqlite3 ~/.nima/memory/nima.db ".tables"
curl http://localhost:8766/health
```

---

## 4. Cutover Notes

- All new development should use `nima_core.storage.unified_db`.
- Cron and automation examples should invoke the same Python interpreter used for the live runtime.
- New installs should not instruct users to create `~/.nima/venv`.
- Legacy Ladybug references should be kept only when explicitly marked historical or archival.

---

## 5. Rollback Reality

Rollback means restoring from legacy backups or reinstalling an older release intentionally. It is no longer a normal operational path for current NIMA docs.

---

## 6. Historical Note

Earlier drafts of this document described a planned or in-progress migration away from split storage and Ladybug-backed vector search. That migration is complete. This file now documents the post-cutover state only.
