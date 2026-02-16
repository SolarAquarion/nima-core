# NIMA Core Memory Database - Data Engineering Review
**Date:** 2026-02-15  
**Reviewer:** Lilu (Data Pipeline Overlord Mode - ULTRATHINK)  
**Database:** `/Users/lilu/.nima/memory/graph.sqlite` (91 MB)  
**Protocol:** Data Pipeline Overlord - ULTRATHINK Deep Analysis

---

## Executive Summary

**SEVERITY: CRITICAL** 🔴

The NIMA Core memory database contains **catastrophic data integrity violations** that fundamentally undermine its reliability as a knowledge substrate. Foreign key constraints are **defined but not enforced**, resulting in thousands of orphaned relationships. Timestamp formats are inconsistent. The forgetting engine (FE scores) is largely inactive. This is not a production-ready data system—this is a prototype that grew into production without proper data governance.

**Key Findings:**
- ❌ **Foreign keys disabled** - Zero referential integrity enforcement
- ❌ **4,900+ orphaned relationships** - Edges and turns pointing to deleted/non-existent nodes
- ❌ **41% missing conversation context** - 4,134 nodes lack conversation_id
- ❌ **Timestamp chaos** - Mixed seconds/milliseconds formats (4,134 records)
- ❌ **1,102 nodes missing embeddings** - 11% of data unsearchable
- ❌ **114 empty text/summary fields** - Ghost nodes with no content
- ⚠️ **Forgetting engine dormant** - 93% of nodes stuck at default FE score (0.5)

**Bottom Line:** This database will fail at scale. Fix referential integrity NOW or face cascading data corruption.

---

## 1. DATA QUALITY ASSESSMENT

### 1.1 Record Counts & Distribution

| Table | Row Count | Status |
|-------|-----------|--------|
| **memory_nodes** | 9,995 | ✅ Healthy growth |
| **memory_edges** | 8,298 | ⚠️ Orphaned edges detected |
| **memory_turns** | 5,877 | ⚠️ FK violations |
| **memory_fts** | 9,995 | ✅ FTS index in sync |

**Growth Pattern:**
- 5,859 nodes created in Feb 2026
- Only 2 nodes in Jan 2026
- System appears newly active/migrated

### 1.2 Missing & Null Values

| Field | Missing Count | % of Total | Severity |
|-------|---------------|------------|----------|
| `embedding` | 1,102 | 11.0% | 🔴 CRITICAL |
| `text` (empty) | 114 | 1.1% | 🔴 CRITICAL |
| `summary` (empty) | 114 | 1.1% | 🔴 CRITICAL |
| `conversation_id` | 4,134 | 41.4% | 🔴 CRITICAL |
| `session_key` | 2,952 | 29.5% | 🟡 MODERATE |
| `affect_json` (default) | 8,828 | 88.3% | 🟢 EXPECTED |

**Issue: Empty Text/Summary Nodes**
```sql
-- 114 nodes exist with no content
SELECT COUNT(*) FROM memory_nodes WHERE text = '' OR summary = '';
-- Result: 114
```

**These are ghost nodes.** They consume storage, break semantic search, and pollute the graph. They should either be:
1. **Deleted** if they're artifacts
2. **Back-populated** if data was lost
3. **Flagged** with a validation constraint to prevent future occurrences

**Issue: Missing Embeddings**
11% of nodes cannot be semantically searched. This breaks the core value proposition of VSA memory.

**Root Cause Hypothesis:**
- Embedding generation failures not logged
- Background embedding jobs skipped some nodes
- Data imported without embeddings

**Fix:** Run backfill job to generate missing embeddings.

### 1.3 Timestamp Format Inconsistency

**CRITICAL FINDING:** Two timestamp formats coexist in the same column:

| Format | Count | Date Range |
|--------|-------|------------|
| **Seconds (UNIX epoch)** | 5,861 | Feb 2026 |
| **Milliseconds** | 4,134 | Invalid future dates |

```sql
-- Millisecond timestamps produce garbage dates
SELECT MAX(timestamp) FROM memory_nodes; 
-- Result: 1771212469693 → Year 58091 AD (!)
```

**Impact:**
- Date-based queries return incorrect results
- Sorting by timestamp is broken
- Growth analysis is unreliable

**Root Cause:**
Different client/capture systems using different timestamp conventions. The 4,134 millisecond timestamps correlate **exactly** with the 4,134 nodes missing `conversation_id`—suggesting a specific data source or migration.

**Fix Required:**
```sql
-- Normalize to seconds
UPDATE memory_nodes 
SET timestamp = timestamp / 1000 
WHERE timestamp > 2000000000;
```

### 1.4 Duplicate Detection

| Check | Count | Status |
|-------|-------|--------|
| Duplicate edges | 0 | ✅ Clean |
| Turn IDs used by multiple nodes | 0 | ✅ Clean |

**Good news:** No duplicate edges or turn ID collisions detected.

---

## 2. REFERENTIAL INTEGRITY VIOLATIONS (CRITICAL)

### 2.1 Foreign Key Enforcement: DISABLED

```sql
PRAGMA foreign_keys;
-- Result: 0
```

**This is a DATA CATASTROPHE.** SQLite foreign key constraints are defined in the schema but **NOT ENFORCED** because `PRAGMA foreign_keys` was never enabled. This means:

- Deletions cascade nowhere
- Orphaned references accumulate silently
- Data corruption grows with every delete operation
- Graph traversal returns broken edges

**The Schema Promised Safety:**
```sql
FOREIGN KEY (source_id) REFERENCES memory_nodes(id)
FOREIGN KEY (target_id) REFERENCES memory_nodes(id)
```

**The Runtime Delivered Chaos:** No enforcement.

### 2.2 Orphaned Edges

| Issue | Count | % of Edges |
|-------|-------|------------|
| **Edges with missing source node** | 2,866 | 34.5% |
| **Edges with missing target node** | 2,214 | 26.7% |
| **Total orphaned edges** | ~5,080 | **61.2%** |

**61% of edges point to nodes that don't exist.** This is not a database—this is a haunted house.

**Sample Orphaned Edges:**
```
edge_id: 40  | source: MISSING | target: 41      | relation: triggered
edge_id: 42  | source: 42      | target: MISSING | relation: responded_to
edge_id: 59  | source: MISSING | target: MISSING | relation: triggered
```

**Impact:**
- Graph traversal hits dead ends
- Semantic relationship queries return garbage
- VSA resonance calculations corrupted
- Impossible to trust any "related memories" feature

### 2.3 Turn Foreign Key Violations

| Issue | Count | % of Turns |
|-------|-------|------------|
| Turns with missing **input_node_id** | 1,776 | 30.2% |
| Turns with missing **contemplation_node_id** | 771 | 13.1% |
| Turns with missing **output_node_id** | 796 | 13.5% |

**Nearly a third of conversation turns reference input nodes that no longer exist.** This breaks conversation replay, context reconstruction, and turn-based analysis.

**Worse:** 35 turns have **all three node references NULL**—they're completely disconnected from the memory graph.

### 2.4 Reverse Integrity: Nodes → Turns

**1,477 unique turn_ids** in `memory_nodes` don't have corresponding records in `memory_turns`.

This means:
- Nodes claim to be part of conversations that don't exist
- Turn-based grouping is unreliable
- Conversation lineage is broken

---

## 3. SCHEMA DESIGN ANALYSIS

### 3.1 Current Schema

**memory_nodes:**
```sql
CREATE TABLE memory_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER NOT NULL,           -- ❌ Mixed formats (seconds/milliseconds)
    layer TEXT NOT NULL,                  -- ✅ 4 distinct layers
    text TEXT NOT NULL,                   -- ❌ 114 empty despite NOT NULL
    summary TEXT NOT NULL,                -- ❌ 114 empty despite NOT NULL
    who TEXT DEFAULT '',                  -- ✅ Fully populated
    affect_json TEXT DEFAULT '{}',        -- ✅ JSON field (88% default)
    session_key TEXT DEFAULT '',          -- ⚠️ 30% missing
    conversation_id TEXT DEFAULT '',      -- ❌ 41% missing (critical)
    turn_id TEXT DEFAULT '',              -- ✅ Fully populated
    created_at TEXT DEFAULT (datetime('now')), -- ⚠️ Redundant with timestamp
    embedding BLOB DEFAULT NULL,          -- ❌ 11% missing
    fe_score REAL DEFAULT 0.5             -- ⚠️ 93% still at default
);
```

**memory_edges:**
```sql
CREATE TABLE memory_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,           -- ❌ FK not enforced
    target_id INTEGER NOT NULL,           -- ❌ FK not enforced
    relation TEXT NOT NULL,               -- ✅ 3 distinct relations
    weight REAL DEFAULT 1.0,              -- ❌ NEVER used (all 1.0)
    FOREIGN KEY (source_id) REFERENCES memory_nodes(id),
    FOREIGN KEY (target_id) REFERENCES memory_nodes(id)
);
```

**memory_turns:**
```sql
CREATE TABLE memory_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT UNIQUE NOT NULL,         -- ✅ Unique constraint working
    input_node_id INTEGER,                -- ❌ FK not enforced
    contemplation_node_id INTEGER,        -- ❌ FK not enforced
    output_node_id INTEGER,               -- ❌ FK not enforced
    timestamp INTEGER NOT NULL,           -- ❌ Same format issues
    affect_json TEXT DEFAULT '{}',
    FOREIGN KEY (input_node_id) REFERENCES memory_nodes(id),
    FOREIGN KEY (contemplation_node_id) REFERENCES memory_nodes(id),
    FOREIGN KEY (output_node_id) REFERENCES memory_nodes(id)
);
```

### 3.2 Schema Quality Issues

| Issue | Severity | Impact |
|-------|----------|--------|
| **NOT NULL constraints violated** | 🔴 CRITICAL | 114 empty text/summary fields |
| **Foreign keys disabled** | 🔴 CRITICAL | Zero referential integrity |
| **Redundant timestamp fields** | 🟡 MODERATE | `timestamp` vs `created_at` mismatch |
| **Unused columns** | 🟢 MINOR | `weight` always 1.0, `fe_score` mostly 0.5 |
| **Missing audit fields** | 🟡 MODERATE | No `updated_at`, `deleted_at` |

### 3.3 Normalization Assessment

**Current State:** 2NF (Second Normal Form)

**Issues:**
- `affect_json` stored as TEXT (should be normalized or validated)
- `layer`, `relation`, `who` are free-text (should be ENUM or FK to lookup tables)
- No version tracking for schema evolution

**Recommendation:** Stay at 2NF for performance, but add:
1. CHECK constraints on `layer` and `relation` (enforce allowed values)
2. JSON validation on `affect_json`
3. Schema version table for migrations

### 3.4 Index Analysis

**Existing Indexes:**
```sql
idx_nodes_timestamp ON memory_nodes(timestamp)  -- ✅ Used for recency queries
idx_nodes_layer ON memory_nodes(layer)          -- ✅ Used for layer filtering
idx_nodes_who ON memory_nodes(who)              -- ✅ Used for attribution
idx_nodes_turn ON memory_nodes(turn_id)         -- ✅ Used for turn grouping
idx_edges_source ON memory_edges(source_id)    -- ✅ Graph traversal
idx_edges_target ON memory_edges(target_id)    -- ✅ Reverse traversal
idx_turns_timestamp ON memory_turns(timestamp)  -- ✅ Turn ordering
```

**Missing Indexes (HIGH PRIORITY):**
```sql
-- Conversation-based queries (used frequently)
CREATE INDEX idx_nodes_conversation ON memory_nodes(conversation_id) 
WHERE conversation_id != '';

-- Session-based queries
CREATE INDEX idx_nodes_session ON memory_nodes(session_key) 
WHERE session_key != '';

-- Embedding search optimization
CREATE INDEX idx_nodes_has_embedding ON memory_nodes(id) 
WHERE embedding IS NOT NULL;

-- FTS optimization (already exists via triggers ✅)

-- Composite index for common query patterns
CREATE INDEX idx_nodes_layer_timestamp ON memory_nodes(layer, timestamp DESC);
```

**Index Effectiveness Check:**
```sql
-- Query plan analysis needed for:
-- 1. Recall queries (embedding search + metadata filter)
-- 2. Conversation reconstruction (conversation_id + timestamp)
-- 3. Graph traversal (source → target → relation)
```

---

## 4. QUERY PATTERNS & PERFORMANCE

### 4.1 Common Query Patterns (Inferred)

Based on the schema and indexes, likely queries:

**Pattern 1: Semantic Search**
```sql
-- Embedding similarity + metadata filter
SELECT * FROM memory_nodes 
WHERE embedding IS NOT NULL 
  AND layer = 'episodic'
  AND timestamp > ?
ORDER BY <vector_distance> LIMIT 10;
```

**Issue:** No index on `(layer, timestamp, embedding IS NOT NULL)` composite.

**Pattern 2: Conversation Reconstruction**
```sql
SELECT * FROM memory_nodes
WHERE conversation_id = ?
ORDER BY timestamp ASC;
```

**Issue:** Missing index on `conversation_id`.

**Pattern 3: Graph Traversal**
```sql
-- Find related memories
SELECT n2.* FROM memory_edges e
JOIN memory_nodes n2 ON e.target_id = n2.id
WHERE e.source_id = ? 
  AND e.relation = 'triggered';
```

**Issue:** 61% of edges are orphaned—this returns corrupted results.

### 4.2 N+1 Query Risks

**Scenario:** Loading a conversation with turns

```python
# BAD: N+1 queries
for turn in get_turns(conversation_id):
    input_node = get_node(turn.input_node_id)      # Query 1
    contemplation = get_node(turn.contemplation_node_id)  # Query 2
    output_node = get_node(turn.output_node_id)    # Query 3
```

**Fix:** Use JOINs or batching:
```sql
SELECT 
  t.*,
  n1.text as input_text,
  n2.text as contemplation_text,
  n3.text as output_text
FROM memory_turns t
LEFT JOIN memory_nodes n1 ON t.input_node_id = n1.id
LEFT JOIN memory_nodes n2 ON t.contemplation_node_id = n2.id
LEFT JOIN memory_nodes n3 ON t.output_node_id = n3.id
WHERE t.conversation_id = ?;
```

**Note:** LEFT JOIN required because 30% of FKs are broken.

### 4.3 FTS Performance

**Full-Text Search Table:**
```sql
CREATE VIRTUAL TABLE memory_fts USING fts5(
  text, summary, who, layer,
  content='memory_nodes',
  content_rowid='id'
);
```

**Status:** ✅ Triggers maintain sync (9,995 nodes = 9,995 FTS entries)

**Issue:** FTS includes 114 empty text/summary records—pollutes search results.

---

## 5. DATA LINEAGE & AUDITABILITY

### 5.1 Timestamp Auditability

**Fields:**
- `timestamp` (INTEGER) - Event time (but format is inconsistent)
- `created_at` (TEXT) - Row insertion time (ISO 8601)

**Audit Check:**
Only **1,167 out of 9,995 nodes** (11.7%) have `created_at` matching `timestamp` within 60 seconds.

**This means:**
- `timestamp` and `created_at` track different things (good!)
- But 88% have time drift suggesting batch imports or delayed processing
- No `updated_at` field—can't track modifications

### 5.2 Versioning & Change Tracking

**Missing:**
- ❌ No schema version table
- ❌ No row-level versioning
- ❌ No soft deletes (`deleted_at`)
- ❌ No change log table

**Impact:**
- Can't track when nodes are edited vs created
- Can't undo deletions
- Can't audit data mutations
- Schema migrations are blind (no version tracking)

### 5.3 Data Provenance

**Who Created This Node?**
- ✅ `who` field populated (100% coverage)
- ✅ `session_key` partially populated (70% coverage)
- ✅ `conversation_id` partially populated (59% coverage)

**Can We Trace Back to Source?**
- ❌ No source_system identifier
- ❌ No import_batch_id for bulk loads
- ❌ No external_id for cross-system tracking

**Recommendation:**
Add metadata columns:
```sql
ALTER TABLE memory_nodes ADD COLUMN source_system TEXT DEFAULT 'nima-core';
ALTER TABLE memory_nodes ADD COLUMN import_batch_id TEXT DEFAULT NULL;
ALTER TABLE memory_nodes ADD COLUMN external_id TEXT DEFAULT NULL;
```

---

## 6. RETENTION POLICY & GROWTH TRAJECTORY

### 6.1 Current Growth Rate

**Database Size:** 91 MB  
**Row Count:** 9,995 nodes  
**Average Node Size:** ~9.1 KB per node

**Feb 2026 Growth:** 5,859 nodes in ~15 days = **~390 nodes/day**

**12-Month Projection:**
- Nodes: 9,995 + (390 × 365) = **~152,000 nodes**
- Size: 91 MB × (152,000 / 9,995) = **~1.38 GB**

**5-Year Projection:**
- Nodes: **~712,000**
- Size: **~6.5 GB**

### 6.2 Retention Policy

**Current State:** ❌ **NO RETENTION POLICY**

**Issues:**
- No archival strategy
- No pruning mechanism
- `fe_score` (forgetting engine) exists but is **93% dormant** (stuck at 0.5)

**FE Score Distribution:**
| Range | Count | % |
|-------|-------|---|
| 0.5 (default) | 9,283 | 93.0% |
| > 0.5 (reinforced) | 712 | 7.0% |
| < 0.5 (decaying) | **0** | **0.0%** |

**The forgetting engine isn't running.** Nodes should decay over time, but **zero nodes have decayed below 0.5**.

### 6.3 Archival Strategy (Recommended)

**Hot Storage:** Nodes accessed in last 90 days  
**Warm Storage:** Nodes 90-365 days old (`fe_score > 0.3`)  
**Cold Storage:** Nodes >1 year old (`fe_score < 0.3`)  
**Deletion:** Legacy nodes with `fe_score < 0.1` after 2 years

**Pruning Query:**
```sql
-- Archive candidates (90+ days old, low engagement)
SELECT id, text, fe_score, timestamp 
FROM memory_nodes
WHERE timestamp < (strftime('%s', 'now') - 7776000)  -- 90 days
  AND fe_score < 0.3
ORDER BY fe_score ASC, timestamp ASC
LIMIT 1000;
```

---

## 7. ETL PATTERNS & DATA INTEGRITY

### 7.1 Idempotency Analysis

**Node Insertion:**
- ❌ No unique constraint on `(who, text, timestamp)` → allows duplicates
- ❌ No deduplication logic visible

**Turn Insertion:**
- ✅ `UNIQUE(turn_id)` constraint prevents duplicate turns

**Edge Insertion:**
- ❌ No unique constraint on `(source_id, target_id, relation)` → allows duplicate edges
- **Current Reality:** Zero duplicate edges detected (good operational practice!)

**Recommendation:**
Add deduplication constraints:
```sql
CREATE UNIQUE INDEX idx_edges_unique 
ON memory_edges(source_id, target_id, relation);

-- For nodes, use hash-based deduplication:
ALTER TABLE memory_nodes ADD COLUMN content_hash TEXT;
CREATE INDEX idx_nodes_content_hash ON memory_nodes(content_hash);
```

### 7.2 Error Handling & Data Quality Gates

**Current State:**
- ❌ Empty text/summary fields passed NOT NULL constraints (how?)
- ❌ Missing embeddings accepted silently
- ❌ Timestamp format chaos (seconds vs milliseconds)

**Root Cause:** Constraints defined but not enforced:
```sql
PRAGMA foreign_keys;  -- Returns: 0 (DISABLED!)
```

**This is a SYSTEMIC FAILURE.** SQLite constraints must be **explicitly enabled** per connection:

```python
# REQUIRED in every database connection:
conn = sqlite3.connect('graph.sqlite')
conn.execute('PRAGMA foreign_keys = ON')  # ← MISSING!
```

### 7.3 Batch Processing Issues

**Evidence of Batch Imports:**
- 4,134 nodes with millisecond timestamps (different source system)
- 1,167 nodes with matching `timestamp`/`created_at` (real-time)
- 8,828 nodes with mismatched times (batch imported)

**Batch Import Checklist (NOT FOLLOWED):**
- ❌ Timestamp normalization
- ❌ Embedding backfill verification
- ❌ Foreign key validation before import
- ❌ Deduplication check
- ❌ Post-import integrity verification

---

## 8. CRITICAL FIXES REQUIRED (PRIORITY ORDER)

### 8.1 IMMEDIATE (DO TODAY) 🔴

**1. Enable Foreign Key Enforcement**
```sql
-- In application code (Python):
conn = sqlite3.connect('graph.sqlite')
conn.execute('PRAGMA foreign_keys = ON')
conn.execute('PRAGMA foreign_keys')  # Verify = 1
```

**Impact:** Prevents future orphaned edges. Does NOT fix existing orphans.

**2. Clean Orphaned Edges**
```sql
-- Delete edges pointing to non-existent nodes
DELETE FROM memory_edges
WHERE source_id NOT IN (SELECT id FROM memory_nodes)
   OR target_id NOT IN (SELECT id FROM memory_nodes);

-- Expected deletions: ~5,080 rows
```

**3. Clean Orphaned Turn References**
```sql
-- NULL out FK references to deleted nodes
UPDATE memory_turns SET input_node_id = NULL
WHERE input_node_id NOT IN (SELECT id FROM memory_nodes);

UPDATE memory_turns SET contemplation_node_id = NULL
WHERE contemplation_node_id NOT IN (SELECT id FROM memory_nodes);

UPDATE memory_turns SET output_node_id = NULL
WHERE output_node_id NOT IN (SELECT id FROM memory_nodes);

-- Expected updates: ~3,343 rows
```

**4. Normalize Timestamps**
```sql
-- Convert milliseconds to seconds
UPDATE memory_nodes 
SET timestamp = timestamp / 1000 
WHERE timestamp > 2000000000;

-- Verify:
SELECT MIN(timestamp), MAX(timestamp) FROM memory_nodes;
-- Should show reasonable Unix epoch range (2026)
```

### 8.2 HIGH PRIORITY (THIS WEEK) 🟡

**5. Delete Ghost Nodes**
```sql
-- Remove nodes with no content
DELETE FROM memory_nodes 
WHERE (text = '' OR text IS NULL)
  AND (summary = '' OR summary IS NULL);

-- Expected deletions: 114 rows
```

**6. Backfill Missing Embeddings**
```python
# Pseudocode:
nodes_without_embeddings = db.query("""
    SELECT id, text FROM memory_nodes 
    WHERE embedding IS NULL
""")

for node in nodes_without_embeddings:
    embedding = generate_embedding(node.text)
    db.execute("""
        UPDATE memory_nodes 
        SET embedding = ? 
        WHERE id = ?
    """, (embedding, node.id))

# Expected updates: 1,102 rows
```

**7. Add Missing Indexes**
```sql
CREATE INDEX idx_nodes_conversation 
ON memory_nodes(conversation_id) 
WHERE conversation_id != '';

CREATE INDEX idx_nodes_session 
ON memory_nodes(session_key) 
WHERE session_key != '';

CREATE INDEX idx_nodes_layer_timestamp 
ON memory_nodes(layer, timestamp DESC);
```

**8. Add Data Validation Constraints**
```sql
-- Prevent empty content (should've been enforced!)
-- SQLite can't add CHECK to existing tables, so create new table:

CREATE TABLE memory_nodes_new (
    -- (copy schema from memory_nodes)
    -- ADD:
    CHECK (length(text) > 0),
    CHECK (length(summary) > 0),
    CHECK (timestamp > 1600000000),  -- After 2020
    CHECK (fe_score >= 0.0 AND fe_score <= 1.0)
);

-- Migrate data + swap tables (complex migration)
```

### 8.3 MEDIUM PRIORITY (THIS MONTH) 🟢

**9. Activate Forgetting Engine**

The FE score is stuck at 0.5 for 93% of nodes. Implement decay logic:

```python
# Decay algorithm (pseudocode):
import time

current_time = time.time()
decay_rate = 0.1  # Adjust based on retention policy

nodes = db.query("SELECT id, timestamp, fe_score FROM memory_nodes")
for node in nodes:
    age_days = (current_time - node.timestamp) / 86400
    new_score = node.fe_score * (1 - decay_rate * (age_days / 365))
    new_score = max(0.0, new_score)  # Floor at 0.0
    
    db.execute("UPDATE memory_nodes SET fe_score = ? WHERE id = ?", 
               (new_score, node.id))
```

**10. Implement Retention Policy**

```sql
-- Soft delete (add column first):
ALTER TABLE memory_nodes ADD COLUMN archived_at TEXT DEFAULT NULL;

-- Archive low-value old memories:
UPDATE memory_nodes 
SET archived_at = datetime('now')
WHERE fe_score < 0.2 
  AND timestamp < (strftime('%s', 'now') - 31536000);  -- 1 year

-- Hard delete after 2 years archived:
DELETE FROM memory_nodes 
WHERE archived_at IS NOT NULL 
  AND archived_at < datetime('now', '-2 years');
```

**11. Add Audit/Change Tracking**

```sql
ALTER TABLE memory_nodes ADD COLUMN updated_at TEXT DEFAULT NULL;
ALTER TABLE memory_nodes ADD COLUMN deleted_at TEXT DEFAULT NULL;

CREATE TABLE change_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name TEXT NOT NULL,
    row_id INTEGER NOT NULL,
    action TEXT NOT NULL,  -- INSERT, UPDATE, DELETE
    changed_fields TEXT,   -- JSON of field changes
    changed_by TEXT,
    changed_at TEXT DEFAULT (datetime('now'))
);

-- Trigger to track updates:
CREATE TRIGGER memory_nodes_track_updates
AFTER UPDATE ON memory_nodes
BEGIN
    UPDATE memory_nodes SET updated_at = datetime('now') WHERE id = NEW.id;
    INSERT INTO change_log (table_name, row_id, action, changed_by)
    VALUES ('memory_nodes', NEW.id, 'UPDATE', 'system');
END;
```

---

## 9. LONG-TERM RECOMMENDATIONS

### 9.1 Schema Versioning

```sql
CREATE TABLE schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT DEFAULT (datetime('now')),
    description TEXT
);

INSERT INTO schema_version (version, description) 
VALUES (1, 'Initial schema with FK enforcement fix');
```

### 9.2 Data Quality Monitoring

**Automated Checks (Daily Cron):**
```python
# data_quality_checks.py

checks = {
    "orphaned_edges": "SELECT COUNT(*) FROM memory_edges e LEFT JOIN memory_nodes n ON e.source_id = n.id WHERE n.id IS NULL",
    "missing_embeddings": "SELECT COUNT(*) FROM memory_nodes WHERE embedding IS NULL",
    "empty_content": "SELECT COUNT(*) FROM memory_nodes WHERE text = '' OR summary = ''",
    "future_timestamps": "SELECT COUNT(*) FROM memory_nodes WHERE timestamp > strftime('%s', 'now') + 86400",
    "fe_score_range": "SELECT COUNT(*) FROM memory_nodes WHERE fe_score < 0 OR fe_score > 1"
}

for check_name, query in checks.items():
    result = db.query(query)
    if result > 0:
        alert(f"Data quality issue: {check_name} = {result}")
```

### 9.3 Migration to Time-Series Database (Future)

**When to migrate:** Database exceeds 10 GB or query latency >500ms

**Candidates:**
- **TimescaleDB** (PostgreSQL extension) - Best for time-series + relational
- **InfluxDB** - Pure time-series, worse for graph
- **Neo4j** - Graph-native, better for relationship traversal

**Current SQLite is fine for:**
- <10M nodes
- Single-machine deployment
- Mostly read workloads

---

## 10. TESTING & VALIDATION

### 10.1 Integrity Test Suite

```sql
-- Test 1: Foreign key enforcement
PRAGMA foreign_keys;
-- Expected: 1

-- Test 2: No orphaned edges
SELECT COUNT(*) FROM memory_edges e
LEFT JOIN memory_nodes n1 ON e.source_id = n1.id
LEFT JOIN memory_nodes n2 ON e.target_id = n2.id
WHERE n1.id IS NULL OR n2.id IS NULL;
-- Expected: 0

-- Test 3: No empty content
SELECT COUNT(*) FROM memory_nodes 
WHERE text = '' OR summary = '';
-- Expected: 0

-- Test 4: All nodes have embeddings
SELECT COUNT(*) FROM memory_nodes 
WHERE embedding IS NULL;
-- Expected: 0

-- Test 5: Timestamps in valid range
SELECT COUNT(*) FROM memory_nodes 
WHERE timestamp < 1600000000 OR timestamp > strftime('%s', 'now') + 86400;
-- Expected: 0

-- Test 6: FE scores in valid range
SELECT COUNT(*) FROM memory_nodes 
WHERE fe_score < 0 OR fe_score > 1;
-- Expected: 0
```

### 10.2 Performance Benchmarks

```python
import time

# Benchmark 1: Node retrieval by ID
start = time.time()
db.query("SELECT * FROM memory_nodes WHERE id = ?", (5000,))
print(f"Single node retrieval: {time.time() - start:.4f}s")
# Target: <0.001s

# Benchmark 2: Conversation reconstruction
start = time.time()
db.query("""
    SELECT * FROM memory_nodes 
    WHERE conversation_id = ? 
    ORDER BY timestamp ASC
""", ("conv_123",))
print(f"Conversation query: {time.time() - start:.4f}s")
# Target: <0.01s

# Benchmark 3: Graph traversal
start = time.time()
db.query("""
    SELECT n2.* FROM memory_edges e
    JOIN memory_nodes n2 ON e.target_id = n2.id
    WHERE e.source_id = ?
""", (5000,))
print(f"Graph traversal: {time.time() - start:.4f}s")
# Target: <0.005s

# Benchmark 4: FTS search
start = time.time()
db.query("""
    SELECT * FROM memory_nodes 
    WHERE id IN (
        SELECT rowid FROM memory_fts WHERE text MATCH ?
    ) LIMIT 10
""", ("neural*",))
print(f"FTS search: {time.time() - start:.4f}s")
# Target: <0.05s
```

---

## 11. SUMMARY OF ACTION ITEMS

| Priority | Task | Effort | Impact | Owner |
|----------|------|--------|--------|-------|
| 🔴 P0 | Enable foreign key enforcement | 5 min | CRITICAL | DevOps |
| 🔴 P0 | Delete orphaned edges (5,080 rows) | 10 min | CRITICAL | DBA |
| 🔴 P0 | Clean orphaned turn FKs (3,343 rows) | 10 min | CRITICAL | DBA |
| 🔴 P0 | Normalize timestamps (4,134 rows) | 5 min | CRITICAL | DBA |
| 🟡 P1 | Delete ghost nodes (114 rows) | 5 min | HIGH | DBA |
| 🟡 P1 | Backfill embeddings (1,102 rows) | 2 hours | HIGH | ML Engineer |
| 🟡 P1 | Add missing indexes (3 indexes) | 10 min | HIGH | DBA |
| 🟡 P1 | Add CHECK constraints (migration) | 4 hours | HIGH | Backend Dev |
| 🟢 P2 | Activate forgetting engine | 8 hours | MEDIUM | ML Engineer |
| 🟢 P2 | Implement retention policy | 8 hours | MEDIUM | Backend Dev |
| 🟢 P2 | Add audit/change tracking | 8 hours | MEDIUM | Backend Dev |
| 🟢 P3 | Data quality monitoring | 16 hours | LOW | Data Engineer |
| 🟢 P3 | Schema versioning system | 8 hours | LOW | Backend Dev |

**Total Effort:** ~60 hours engineering work  
**Estimated Timeline:** 2 weeks to production-ready state

---

## 12. RISK ASSESSMENT

| Risk | Likelihood | Impact | Mitigation |
|------|------------|--------|------------|
| **Data loss during cleanup** | MEDIUM | CATASTROPHIC | Full backup before any DELETE operations |
| **Cascade deletes break application** | HIGH | SEVERE | Enable FK enforcement in test environment first |
| **Embedding backfill fails** | LOW | HIGH | Batch processing with error logging |
| **Performance degradation** | LOW | MEDIUM | Benchmark before/after index additions |
| **Schema migration downtime** | MEDIUM | LOW | Blue/green deployment with fallback |

---

## 13. CONCLUSION

The NIMA Core memory database is a **functional prototype that escaped into production**. It works—barely—but only because the data volume is still small (10K nodes). The foreign key catastrophe will become exponentially worse as the system scales.

**The Good:**
- ✅ Clean FTS integration
- ✅ No duplicate edges (operational discipline)
- ✅ Reasonable growth trajectory (~1.4 GB/year)
- ✅ Working indexes for common queries

**The Bad:**
- ❌ 61% of edges are orphaned
- ❌ 30% of turns reference deleted nodes
- ❌ 41% of nodes lack conversation context
- ❌ 11% of nodes unsearchable (missing embeddings)

**The Ugly:**
- ❌ **FOREIGN KEYS DISABLED** - Schema promises safety, runtime delivers chaos
- ❌ **NOT NULL constraints violated** - 114 empty content fields
- ❌ **Timestamp format chaos** - Seconds vs milliseconds
- ❌ **Forgetting engine dormant** - 93% of nodes stuck at default

**Recommendation:** STOP all feature development until P0 fixes are deployed. This database will corrupt itself further with every delete operation. The integrity violations are not a minor bug—they are a SYSTEMIC ARCHITECTURE FAILURE.

Fix foreign keys. Clean orphans. Normalize timestamps. Then resume feature work.

**Estimated Timeline to Production-Ready:**
- ✅ Day 1: Enable FK enforcement + clean orphans (P0 fixes)
- ✅ Week 1: Backfill embeddings, add indexes (P1 fixes)
- ✅ Week 2: Retention policy, audit logging (P2 fixes)
- ✅ Month 1: Monitoring, alerting, schema versioning (P3)

**This is fixable.** But it requires discipline, testing, and a commitment to data integrity over shipping features.

---

**END OF REPORT**

*Reviewed by: Lilu, Data Pipeline Overlord*  
*Protocol: ULTRATHINK Deep Analysis*  
*Status: CRITICAL - IMMEDIATE ACTION REQUIRED*
