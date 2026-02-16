# NIMA Core Production Readiness Plan
**Date:** 2026-02-15  
**Status:** In Progress  
**Priority:** URGENT - Data Loss & Memory Explosion Fixes

## Critical Issues from Audit

### 🔴 P0 - URGENT (Data Loss Risk)
1. **No SQLite fallback in capture flow**
   - Impact: If LadybugDB fails, memories are lost permanently
   - File: `openclaw_hooks/nima-memory/index.js`
   - Fix: Implement graceful degradation to SQLite on LadybugDB failure

### 🔴 P1 - HIGH (System Crash Risk)
2. **Memory explosion in ladybug_recall.py**
   - Impact: Loading ALL nodes crashes on 10k+ memories
   - File: `openclaw_hooks/nima-recall-live/ladybug_recall.py`
   - Fix: Add pagination, limit query results

3. **No memory pruning**
   - Impact: Database grows forever, eventual disk exhaustion
   - Solution: Auto-delete low-FE memories after threshold

### 🟡 P2 - MEDIUM (Stability & Quality)
4. **4 versions of lazy_recall** - Delete legacy v1/v2, keep only v3
5. **Missing health check** - Port from Lilu Core
6. **No backup/restore** - Add CLI commands
7. **Config chaos** - Centralize to single source
8. **Dead code** - Remove `recall-hook.js` (never imported)

### 🟢 P3 - LOW (Code Quality)
9. **Nested ternaries** - Refactor for readability
10. **Regex sanitization** - Replace with whitelist/parameterized queries

---

## Phase 1: URGENT Data Loss Prevention (2-3 hours)

### 1.1 SQLite Fallback in Capture Flow

**File:** `openclaw_hooks/nima-memory/index.js`

**Current Risk:**
```javascript
// If LadybugDB write fails, memory is lost
await writeLadybugMemory(data);  // throws, no fallback
```

**Fix Strategy:**
```javascript
async function captureMemory(data) {
  try {
    // Try LadybugDB first
    await writeLadybugMemory(data);
    console.log('✓ Saved to LadybugDB');
  } catch (err) {
    console.warn('⚠️ LadybugDB failed, falling back to SQLite:', err.message);
    try {
      await writeSQLiteMemory(data);
      console.log('✓ Saved to SQLite (fallback)');
    } catch (sqliteErr) {
      console.error('❌ CRITICAL: Both backends failed!', sqliteErr);
      // Last resort: write to emergency log file
      await writeEmergencyBackup(data);
    }
  }
}
```

**Implementation Steps:**
1. Add `writeSQLiteMemory()` function in index.js
2. Wrap all `writeLadybugMemory()` calls in try/catch
3. Add emergency file backup as last resort
4. Add test cases for fallback scenarios

**Files to modify:**
- `openclaw_hooks/nima-memory/index.js` (main capture logic)
- Add `emergency_backups/` directory for last-resort saves
- Update tests to verify fallback behavior

---

## Phase 2: HIGH - Memory Explosion Fix (1-2 hours)

### 2.1 Paginate LadybugDB Queries

**File:** `openclaw_hooks/nima-recall-live/ladybug_recall.py`

**Current Risk:**
```python
# Loads ALL nodes into memory - instant crash at 10k+ memories
all_nodes = db.query("MATCH (n:Memory) RETURN n")
```

**Fix Strategy:**
```python
def get_memories_paginated(limit=100, offset=0):
    """Paginate queries to prevent memory explosion."""
    query = """
        MATCH (n:Memory)
        RETURN n
        ORDER BY n.timestamp DESC
        SKIP $offset
        LIMIT $limit
    """
    return db.query(query, {"offset": offset, "limit": limit})

def lazy_recall(query_text, top_k=10):
    """Return only top_k results, not all memories."""
    # Use LIMIT in Cypher query, not Python filtering
    results = db.query("""
        MATCH (n:Memory)
        WHERE n.text CONTAINS $query
        RETURN n
        ORDER BY n.fe_score DESC
        LIMIT $limit
    """, {"query": query_text, "limit": top_k})
    return results[:top_k]  # Extra safety
```

**Implementation Steps:**
1. Add pagination params to all query functions
2. Use Cypher `LIMIT` + `SKIP` instead of loading all
3. Set default `top_k=10` for recall queries
4. Add max memory size check before queries

**Files to modify:**
- `openclaw_hooks/nima-recall-live/ladybug_recall.py`
- Update all callers to use pagination

---

## Phase 3: HIGH - Memory Pruning (2-3 hours)

### 3.1 Auto-Delete Low-FE Memories

**Strategy:**
- Keep memories with FE score > 0.7 indefinitely
- Delete memories with FE < 0.3 after 30 days
- Keep at most 10,000 memories total (delete oldest low-FE first)

**New Script:** `scripts/prune_memories.py`

```python
import sqlite3
from datetime import datetime, timedelta

def prune_old_memories(db_path, max_memories=10000, fe_threshold=0.3, days_old=30):
    """Delete old low-FE memories to prevent unbounded growth."""
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    # Get current count
    cursor.execute("SELECT COUNT(*) FROM memory_nodes")
    total = cursor.fetchone()[0]
    
    if total <= max_memories:
        print(f"✓ Memory count ({total}) below threshold ({max_memories})")
        return
    
    # Delete oldest low-FE memories
    cutoff_date = (datetime.now() - timedelta(days=days_old)).timestamp()
    
    cursor.execute("""
        DELETE FROM memory_nodes
        WHERE fe_score < ? 
          AND timestamp < ?
          AND id NOT IN (
              SELECT id FROM memory_nodes
              ORDER BY fe_score DESC, timestamp DESC
              LIMIT ?
          )
    """, (fe_threshold, cutoff_date, max_memories))
    
    deleted = cursor.rowcount
    conn.commit()
    print(f"✓ Deleted {deleted} old low-FE memories")
    conn.close()
```

**Integration:**
- Add cron job to run daily at 3 AM
- Add `--prune` flag to `nima-query` CLI
- Log pruning stats to health metrics

---

## Phase 4: MEDIUM - Consolidation & Health (3-4 hours)

### 4.1 Delete Legacy Recall Scripts

**Files to DELETE:**
- `openclaw_hooks/nima-recall-live/lazy_recall_legacy_v1.py`
- `openclaw_hooks/nima-recall-live/lazy_recall_legacy_v2.py`
- `openclaw_hooks/nima-memory/recall-hook.js` (dead code, never imported)

**Keep ONLY:**
- `openclaw_hooks/nima-recall-live/lazy_recall.py` (v3 canonical)

### 4.2 Port Health Check from Lilu Core

**Copy from Lilu Core:**
- `lilu_core/services/health_monitor.py` → `scripts/health_check.py`
- Adapt for NIMA Core (check database, memory count, LadybugDB connection)

**Health Check Components:**
1. Database connectivity (SQLite + LadybugDB)
2. Memory count + size
3. Recent capture success rate
4. Disk space available
5. Configuration validity

**Output:**
```bash
$ python3 scripts/health_check.py
✅ Database: OK (10,523 memories, 2.3GB)
✅ LadybugDB: Connected
✅ Capture: 99.8% success (last 24h)
⚠️  Disk: 85% used (warning threshold)
✅ Config: Valid
```

### 4.3 Backup & Restore Commands

**New:** `scripts/backup.py`
```bash
nima-backup --output backup-2026-02-15.sql.gz
nima-restore --input backup-2026-02-15.sql.gz
```

---

## Phase 5: Version Bump to v3.0.0

**Reason:** Breaking changes (deleted old hooks, removed modules)

**Semver Rule:** Major version bump required when:
- Removing public API
- Breaking backward compatibility
- Deleting exported modules

**Changes for v3.0.0:**
- Update `nima_core/__init__.py` → `__version__ = "3.0.0"`
- Update `SKILL.md` → version: 3.0.0
- Update `setup.py` → version="3.0.0"
- Add `CHANGELOG.md` documenting breaking changes
- ClawHub publish with migration notes

---

## Testing Strategy

### Unit Tests (Add to `tests/`)
1. `test_fallback.py` - SQLite fallback scenarios
2. `test_pagination.py` - Query pagination edge cases
3. `test_pruning.py` - Memory pruning logic
4. `test_health_check.py` - Health monitor

### Integration Tests
1. Simulate LadybugDB failure during capture
2. Query with 100k+ memories (pagination stress test)
3. Prune memories and verify counts
4. Backup → restore → verify data integrity

---

## Rollout Plan

### Development (Local)
1. Implement P0 fixes → test locally
2. Implement P1 fixes → stress test with large dataset
3. Code review → merge to branch

### Staging
1. Deploy to test environment
2. Run migration on copy of production data
3. Load test with realistic traffic
4. Monitor for 48 hours

### Production
1. Announce breaking changes (v3.0.0)
2. Provide migration guide
3. Deploy with rollback plan
4. Monitor health metrics for 1 week

---

## Success Metrics

**P0 (Data Loss Prevention):**
- ✅ Zero memory loss even when LadybugDB fails
- ✅ Emergency backup logs created on total failure

**P1 (Stability):**
- ✅ No OOM crashes with 100k+ memories
- ✅ Query latency < 100ms at p95
- ✅ Disk growth rate < 1GB/month

**P2 (Quality):**
- ✅ Health check passes on all systems
- ✅ Backup/restore tested and verified
- ✅ Codebase reduced by 20% (dead code removed)

---

## Timeline

| Phase | Priority | Time | Status |
|-------|----------|------|--------|
| 1. SQLite Fallback | P0 | 2-3h | 🔄 Starting |
| 2. Pagination Fix | P1 | 1-2h | ⏳ Queued |
| 3. Memory Pruning | P1 | 2-3h | ⏳ Queued |
| 4. Consolidation | P2 | 3-4h | ⏳ Queued |
| 5. Version Bump | P3 | 1h | ⏳ Queued |

**Total:** 9-13 hours estimated

---

## Next Actions

1. **NOW:** Fix P0 SQLite fallback in nima-memory/index.js
2. **NEXT:** Fix P1 pagination in ladybug_recall.py
3. **THEN:** Implement memory pruning script
4. **FINALLY:** Health check + cleanup + v3.0.0 release

Let's make NIMA Core production-ready. 🔥
