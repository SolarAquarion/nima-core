# NIMA Schema Migration Guide

## Overview

NIMA Core has evolved from a split database architecture to a unified SQLite database. This guide explains the migration path and schema differences.

---

## Schema History

### Phase 1: Split Storage (Pre-3.2.0)

**Files:**
- `graph.sqlite` — Graph relationships, entities, edges
- `ladybug.lbug` / Kùzu — legacy vector store kept only for historical migration context
- `embedding_cache.db` — Cached embeddings

**Managed by:** `nima_core/storage/migrations/` (LEGACY)

**Tables:**
- `entities` — Entity extraction results
- `edges` — Entity-entity relationships
- `relationships` — Legacy relation table (renamed to edges in v7)
- `memory_entities` — Memory-entity junction
- `schema_version` — Migration tracking

### Phase 2: Unified Database (3.2.0+)

**File:** `~/.nima/memory/nima.db`

**Managed by:** `nima_core/storage/unified_db.py` (CANONICAL)

**Tables:**
- `memory_nodes` — Core memory storage (replaces entities as primary storage)
- `memory_edges` — Memory-memory relationships
- `memory_turns` — Conversation structure
- `memory_fts` — Full-text search (FTS5)
- `memories_vec` — Vector embeddings (sqlite-vec)
- `entities` — Extracted entities (from Knowledge Graph)
- `knowledge_relations` — Entity-entity relationships (new schema)
- `memory_kernels` — Structured memory metadata
- `hebbian_edges` — Co-activation patterns
- `bayes_scores` — Confidence tracking
- ...and more

### Phase 3: Health, Repair & Enrichment (3.3.0+)

**File:** `~/.nima/memory/nima.db` (same location)

**Managed by:**
- `nima_core/storage/db_health.py` — safety pragmas, integrity gate, `guard_db_errors`, `with_writer_lock`, `detect_concurrent_writers`
- `nima_core/storage/db_health_monitor.py` — background `quick_check` daemon
- `nima_core/cognition/embedding_cache.py` — in-memory L2-normalized matrix + generic-prompt set
- `scripts/ops/` — backup, repair, bench, enrich_and_clean, disaster-recovery row copy

**What changed:**

1. **Safety pragmas on every connection** — WAL, synchronous=NORMAL,
   busy_timeout=5 s, mmap=256 MB, cache=64 MB, wal_autocheckpoint=1000,
   journal_size_limit=6 MB. Set by `apply_safety_pragmas(conn)` inside
   `get_unified_conn` on every open.
2. **Integrity gate on first open** — runs `PRAGMA quick_check` once per
   DB path per process and populates the runtime health flag
   (`DBHealthStatus` ∈ {UNKNOWN, OK, CORRUPT}). A background monitor
   re-checks every 5 minutes (tunable via `NIMA_DB_HEALTH_INTERVAL_SEC`).
3. **`guard_db_errors` at every query site** — translates
   `DatabaseError: database disk image is malformed` into a logged
   ERROR + health-flag flip + empty result, instead of a pipeline crash.
4. **Signal degradation** — when health is CORRUPT, `RRFRetriever`
   auto-drops the FTS5 keyword signal via `_filter_enabled_signals`.
5. **Writer serialization** — `with_writer_lock()` is a process-wide
   mutex wrapped around the `_store_turn` write path.
   `detect_concurrent_writers` probes for cross-process writers at API
   startup (the most common corruption source).
6. **Clean-shutdown WAL checkpoint** — the FastAPI lifespan shutdown
   hook runs `PRAGMA wal_checkpoint(TRUNCATE)`. **Never use `kill -9`
   on the NIMA API**; SIGTERM only.
7. **Composite indexes added** — `idx_mn_region_ns` and
   `idx_mn_cortex_ns` on `memory_nodes(region, namespace)` and
   `memory_nodes(cortex, namespace)`, partial where the column is not
   NULL. Without these the thalamic spatial prefilter did a 30 k-row
   table scan per relationship query.
8. **Embedding cache** — hot read path for vector retrieval now goes
   through an in-memory L2-normalized NumPy matrix. vec0 is still the
   on-disk format; the cache is a read-through optimization.
9. **Entity type canonicalization** — `entities.type` is constrained
   to an uppercase canonical set (PERSON, CONCEPT, TECHNOLOGY, TOOL,
   PRODUCT, PROJECT, ORG, EVENT, LOCATION, DATE, URL, EMAIL,
   IP_ADDRESS, AGENT). Older installs that wrote mixed case
   (`PERSON` + `Person`) get normalized by
   `enrich_and_clean.py --phases 3,4`.
10. **Orphan edges cleaned** — legacy installs accumulated dangling
    `memory_edges` / `hebbian_edges` rows pointing at memories that
    had been suppressed or ghosted. `enrich_and_clean.py --phases 1,2`
    removes them.
11. **Enrichment backfill** — `memory_nodes.core_fact`, `topic`,
    `memory_type`, `cortex`, `entities`, `relationships`,
    `affect_signal`, `importance_hint` are all guaranteed populated
    after `enrich_and_clean.py --execute` runs (syncs from
    `memory_kernels`, derives from existing metadata, and runs
    deterministic affect detection).

**Migration from 3.2.x → 3.3.0+:**

```bash
# 1. Back up first (read-only on the source, fsync + sha256 verify)
python3 scripts/ops/backup_nima_db.py

# 2. Stop the API (SIGTERM, NOT kill -9)
#    e.g.  launchctl stop nima-api   or   pkill -TERM -f nima_core.api.server

# 3. Integrity check
sqlite3 ~/.nima/memory/nima.db "PRAGMA integrity_check" | head -5

# 4a. If integrity is ok, just enrich + clean:
python3 scripts/ops/enrich_and_clean.py --dry-run   # preview
python3 scripts/ops/enrich_and_clean.py --execute

# 4b. If integrity is NOT ok, repair first:
python3 scripts/ops/repair_nima_db.py --dry-run
python3 scripts/ops/repair_nima_db.py --execute
#  If the above fails with 'database disk image is malformed',
#  fall back to the row-level disaster recovery:
python3 scripts/ops/_repair_row_copy.py
#  Then swap atomically:
STAMP=$(date +%Y%m%d%H%M%S)
mv ~/.nima/memory/nima.db ~/.nima/memory/nima.db.bad.$STAMP
mv ~/.nima/memory/nima.db.repaired ~/.nima/memory/nima.db
#  Finally run the enrichment step:
python3 scripts/ops/enrich_and_clean.py --execute

# 5. Verify
bash scripts/doctor.sh                # "Database Health" section
python3 scripts/ops/bench_retrieve.py  # expect p50 ~2-10 ms

# 6. Restart the API
```

**Expected end state:**
- `bash scripts/doctor.sh` shows `integrity: ok`, WAL mode, no orphan
  edges, and 99%+ coverage on `core_fact` / `entities` /
  `memory_type` / `cortex` / `affect_signal`.
- `bench_retrieve.py` shows p50 under 10 ms on a 30 k-row DB.
- `/federation/metrics` → `nima_db_integrity_status = 1`.

**Operations runbook:** [`operations/db-health-runbook.md`](operations/db-health-runbook.md)

**Writers audit:** [`operations/db-writers-audit.md`](operations/db-writers-audit.md)

---

## Code Status

### Legacy Migration System

**Location:** `nima_core/storage/migrations/`

**Status:** DEPRECATED but maintained for backwards compatibility

**Purpose:** Manage existing `graph.sqlite` databases during transition

**When to use:**
- You have an old `graph.sqlite` that needs maintenance
- You're running migration scripts to move to unified_db

**When NOT to use:**
- New installations (use unified_db directly)
- New features (use unified_db schema)

### Canonical Unified DB

**Location:** `nima_core/storage/unified_db.py`

**Status:** ACTIVE and recommended

**Purpose:** Single source of truth for NIMA 3.2.0+ database schema

**When to use:**
- New installations
- New features
- All current development

---

## Migration Path

### For Users (3.1.x → 3.2.0)

```bash
# Run the migration script
python3 scripts/migrate_to_unified_db.py

# Verify
ls -lh ~/.nima/memory/nima.db
```

See [INSTALL.md](../INSTALL.md) for detailed instructions.

### For Developers

#### Importing Schema Functions

**Legacy (deprecated):**
```python
from nima_core.storage.migration_manager import MigrationManager
# Creates graph.sqlite schema (entities, edges)
```

**Canonical (recommended):**
```python
from nima_core.storage.unified_db import get_unified_conn
# Creates nima.db schema (memory_nodes, memory_edges, etc.)
```

#### Table References

**Legacy tables:**
```python
# Old way - graph.sqlite
tables = ["entities", "edges", "relationships", "memory_entities"]
```

**Canonical tables:**
```python
# New way - nima.db
tables = [
    "memory_nodes",      # Primary memory storage
    "memory_edges",      # Memory relationships
    "entities",          # Knowledge graph entities
    "knowledge_relations", # Entity relationships
    "memory_kernels",    # Structured metadata
    # ...see unified_db.py for full list
]
```

---

## Key Differences

| Aspect | Legacy (graph.sqlite) | Canonical (nima.db) |
|--------|---------------------|---------------------|
| **Primary storage** | `entities` table | `memory_nodes` table |
| **Relationships** | `edges` table | `memory_edges` + `knowledge_relations` |
| **Vector search** | External (Kùzu) | Native (sqlite-vec) |
| **Full-text search** | Separate DB | Native (FTS5) |
| **Graph queries** | External (Kùzu) | Native (GraphQLite) |
| **Migration** | migration_manager | unified_db (auto) |

---

## Testing

### Legacy Migration Tests

**File:** `tests/test_migration_manager.py`

Tests the old graph.sqlite migration system for backwards compatibility.

### Canonical Schema Tests

**File:** `tests/test_unified_db.py`

Tests the current unified_db schema (memory_nodes, memory_edges, etc.).

**When adding new features:**
- Use unified_db.py for schema
- Add tests to test_unified_db.py
- Do NOT add to test_migration_manager.py (legacy only)

---

## FAQ

### Q: Why keep the legacy migration system?

A: For backwards compatibility. Users with existing graph.sqlite databases need time to migrate. The migration scripts depend on these modules.

### Q: Can I delete the migrations folder?

A: No, not yet. The migration scripts in `scripts/migrate_to_unified_db.py` still depend on them. Once all users have migrated, it may be deprecated further.

### Q: Which schema is created on fresh install?

A: unified_db.py creates the canonical schema automatically. No migration needed.

### Q: What if I see 'entities' table in both?

A: The `entities` table exists in both schemas but with different purposes:
- **Legacy:** Primary entity storage from NER
- **Canonical:** Knowledge Graph entity extraction linked to memory_nodes

Both can coexist during transition, but new code should use canonical tables.

---

## Timeline

- **Pre-3.2.0:** Split storage (graph.sqlite + LadybugDB legacy runtime)
- **3.2.0:** Unified database (nima.db) becomes canonical
- **Future:** Legacy migration system may be removed once all users migrated

---

## See Also

- [INSTALL.md](../INSTALL.md) — Installation and migration instructions
- [CHANGELOG.md](../CHANGELOG.md) — Version history
- `nima_core/storage/unified_db.py` — Canonical schema implementation
- `nima_core/storage/migrations/` — Legacy migration system
