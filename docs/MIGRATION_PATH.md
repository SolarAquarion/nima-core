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
