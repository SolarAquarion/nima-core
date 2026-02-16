# NIMA Core Memory Storage: Data Engineering Review

**Review Date:** 2026-02-15  
**Reviewer:** Data Engineering Overlord Protocol  
**Database:** `~/.nima/memory/graph.sqlite` (91MB, SQLite WAL mode)  
**Stats:** 9,983 nodes, 8,286 edges, 5,873 turns, 89% embedding coverage

---

## Executive Summary

**Overall Grade: C+ (Functional but Fragile)**

The NIMA memory system captures conversational experiences but suffers from **critical data integrity issues**, **unbounded growth**, and **insufficient idempotency guarantees**. The data model is sound conceptually (Medallion-adjacent with Bronze storage), but lacks the guardrails expected of a production data pipeline.

| Category | Score | Critical Issues |
|----------|-------|-----------------|
| Data Quality | D+ | 58% epoch-zero timestamps, orphaned edges, missing FK enforcement |
| Schema Design | B- | Good FTS5, missing constraints, poor normalization |
| Idempotency | D | No upsert logic, duplicate risk on retry |
| Data Lineage | C- | 41% missing conversation_id, no source tracking |
| Retention & Growth | F | No lifecycle policy, unbounded growth |
| Query Patterns | B | Good indexes, vector search is O(n) brute force |

---

## 1. DATA QUALITY ANALYSIS

### 1.1 Timestamp Anomalies (CRITICAL)

```
Timestamp Distribution:
├── epoch_zero (1970-01-01):     5,861 records (58.7%) ← MIGRATION ARTIFACT
├── early_2025:                    92 records ( 0.9%)
└── late_2025_2026:              4,030 records (40.4%)
```

**Root Cause:** Legacy data migrated from VSA (Vector Semantic Analysis) system with Unix epoch seconds instead of milliseconds. The schema expects milliseconds (`timestamp INTEGER`), but legacy records have seconds.

**Impact:**
- All time-based queries for legacy data are broken
- FTS5 recency ranking is corrupted
- Retention policies would delete wrong records

**Fix Required:**
```sql
-- Detect and correct epoch-zero records
UPDATE memory_nodes 
SET timestamp = timestamp * 1000 
WHERE timestamp < 1000000000000;

UPDATE memory_turns
SET timestamp = timestamp * 1000
WHERE timestamp < 1000000000000;
```

### 1.2 Referential Integrity Violations (CRITICAL)

```
Orphaned Records:
├── Edge source_id orphans: 2,866 edges point to non-existent nodes
├── Edge target_id orphans: 2,214 edges point to non-existent nodes  
├── Node turn_id orphans:    1,479 nodes reference non-existent turns
└── Turn integrity breaks:
    ├── Missing input nodes:         1,776 turns
    ├── Missing contemplation nodes:   771 turns
    └── Missing output nodes:          796 turns
```

**Root Cause:** Foreign keys are defined in schema but `PRAGMA foreign_keys = OFF` by default in SQLite. No application-level enforcement.

**Impact:**
- Graph traversal queries return NULL results
- Recall system fails to find related memories
- Cascading deletion would silently corrupt data

**Evidence:**
```
sqlite> PRAGMA foreign_keys;
0  ← DISABLED

sqlite> SELECT COUNT(*) FROM memory_edges WHERE source_id NOT IN (SELECT id FROM memory_nodes);
2866
```

### 1.3 Field Completeness

```
NULL/Empty Field Analysis:
├── text:              114 empty (1.1%)
├── summary:           114 empty (1.1%)
├── who:                 0 empty (0.0%) ← DEFAULT '' in schema
├── turn_id:             0 empty (0.0%) ← DEFAULT ''
└── conversation_id: 4,122 empty (41.3%) ← POOR LINEAGE
```

### 1.4 Content Truncation (DATA LOSS)

```
truncation_warnings.json: 50+ records with truncated content
├── Original: 3000 chars → Stored: 2000 chars (33% loss)
├── Original: 2374 chars → Stored: 2000 chars
└── Pattern: Contemplation layer most affected
```

**The 3000-char limit in code vs 2000-char limit in migration script** caused silent data loss during LadybugDB migration.

---

## 2. SCHEMA DESIGN REVIEW

### 2.1 Current Schema

```sql
-- NODES TABLE
CREATE TABLE memory_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER NOT NULL,
    layer TEXT NOT NULL,                    -- Missing CHECK constraint
    text TEXT NOT NULL,                     -- Missing length validation
    summary TEXT NOT NULL,
    who TEXT DEFAULT '',
    affect_json TEXT DEFAULT '{}',          -- JSON column without validation
    session_key TEXT DEFAULT '',
    conversation_id TEXT DEFAULT '',
    turn_id TEXT DEFAULT '',                -- Missing NOT NULL
    created_at TEXT DEFAULT (datetime('now')),
    embedding BLOB DEFAULT NULL,            -- 512 floats = 2KB per record
    fe_score REAL DEFAULT 0.5               -- Added via ALTER TABLE (migration)
);

-- TURNS TABLE (denormalized for fast recall)
CREATE TABLE memory_turns (
    id INTEGER PRIMARY KEY,
    turn_id TEXT UNIQUE NOT NULL,
    input_node_id INTEGER,                  -- Nullable = optional relationship
    contemplation_node_id INTEGER,
    output_node_id INTEGER,
    timestamp INTEGER NOT NULL,
    affect_json TEXT DEFAULT '{}',
    FOREIGN KEY (input_node_id) REFERENCES memory_nodes(id)  -- NOT ENFORCED
);

-- EDGES TABLE
CREATE TABLE memory_edges (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    relation TEXT NOT NULL,                 -- No CHECK for valid relations
    weight REAL DEFAULT 1.0,
    FOREIGN KEY (source_id) REFERENCES memory_nodes(id),
    FOREIGN KEY (target_id) REFERENCES memory_nodes(id)
);
```

### 2.2 Schema Issues

| Issue | Severity | Description |
|-------|----------|-------------|
| Missing CHECK on `layer` | Medium | Allows invalid values; should be `CHECK(layer IN ('input', 'contemplation', 'output'))` |
| JSON without validation | Medium | `affect_json` accepts any string; should use `json_valid()` constraint |
| Nullable turn fields | High | Allows partial turns; violates 3-layer capture contract |
| No unique (turn_id, layer) | High | Same turn can have duplicate layer entries |
| Missing `source_message_id` | Medium | Cannot trace back to original conversation message |
| BLOB embedding without index | High | Vector search is O(n) full table scan |

### 2.3 Index Analysis

```
Existing Indexes:
├── idx_nodes_timestamp    ✅ Good for time-range queries
├── idx_nodes_layer        ✅ Good for layer filtering
├── idx_nodes_who          ✅ Good for sender queries
├── idx_nodes_turn         ✅ Good for turn joins
├── idx_edges_source       ✅ Good for graph traversal
├── idx_edges_target       ✅ Good for reverse traversal
├── idx_turns_timestamp    ✅ Good for time-range turns
└── memory_fts (FTS5)      ✅ Excellent for full-text search

Missing Indexes:
├── idx_nodes_conversation_id  ← Needed for conversation recall
├── idx_nodes_fe_score         ← Needed for novelty filtering
└── idx_nodes_composite        ← (conversation_id, timestamp) for chat history
```

### 2.4 Normalization Assessment

**Current: 2NF (Second Normal Form)**

The schema has intentional denormalization:
- `affect_json` stored in both nodes and turns ← Acceptable for read performance
- `timestamp` repeated across 3 nodes per turn ← Acceptable for partition independence
- `conversation_id` in nodes ← Correct, enables per-node filtering

**Violation:** `who` stored in nodes, but logically belongs to the turn (same sender for all layers). Currently allows inconsistent `who` values within a turn.

---

## 3. IDEMPOTENCY ANALYSIS

### 3.1 Current Insert Logic

```javascript
// From index.js storeMemory() - simplified
db.execute("BEGIN TRANSACTION");
db.execute("INSERT INTO memory_nodes ...", (timestamp, text, ...));
input_id = cur.lastrowid;
db.execute("INSERT INTO memory_nodes ...", ...);
contemp_id = cur.lastrowid;
db.execute("INSERT INTO memory_nodes ...", ...);
output_id = cur.lastrowid;
db.execute("INSERT INTO memory_edges ...", (input_id, contemp_id, ...));
db.execute("INSERT INTO memory_turns ...", (turn_id, input_id, ...));
db.execute("COMMIT");
```

### 3.2 Idempotency Failures

| Scenario | Current Behavior | Expected Behavior |
|----------|------------------|-------------------|
| Hook fires twice | Creates duplicate turn | Should use UPSERT on turn_id |
| Partial failure (edge insert fails) | Transaction rolls back, but... | ✅ Correct - atomic transaction |
| Network retry | Creates duplicate | Should detect by (timestamp, who_hash) |
| Crash after node insert | Orphaned nodes | Missing cleanup/reconciliation |

### 3.3 Duplicate Detection Evidence

```
Turns with wrong node count (expect 3):
├── turn_id ending :00385042 → 2 nodes (missing 1)
├── turn_id ending :0045b985 → 2 nodes (missing 1)
└── Pattern: ~500+ turns have 2 nodes instead of 3

Potential Duplicate Indicators:
├── Same timestamp with 138 nodes (batch insert?)
├── Same timestamp with 74 nodes (batch insert?)
└── Empty summary patterns: "---\nQueued #1" appears 164+ times
```

### 3.4 Recommended Fix

```sql
-- Add unique constraint (breaking change, requires migration)
CREATE UNIQUE INDEX IF NOT EXISTS idx_turn_layer_unique 
ON memory_nodes(turn_id, layer);

-- Use UPSERT pattern
INSERT INTO memory_nodes (timestamp, layer, text, summary, who, turn_id, ...)
VALUES (?, ?, ?, ?, ?, ?, ...)
ON CONFLICT(turn_id, layer) DO UPDATE SET
    text = excluded.text,
    summary = excluded.summary,
    timestamp = excluded.timestamp;
```

---

## 4. DATA LINEAGE ANALYSIS

### 4.1 Current Lineage Fields

| Field | Purpose | Coverage | Usability |
|-------|---------|----------|-----------|
| `turn_id` | Links 3 layers | 100% | ✅ Good |
| `conversation_id` | Links to session | 59% | ⚠️ 41% missing |
| `session_key` | Links to OpenClaw session | ~80% | ⚠️ Sparse |
| `timestamp` | Temporal ordering | 100% | ⚠️ 58% wrong format |
| `who` | Sender identification | 100% | ⚠️ Inconsistent format |

### 4.2 Missing Lineage

```
What's Missing:
├── source_message_id: Link to original LLM Message object
├── hook_invocation_id: Which hook call created this memory
├── agent_version: Which agent version generated this
├── model_used: Which LLM model generated the output
└── recall_source: Was this memory ever recalled? (feedback loop tracking)
```

### 4.3 `who` Field Inconsistency

```
Current Values:
├── "self":           4,571 records (45.8%)
├── "David Dorta":    2,464 records (24.7%)
├── "Lilu":             788 records ( 7.9%)
├── "unknown":          773 records ( 7.7%)
├── "Melissa Dorta":    701 records ( 7.0%)
├── "User":             345 records ( 3.5%)
├── "David":            102 records ( 1.0%)
├── "Melissa":           38 records ( 0.4%)
└── Full timestamp prefix: 3 records ← FORMAT DRIFT
```

**Issue:** Channel sender extraction is inconsistent. Some include full metadata, some truncate.

---

## 5. RETENTION & GROWTH ANALYSIS

### 5.1 Current Growth

```
Monthly Growth:
├── 2026-02: 4,090 nodes (1.36 MB text)
├── 2026-01:    32 nodes ( 11 KB text) ← Low activity
└── Legacy:   5,861 nodes (3.23 MB text) ← Epoch-zero records

Database Size: 91 MB
├── graph.sqlite:          91 MB (SQLite data)
├── graph.sqlite-wal:       0 MB (Write-ahead log)
├── embedding_index.npy:   60 MB (Embeddings numpy)
├── embedding_index_meta: 251 KB (Embedding metadata)
├── ladybug.lbug:          60 MB (Migration target)
└── backups/:            ~300 MB (5 backup files)

Total Memory Directory: 539 MB
```

### 5.2 Unbounded Growth Trajectory

```
Projected Growth (assuming active usage):
├── Per conversation turn: ~3 nodes × 2KB = 6KB
├── 100 turns/day:         600KB/day
├── 1 year active usage:   ~220 MB/year
├── 5 year projection:     ~1.1 GB

Current: 91 MB (unoptimized)
├── VACUUM would reclaim:  ~50 MB (55% of pages are free)
└── Post-VACUUM estimate:  ~45 MB
```

### 5.3 Missing Retention Policies

**CRITICAL: No data lifecycle management exists.**

```
Missing:
├── TTL policy for old memories
├── Archival strategy for cold data
├── Compaction/summarization for old turns
├── PII detection and expiration
└── Storage quotas
```

### 5.4 Recommended Retention Strategy

```sql
-- Tier 1: Hot memories (last 30 days) - Full storage
-- Tier 2: Warm memories (30-365 days) - Summary only
-- Tier 3: Cold memories (365+ days) - Archive to JSONL

-- Example archival query
DELETE FROM memory_nodes
WHERE timestamp < strftime('%s', 'now', '-365 days') * 1000
AND fe_score < 0.3  -- Low novelty memories
RETURNING *;  -- Export before delete
```

---

## 6. QUERY PATTERN ANALYSIS

### 6.1 Primary Query Paths (from recall-hook.js)

```sql
-- Query 1: FTS5 Search (Live Recall)
SELECT n.turn_id, n.layer, n.summary, n.who, n.timestamp, fts.rank
FROM memory_fts fts
JOIN memory_nodes n ON fts.rowid = n.id
WHERE memory_fts MATCH ?
ORDER BY fts.rank
LIMIT 15;

-- Query 2: Semantic Search (embeddings.py)
SELECT id, layer, text, summary, who, timestamp, turn_id, embedding
FROM memory_nodes
WHERE embedding IS NOT NULL;  -- Loads ALL embeddings into Python!

-- Query 3: Turn Reconstruction
SELECT * FROM memory_turns WHERE turn_id = ?;
SELECT * FROM memory_nodes WHERE turn_id = ?;
```

### 6.2 Performance Issues

| Query | Issue | Impact |
|-------|-------|--------|
| FTS5 Search | No recency boost | Old memories rank equally with recent |
| Semantic Search | O(n) brute force | 8893 embeddings × 512 dims = 18M float ops per query |
| Turn Reconstruction | Missing index on turn_id in nodes | Covered by idx_nodes_turn |
| Affect filtering | No index on affect_json | Full table scan for affect queries |

### 6.3 Vector Search Performance

```python
# Current implementation (embeddings.py)
def search(query, top_k=5):
    # 1. Embed query via Voyage API (~100ms network)
    query_vec = client.embed([query], model=MODEL).embeddings[0]
    
    # 2. Load ALL embeddings from SQLite BLOBs
    rows = db.execute("SELECT ... embedding FROM memory_nodes WHERE embedding IS NOT NULL")
    
    # 3. Compute cosine similarity for EVERY row
    for r in rows:
        vec = decode_vector(r["embedding"])  # Deserialize 2KB BLOB
        sim = cosine_similarity(query_vec, vec)  # 512 float muls
    
    # 4. Sort and return top_k
    scored.sort(key=lambda x: x[0], reverse=True)
```

**Bottleneck:** Loading 8893 × 2KB = 17.8 MB of embeddings per query.

**Recommended:**
- Use FAISS or Annoy for approximate nearest neighbor search
- Store pre-built index file (would be ~40 MB for 512-dim vectors)
- Query latency: 100ms → <5ms

---

## 7. ARCHITECTURAL ASSESSMENT

### 7.1 Current Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                      NIMA Memory Pipeline                        │
├─────────────────────────────────────────────────────────────────┤
│  agent_end hook                                                  │
│       │                                                          │
│       ▼                                                          │
│  ┌──────────────┐    ┌──────────────────┐    ┌──────────────┐   │
│  │ extractLayers│───▶│ calculateFEScore │───▶│storeMemory() │   │
│  └──────────────┘    └──────────────────┘    └──────────────┘   │
│                                │                      │          │
│                                ▼                      ▼          │
│                        Low FE → SKIP         ┌──────────────┐   │
│                                               │ graph.sqlite │   │
│                                               │ (Bronze)     │   │
│                                               └──────────────┘   │
│                                                      │          │
│       ┌──────────────────────────────────────────────┘          │
│       ▼                                                          │
│  ┌──────────────┐    ┌──────────────────┐                       │
│  │recall-hook.js│◀───│ embeddings.py    │ (batch backfill)      │
│  │ (FTS5 only)  │    │ (Voyage API)     │                       │
│  └──────────────┘    └──────────────────┘                       │
└─────────────────────────────────────────────────────────────────┘
```

### 7.2 Medallion Architecture Compliance

| Layer | Status | Notes |
|-------|--------|-------|
| **Bronze** | ✅ Exists | Raw capture in `memory_nodes` |
| **Silver** | ❌ Missing | No cleaned/deduplicated layer |
| **Gold** | ❌ Missing | No aggregated business entities |

**Recommendation:** Create Silver layer with:
- Deduplicated memories
- Canonicalized `who` field
- Validated timestamps
- Cleaned summaries

### 7.3 Data Flow Issues

```
Issue 1: No Silver Layer
├── Raw data directly used for recall
├── Epoch-zero timestamps corrupt time queries
└── Duplicate memories not filtered

Issue 2: Embedding Lag
├── Embeddings added via batch "backfill"
├── New memories not immediately searchable via vector
└── Race condition possible

Issue 3: Emergency Backup Has No Recovery
├── Failed stores saved to JSON files
├── No automated reconciliation
└── Data loss if not manually recovered
```

---

## 8. CRITICAL FIXES (Priority Order)

### P0: Data Integrity (Do First)

```sql
-- 1. Enable foreign key enforcement
PRAGMA foreign_keys = ON;

-- 2. Fix epoch-zero timestamps  
UPDATE memory_nodes SET timestamp = timestamp * 1000 
WHERE timestamp < 1000000000000;

UPDATE memory_turns SET timestamp = timestamp * 1000
WHERE timestamp < 1000000000000;

-- 3. Remove orphaned edges
DELETE FROM memory_edges 
WHERE source_id NOT IN (SELECT id FROM memory_nodes)
   OR target_id NOT IN (SELECT id FROM memory_nodes);

-- 4. Clean up orphaned turns
DELETE FROM memory_turns 
WHERE input_node_id NOT IN (SELECT id FROM memory_nodes)
   OR contemplation_node_id NOT IN (SELECT id FROM memory_nodes)
   OR output_node_id NOT IN (SELECT id FROM memory_nodes);

-- 5. Remove orphaned nodes
DELETE FROM memory_nodes 
WHERE turn_id IS NOT NULL 
  AND turn_id != '' 
  AND turn_id NOT IN (SELECT turn_id FROM memory_turns);
```

### P1: Schema Hardening

```sql
-- 1. Add CHECK constraints
ALTER TABLE memory_nodes ADD CONSTRAINT chk_layer 
CHECK(layer IN ('input', 'contemplation', 'output'));

-- 2. Add unique constraint on (turn_id, layer)
CREATE UNIQUE INDEX idx_turn_layer_unique ON memory_nodes(turn_id, layer);

-- 3. Add JSON validation (SQLite 3.38+)
ALTER TABLE memory_nodes ADD CONSTRAINT chk_affect_json 
CHECK(json_valid(affect_json));

-- 4. Add missing index for conversation queries
CREATE INDEX idx_nodes_conversation ON memory_nodes(conversation_id, timestamp);
```

### P2: Application Fixes

```javascript
// 1. Idempotent insert (index.js)
const upsertNode = db.prepare(`
  INSERT INTO memory_nodes (timestamp, layer, text, summary, who, turn_id, ...)
  VALUES (?, ?, ?, ?, ?, ?, ...)
  ON CONFLICT(turn_id, layer) DO UPDATE SET
    text = excluded.text,
    summary = excluded.summary,
    timestamp = excluded.timestamp
`);

// 2. Timestamp validation
function validateTimestamp(ts) {
  const now = Date.now();
  const minValid = new Date('2024-01-01').getTime();
  if (ts < minValid || ts > now + 60000) {
    console.warn(`[nima-memory] Invalid timestamp ${ts}, using now`);
    return now;
  }
  return ts;
}

// 3. Enable FK in connection
db.exec("PRAGMA foreign_keys = ON");
```

---

## 9. RECOMMENDED DATA PIPELINE ARCHITECTURE

```
┌─────────────────────────────────────────────────────────────────────────┐
│                   IMPROVED NIMA Memory Pipeline                          │
├─────────────────────────────────────────────────────────────────────────┤
│  ┌──────────────┐                                                        │
│  │ agent_end    │                                                        │
│  │ hook         │                                                        │
│  └──────┬───────┘                                                        │
│         │                                                                │
│         ▼                                                                │
│  ┌──────────────┐     ┌──────────────┐     ┌──────────────┐             │
│  │ BRONZE       │────▶│ SILVER       │────▶│ GOLD         │             │
│  │ Raw Capture  │     │ Clean + Dedup│     │ Aggregates   │             │
│  │              │     │              │     │              │             │
│  │ - Full text  │     │ - Validated  │     │ - Daily roll │             │
│  │ - All fields │     │ - Deduped    │     │ - User stats │             │
│  │ - Original ts│     │ - Correct ts │     │ - Trends     │             │
│  └──────────────┘     └──────────────┘     └──────────────┘             │
│         │                    │                    │                      │
│         │                    │                    │                      │
│         ▼                    ▼                    ▼                      │
│  ┌──────────────┐     ┌──────────────┐     ┌──────────────┐             │
│  │ graph.sqlite │     │ clean.sqlite │     │ analytics.db │             │
│  └──────────────┘     └──────────────┘     └──────────────┘             │
│         │                    │                                          │
│         │                    ▼                                          │
│         │             ┌──────────────┐                                  │
│         │             │ Embedding    │ (FAISS index)                    │
│         │             │ Index        │                                  │
│         │             └──────────────┘                                  │
│         │                    │                                          │
│         └────────────────────┼──────────────────────┐                   │
│                              ▼                      │                   │
│                       ┌──────────────┐              │                   │
│                       │ Recall API   │◀─────────────┘                   │
│                       │ (Silver+FTS5)│                                  │
│                       └──────────────┘                                  │
│                              │                                          │
│         ┌────────────────────┴────────────────────┐                     │
│         ▼                                         ▼                     │
│  ┌──────────────┐                        ┌──────────────┐               │
│  │ FTS5 Search  │                        │ Vector Search│               │
│  │ (Keywords)   │                        │ (Semantic)   │               │
│  └──────────────┘                        └──────────────┘               │
│                                                                              │
│  ┌──────────────────────────────────────────────────────────────────────┐ │
│  │ RETENTION POLICIES                                                   │ │
│  │  - 30 days: Full storage (Bronze)                                    │ │
│  │  - 30-365 days: Summary only (Silver)                                │ │
│  │  - 365+ days: Archive to JSONL, delete from SQLite                   │ │
│  │  - Low FE (<0.2): Delete after 90 days                               │ │
│  └──────────────────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 10. MONITORING & ALERTING RECOMMENDATIONS

```yaml
# Suggested monitoring metrics
metrics:
  - name: memory_node_count
    type: gauge
    alert: > 15000
    
  - name: memory_db_size_mb
    type: gauge
    alert: > 200
    
  - name: orphaned_edges_count
    type: gauge
    alert: > 0
    
  - name: epoch_zero_records
    type: gauge
    alert: > 0
    
  - name: empty_text_rate
    type: gauge
    alert: > 0.02
    
  - name: embedding_coverage_pct
    type: gauge
    alert: < 80
    
  - name: memory_capture_success_rate
    type: counter
    alert: < 0.95
    
  - name: recall_latency_ms
    type: histogram
    alert: p95 > 500
```

---

## 11. SUMMARY OF FINDINGS

### What's Working

1. **FTS5 Full-Text Search** - Well-configured with proper triggers for sync
2. **3-Layer Memory Model** - Solid conceptual design (input/contemplation/output)
3. **Free Energy Filtering** - Novelty-based capture prevents noise
4. **Transaction Atomicity** - All inserts use transactions correctly
5. **Emergency Backup** - Failed writes saved to JSON for recovery
6. **Embedding Coverage** - 89% of nodes have embeddings

### What's Broken

1. **Foreign Key Enforcement Disabled** - 5,000+ orphaned records
2. **Epoch-Zero Timestamps** - 58% of records have invalid timestamps
3. **No Idempotency Logic** - Duplicates created on retry
4. **Unbounded Growth** - No retention policy, 91MB → ∞
5. **Vector Search O(n)** - Loads all embeddings per query
6. **Missing Silver Layer** - Raw data used for recall

### Immediate Actions Required

1. **Run data fix SQL** (Section 8, P0)
2. **Enable FK enforcement** in connection string
3. **Add unique constraint** on (turn_id, layer)
4. **Implement retention policy** for memories > 1 year
5. **Add FAISS index** for vector search
6. **Create Silver layer** for cleaned data

---

*Review completed. The system is functional but requires immediate data integrity fixes before scaling further.*

**Data Engineering Overlord Protocol Complete.**