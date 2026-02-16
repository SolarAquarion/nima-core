# NIMA Core Memory System - Backend Architecture Review

**Review Date:** 2026-02-15  
**Reviewer:** Senior Backend Architect (ULTRATHINK Protocol)  
**Scope:** `nima-memory`, `nima-affect`, `nima-recall-live` hooks  
**Reference:** GLM-5 audit (27 issues, 4 critical) - This review builds upon those findings

---

## Executive Summary

The NIMA memory system demonstrates thoughtful design intentions with features like three-layer memory capture, affect state management, and semantic recall. However, from a backend architecture perspective, the implementation contains **significant structural weaknesses** that will manifest under production load.

**Critical Risk Level:** 🔴 **HIGH**

| Dimension | Rating | Notes |
|-----------|--------|-------|
| Data Integrity | 🟡 Medium | Transactions exist but gaps remain |
| Database Patterns | 🔴 Critical | No connection pooling, process-per-op |
| Failure Modes | 🔴 Critical | No circuit breaker, no DLQ, silent failures |
| Scalability | 🔴 Critical | Will fail at 100x load |
| Architecture Smell | 🟡 Medium | Tight coupling, missing abstractions |

---

## 1. DEEP REASONING CHAIN

### 1.1 Data Model Analysis

#### Memory Capture Flow (nima-memory)

```
agent_end → extractLayers() → createMemoryRecord() → storeMemory()
                                                         ↓
                                                   execFileSync("python3", ...)
                                                         ↓
                                                   spawn → connect → insert → close
                                                   ~50-200ms per operation
```

**Observations:**
- Each memory write spawns a new Python process
- Python script opens a fresh SQLite connection
- Transaction wraps 3 inserts + 3 edge inserts + 1 turn insert
- **GOOD:** All-or-nothing insertion prevents partial state

**CRITICAL ISSUES:**

**Issue #1: Turn ID Non-Uniqueness**
```javascript
// memory_nodes has NO unique constraint on turn_id
const turnId = `turn_${record.timestamp}`;  // timestamp has millisecond precision
```
If two agent_end events fire within the same millisecond (e.g., parallel tool calls), duplicate `turn_id` values will be inserted. The UNIQUE constraint exists on `memory_turns.turn_id` but NOT on `memory_nodes.turn_id`.

```sql
-- memory_nodes allows duplicate turn_ids:
CREATE TABLE memory_nodes (
    id INTEGER PRIMARY KEY,
    turn_id TEXT DEFAULT '',  -- NO UNIQUE CONSTRAINT
    ...
);

-- memory_turns prevents duplicates, but individual nodes can still be duplicated:
CREATE TABLE memory_turns (
    turn_id TEXT UNIQUE NOT NULL,  -- UNIQUE here only
    ...
);
```

**Impact:** Data corruption - orphaned nodes with same turn_id, inconsistent graph relationships.

**Recommendation:**
```sql
-- Add uniqueness constraint with conflict handling:
CREATE UNIQUE INDEX IF NOT EXISTS idx_nodes_turn_layer_unique 
ON memory_nodes(turn_id, layer);
```

```javascript
// Use a more unique turn_id:
const turnId = `turn_${record.timestamp}_${randomBytes(4).toString('hex')}`;
```

---

**Issue #2: Affect State Race Condition (nima-affect)**

```javascript
// Three separate operations - NOT atomic:
function updateAffectState(identityName, detectedAffects, intensity, baseline, conversationId) {
  const statePath = getStatePath(identityName, conversationId);
  const state = loadState(statePath, baseline);        // READ
  
  let values = applyDecay(state.current.values, ...);
  if (Object.keys(detectedAffects).length > 0) {
    values = blendAffect(values, detectedAffects, intensity, baseline);
  }
  
  state.current = { values, ... };
  saveState(statePath, state);                          // WRITE
}
```

**Scenario:**
1. Hook A reads state (SEEKING: 0.5)
2. Hook B reads state (SEEKING: 0.5)  
3. Hook A writes (SEEKING: 0.6)
4. Hook B writes (SEEKING: 0.55) ← **LOST UPDATE**

**Impact:** Affect state drifts inconsistently during concurrent message processing.

**Recommendation:**
```javascript
// Implement optimistic locking with version vector:
function saveState(statePath, state) {
  const existing = loadStateIfExists(statePath);
  if (existing && existing.version !== state.version) {
    // Merge conflict resolution or retry
    return mergeOrRetry(state, existing);
  }
  state.version = (state.version || 0) + 1;
  // ... atomic write
}
```

---

**Issue #3: Global Session Memory (nima-recall-live)**

```javascript
// Global mutable state - SHARED ACROSS ALL CONVERSATIONS:
const SESSION_MEMORY_IDS = new Set();
const SESSION_TOKEN_BUDGET = 500;
let sessionTokensUsed = 0;
let lastConversationId = null;
let lastQuery = "";
let lastQueryTime = 0;
let lastResult = "";
```

**This is a CRITICAL architectural flaw.**

When multiple conversations are processed concurrently (likely in a high-traffic scenario):
- Conversation A adds memory IDs to `SESSION_MEMORY_IDS`
- Conversation B sees those IDs as "already injected" and skips them
- Token budget is shared across all conversations
- Cooldown cache from Conversation A blocks queries from Conversation B

**Evidence from code:**
```javascript
function resetSessionIfNeeded(conversationId) {
  if (conversationId && conversationId !== lastConversationId) {
    // This only fires if conversationId CHANGES
    // If two conversations are interleaved, this creates chaos
    SESSION_MEMORY_IDS.clear();
    sessionTokensUsed = 0;
    lastConversationId = conversationId;
  }
}
```

**Impact:** Memory contamination between conversations, broken deduplication, unpredictable behavior under concurrent load.

**Recommendation:**
```javascript
// Use a Map keyed by conversationId:
const sessionStates = new Map();  // conversationId → { memoryIds, tokensUsed }

function getSessionState(conversationId) {
  if (!sessionStates.has(conversationId)) {
    sessionStates.set(conversationId, {
      memoryIds: new Set(),
      tokensUsed: 0,
      lastQuery: "",
      lastQueryTime: 0
    });
  }
  return sessionStates.get(conversationId);
}

// Memory cleanup:
function cleanupOldSessions(maxAgeMs = 3600000) {
  const cutoff = Date.now() - maxAgeMs;
  for (const [id, state] of sessionStates) {
    if (state.lastQueryTime < cutoff) {
      sessionStates.delete(id);
    }
  }
}
```

---

### 1.2 Consistency Guarantees Analysis

| Operation | Atomicity | Isolation | Durability | Notes |
|-----------|-----------|-----------|------------|-------|
| Memory Insert | ✅ Yes | ❌ No | ✅ Yes | SQLite WAL provides durability |
| Affect Update | ❌ No | ❌ No | ✅ Yes | File rename is durable but not atomic with read |
| Recall Query | N/A | ❌ No | N/A | No isolation between query cache states |
| FTS5 Sync | ✅ Yes | ✅ Yes | ✅ Yes | Trigger-based sync is transactional |

**ACID Compliance Gap:**
The affect state update violates ACID principles:
- Not atomic (read-modify-write without lock)
- Not isolated (concurrent writes clobber each other)
- Not consistent (no validation, can drift outside [0,1] bounds under race)

---

### 1.3 Race Condition Inventory

| # | Location | Condition | Impact | Severity |
|---|----------|-----------|--------|----------|
| RC-1 | `nima-memory/initDatabase()` | First-call race on `initAttempted` flag | DB could be initialized twice | Low |
| RC-2 | `nima-memory/storeMemory()` | Duplicate turn_id on concurrent writes | Orphaned nodes | Medium |
| RC-3 | `nima-affect/updateAffectState()` | Lost updates on concurrent reads | Inconsistent affect state | High |
| RC-4 | `nima-recall-live/sessionState` | Shared mutable globals | Cross-conversation contamination | Critical |
| RC-5 | `nima-recall-live/lastQuery` cache | Global cache across conversations | Wrong results returned | Critical |

---

## 2. DATABASE PATTERNS ANALYSIS

### 2.1 Connection Management

**Current Pattern:** Process-per-operation

```
┌─────────────┐    execFileSync    ┌─────────────┐
│ Node.js     │ ──────────────────→│ Python      │
│ Hook        │                    │ Script      │
└─────────────┘                    └─────────────┘
      │                                  │
      │         spawn process            │
      │         ~10-50ms overhead        │
      │                                  │
      │                          ┌───────▼───────┐
      │                          │ SQLite DB     │
      │                          │ (new connect) │
      │                          └───────────────┘
```

**Problems:**
1. Process spawn overhead: 10-50ms per call
2. No connection pooling - SQLite connection opened/closed each time
3. Python interpreter startup: ~20-30ms cold
4. Serialization overhead: JSON temp file → Python → parse

**Recommended Architecture:** Embedded database with connection pool

```
┌─────────────────────────────────────────────────────┐
│ Node.js Process                                     │
│  ┌─────────────┐    ┌─────────────────────────────┐│
│  │ Memory      │    │ Connection Pool             ││
│  │ Service     │───→│ ┌─────┐ ┌─────┐ ┌─────┐    ││
│  └─────────────┘    │ │Conn1│ │Conn2│ │Conn3│    ││
│                     │ └─────┘ └─────┘ └─────┘    ││
│                     └──────────────┬──────────────┘│
│                                    │               │
│                           ┌────────▼────────┐      │
│                           │ SQLite (WAL)    │      │
│                           │ or better-sqlite3│     │
│                           └─────────────────┘      │
└─────────────────────────────────────────────────────┘

Option A: better-sqlite3 (synchronous, fast)
Option B: sqlite3 + worker_threads (async, non-blocking)
```

**Performance Comparison:**

| Approach | Latency (p50) | Latency (p99) | Throughput |
|----------|---------------|---------------|------------|
| Current (execFileSync) | 50-100ms | 200-500ms | ~10-20 ops/s |
| better-sqlite3 | 0.5-2ms | 5-10ms | ~1000 ops/s |
| Connection pool + async | 1-5ms | 10-20ms | ~500 ops/s |

### 2.2 Query Optimization Analysis

**Current Indexes (nima-memory):**
```sql
CREATE INDEX idx_nodes_timestamp ON memory_nodes(timestamp);
CREATE INDEX idx_nodes_layer ON memory_nodes(layer);
CREATE INDEX idx_nodes_who ON memory_nodes(who);
CREATE INDEX idx_nodes_turn ON memory_nodes(turn_id);
CREATE INDEX idx_edges_source ON memory_edges(source_id);
CREATE INDEX idx_edges_target ON memory_edges(target_id);
CREATE INDEX idx_turns_timestamp ON memory_turns(timestamp);
```

**Missing Indexes for Common Queries:**

```sql
-- Query: Find all nodes for a conversation
SELECT * FROM memory_nodes WHERE conversation_id = ?;
-- Missing index: idx_nodes_conversation

-- Query: Recent memories by session
SELECT * FROM memory_nodes WHERE session_key = ? ORDER BY timestamp DESC;
-- Missing composite index: idx_nodes_session_timestamp

-- Query: Hybrid recall (FTS + embedding)
SELECT ... FROM memory_fts fts JOIN memory_nodes n ON fts.rowid = n.id;
-- OK: FTS5 has internal indexes, but join performance degrades with size
```

**Recommendations:**
```sql
-- Add missing indexes:
CREATE INDEX IF NOT EXISTS idx_nodes_conversation 
ON memory_nodes(conversation_id);

CREATE INDEX IF NOT EXISTS idx_nodes_session_timestamp 
ON memory_nodes(session_key, timestamp DESC);

-- Optimize recall query with covering index:
CREATE INDEX IF NOT EXISTS idx_nodes_recall_cover 
ON memory_nodes(timestamp DESC, layer, who) 
INCLUDE (summary, text);
```

### 2.3 Migration Safety Assessment

**Current Migration Pattern:**
```python
# In initDatabase() Python script:
try:
    db.execute("ALTER TABLE memory_nodes ADD COLUMN fe_score REAL DEFAULT 0.5")
except sqlite3.OperationalError:
    pass  # Column already exists
```

**Issues:**
1. No migration version tracking
2. No rollback capability
3. Silent failure on unexpected OperationalError
4. No schema validation after migration

**Recommended Migration Framework:**

```sql
-- Schema version table:
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT DEFAULT (datetime('now')),
    description TEXT
);

-- Version 1: Initial schema (current)
-- Version 2: Add fe_score column
-- Version 3: Add conversation_id index
-- etc.
```

```javascript
// Migration runner:
const MIGRATIONS = [
  { version: 1, sql: `CREATE TABLE IF NOT EXISTS memory_nodes (...)` },
  { version: 2, sql: `ALTER TABLE memory_nodes ADD COLUMN fe_score ...` },
  // ...
];

async function runMigrations(db) {
  const currentVersion = await db.getSchemaVersion();
  for (const migration of MIGRATIONS) {
    if (migration.version > currentVersion) {
      await db.runInTransaction(async () => {
        await db.exec(migration.sql);
        await db.setSchemaVersion(migration.version);
      });
    }
  }
}
```

---

## 3. FAILURE MODES ANALYSIS

### 3.1 What Breaks First

**Failure Cascade Prediction:**

```
Load Increase → What Breaks First → Why
─────────────────────────────────────────────────────────────────────
1x baseline    Nothing           System is over-provisioned
10x baseline   Python process    OS process table limits, fork bombs
               spawn bottleneck  
100x baseline  SQLite write      WAL mode limits, single-writer lock
               contention
1000x baseline Everything        No horizontal scaling path exists
```

**Detailed Failure Modes:**

#### FM-1: Process Spawn Exhaustion (Critical)

```javascript
// Current pattern spawns unlimited processes:
const result = execFileSync("python3", ["-c", storeSQL, tempFile], {
  timeout: 10000,  // 10s timeout
  encoding: "utf-8"
});
```

**Failure Scenario:**
- High message volume → many concurrent `agent_end` hooks
- Each hook spawns a Python process
- OS process table fills / memory exhausted
- Subsequent spawns fail with `ENOENT` or `EMFILE`

**Evidence of problem:**
```javascript
// No concurrency limit exists in the code
// All hooks fire in parallel without queuing
api.on("agent_end", (event, ctx) => {
  // This runs concurrently for every agent_end
  const stored = storeMemory(record);  // Each spawns Python
});
```

**Mitigation Required:**
```javascript
// Implement operation queue with concurrency limit:
import { Queue } from './queue.js';

const memoryQueue = new Queue({ concurrency: 3 });

api.on("agent_end", async (event, ctx) => {
  await memoryQueue.add(() => storeMemory(record));
});
```

---

#### FM-2: SQLite Write Contention (High)

SQLite WAL mode allows multiple readers but only ONE writer at a time.

```python
# Every write operation:
db.execute("BEGIN TRANSACTION")
# ... multiple inserts ...
db.commit()
```

**Failure Scenario:**
- 10 concurrent memory writes → 9 wait for lock
- Wait times increase linearly with write volume
- Timeouts trigger → writes fail → emergency backup files pile up
- Recovery scripts may not exist or be automated

**Current fallback exists but is incomplete:**
```javascript
// Emergency backup is saved but...
try {
  const backupFile = join(EMERGENCY_DIR, `backup_${Date.now()}_${...}.json`);
  writeFileSync(backupFile, JSON.stringify(data, null, 2));
  console.warn(`[nima-memory] ⚠️  To recover, run: python3 scripts/recover_backups.py`);
  // ^^^ But does this script exist? Is it tested?
} catch (backupErr) {
  console.error(`[nima-memory] ❌ CRITICAL: Emergency backup ALSO failed!`);
  // Data is LOST here - no dead letter queue
}
```

---

#### FM-3: Voyage API Rate Limiting (High)

```javascript
// In lazy_recall.py (embedded in nima-recall-live):
def get_embedding(text):
    client = voyageai.Client(api_key=api_key)
    result = client.embed([text], model="voyage-3-lite")
    return result.embeddings[0]
```

**Failure Scenario:**
- Every recall query calls Voyage API
- Voyage has rate limits (e.g., 300 RPM for free tier)
- Rate limit hit → HTTP 429 → query fails → no recall
- User sees degraded memory performance

**No Retry Logic Exists:**
```javascript
// Current implementation has no retry:
try {
  const result = execFileSync("python3", ...);
} catch (err) {
  console.error(`Query failed: ${err.message}`);
  return null;  // Just returns null, no retry, no caching
}
```

**Required Implementation:**
```javascript
// Exponential backoff with jitter:
async function getEmbeddingWithRetry(text, maxRetries = 3) {
  for (let i = 0; i < maxRetries; i++) {
    try {
      return await getEmbedding(text);
    } catch (err) {
      if (err.status === 429) {  // Rate limited
        const delay = Math.pow(2, i) * 1000 + Math.random() * 1000;
        await sleep(delay);
        continue;
      }
      throw err;
    }
  }
  // Fallback to FTS-only mode
  return { embedding: null, mode: 'fts-fallback' };
}
```

---

### 3.2 Error Handling Completeness Analysis

| Error Type | Handled? | Log Level | Recovery | Notes |
|------------|----------|-----------|----------|-------|
| DB connection failure | ✅ | ERROR | Retry on next hook | Init flag allows retry |
| Python spawn failure | ✅ | ERROR | Emergency JSON backup | Recovery manual |
| Write timeout | ✅ | ERROR | Emergency JSON backup | No timeout configured? |
| JSON parse error | ❌ | - | None | Will throw unhandled |
| FTS5 query syntax error | ❌ | - | None | Sanitization incomplete |
| API rate limit (Voyage) | ❌ | - | None | Returns null |
| File permissions error | ❌ | - | None | Silent failure in saveState |
| Memory allocation error | ❌ | - | None | Process crash |
| Concurrent write conflict | ❌ | - | None | Lost update |

**Unhandled Error Example:**
```javascript
// In nima-affect saveState:
function saveState(statePath, state) {
  try {
    // ...
    writeFileSync(tmpPath, JSON.stringify(state, null, 2));
    renameSync(tmpPath, statePath);
  } catch (e) {
    console.error("[nima-affect] Failed to save state:", e.message);
    // What happens next? State is lost, but caller doesn't know
    // Should throw or return error status
  }
}
```

---

### 3.3 Circuit Breaker Assessment

**Current State:** No circuit breaker exists.

**What happens when SQLite is down:**
```
Attempt 1: storeMemory() → spawn Python → Python fails → emergency backup
Attempt 2: storeMemory() → spawn Python → Python fails → emergency backup
Attempt 3: storeMemory() → spawn Python → Python fails → emergency backup
... (continues indefinitely)
```

**Required Circuit Breaker:**
```javascript
class CircuitBreaker {
  constructor(failureThreshold = 5, resetTimeout = 60000) {
    this.failures = 0;
    this.failureThreshold = failureThreshold;
    this.resetTimeout = resetTimeout;
    this.state = 'CLOSED';  // CLOSED, OPEN, HALF_OPEN
    this.lastFailureTime = null;
  }

  async execute(fn) {
    if (this.state === 'OPEN') {
      if (Date.now() - this.lastFailureTime > this.resetTimeout) {
        this.state = 'HALF_OPEN';
      } else {
        throw new Error('Circuit breaker is OPEN');
      }
    }

    try {
      const result = await fn();
      this.onSuccess();
      return result;
    } catch (err) {
      this.onFailure();
      throw err;
    }
  }

  onSuccess() {
    this.failures = 0;
    this.state = 'CLOSED';
  }

  onFailure() {
    this.failures++;
    this.lastFailureTime = Date.now();
    if (this.failures >= this.failureThreshold) {
      this.state = 'OPEN';
    }
  }
}

// Usage:
const memoryDbBreaker = new CircuitBreaker(5, 60000);

api.on("agent_end", async (event, ctx) => {
  try {
    await memoryDbBreaker.execute(() => storeMemory(record));
  } catch (err) {
    if (err.message === 'Circuit breaker is OPEN') {
      // Fast fail - don't even try to connect
      await fallbackToQueue(record);  // Store in memory queue for later retry
    }
  }
});
```

---

## 4. SCALABILITY ANALYSIS

### 4.1 Load Capacity Projections

| Metric | Current | 10x Load | 100x Load | 1000x Load |
|--------|---------|----------|-----------|------------|
| Memory writes/day | ~100 | ~1,000 | ~10,000 | ~100,000 |
| Recall queries/day | ~500 | ~5,000 | ~50,000 | ~500,000 |
| SQLite DB size | ~50MB | ~500MB | ~5GB | ~50GB |
| Python spawns/sec | ~0.001 | ~0.01 | ~0.1 | ~1 |
| Embedding API calls/day | ~500 | ~5,000 | ~50,000 | ~500,000 |

**Breaking Points:**

1. **~100 writes/min:** SQLite write lock contention becomes noticeable
2. **~1,000 writes/min:** Write queue backs up, timeouts increase
3. **~10,000 recalls/day:** Voyage API rate limits (depends on tier)
4. **~1GB DB size:** FTS5 query performance degrades without optimization

### 4.2 Horizontal Scaling Assessment

**Current Architecture:** Single-node, single-process

**Can it scale horizontally?** ❌ NO

**Barriers:**
1. SQLite file-based storage cannot be shared across nodes
2. In-memory session state (nima-recall-live) cannot be shared
3. Affect state files would have contention across nodes
4. No message queue for async processing

**Scaling Architecture Recommendations:**

#### Option A: Vertical Scaling (Simpler)

```
┌──────────────────────────────────────────────────────────┐
│ Single Node (upgraded)                                   │
│  ┌────────────────┐   ┌───────────────┐   ┌───────────┐ │
│  │ Node.js Hook   │   │ better-sqlite3│   │ Redis     │ │
│  │ Runner         │   │ (pool: 10)    │   │ (cache)   │ │
│  │ (cluster mode) │   └───────┬───────┘   └─────┬─────┘ │
│  └────────────────┘           │                 │       │
│                               ▼                 │       │
│                        ┌──────────────┐        │       │
│                        │ SQLite DB    │◄───────┘       │
│                        │ (100GB SSD)  │                │
│                        └──────────────┘                │
└──────────────────────────────────────────────────────────┘

Capacity: ~10,000 writes/day, ~100,000 reads/day
```

#### Option B: Horizontal Scaling (Complex but Scalable)

```
┌─────────────────────────────────────────────────────────────────────┐
│                        Load Balancer                                 │
└───────────────────────────┬─────────────────────────────────────────┘
                            │
        ┌───────────────────┼───────────────────┐
        │                   │                   │
        ▼                   ▼                   ▼
┌──────────────┐   ┌──────────────┐   ┌──────────────┐
│ Node.js      │   │ Node.js      │   │ Node.js      │
│ Instance 1   │   │ Instance 2   │   │ Instance 3   │
└──────┬───────┘   └──────┬───────┘   └──────┬───────┘
       │                  │                  │
       └──────────────────┼──────────────────┘
                          │
        ┌─────────────────┼─────────────────┐
        │                 │                 │
        ▼                 ▼                 ▼
┌──────────────┐   ┌──────────────┐   ┌──────────────┐
│ Redis        │   │ PostgreSQL   │   │ Voyage API   │
│ (session,    │   │ (memory      │   │ (embeddings) │
│ affect,      │   │ storage)     │   │              │
│ recall cache)│   │ + FTS        │   │              │
└──────────────┘   └──────────────┘   └──────────────┘

Capacity: Unlimited (horizontal)
```

### 4.3 Embedding API Scalability

**Current Issue:** Every recall queries Voyage API in hybrid mode.

```
Recall Request → Voyage API (embed query) → Wait → Use embedding
                     │
                     ▼
              Rate Limited at ~300 RPM (free tier)
              or ~3000 RPM (paid tier)
```

**Required Architecture: Query Caching + Batching**

```javascript
// Embedding cache (LRU):
import LRU from 'lru-cache';

const embeddingCache = new LRU({
  max: 10000,  // 10k cached embeddings
  ttl: 1000 * 60 * 60 * 24,  // 24 hours
});

async function getEmbeddingCached(text) {
  const normalized = text.toLowerCase().trim().substring(0, 500);
  const cached = embeddingCache.get(normalized);
  if (cached) return cached;
  
  const embedding = await getEmbeddingFromAPI(normalized);
  embeddingCache.set(normalized, embedding);
  return embedding;
}

// Or store embeddings in DB for common queries:
// CREATE TABLE embedding_cache (query_hash TEXT PRIMARY KEY, embedding BLOB);
```

---

## 5. ARCHITECTURE SMELL ANALYSIS

### 5.1 Tight Coupling Issues

**Issue AC-1: Circular Import Risk**

```javascript
// nima-memory/index.js LINE 433:
import nimaRecallLivePlugin from "./recall-hook.js";
// ...
nimaRecallLivePlugin(api, config);  // Direct invocation
```

Both modules are loaded into the same process and call each other. This creates:
1. Initialization order dependency
2. Shared mutable state leakage
3. Testing difficulty (can't mock one without the other)

**Recommendation:** Event-driven decoupling:
```javascript
// nima-memory only emits events:
api.emit("memory:stored", { turnId, layers, affect });

// nima-recall-live subscribes:
api.on("memory:stored", (data) => {
  // Update recall indexes, warm cache, etc.
});
```

---

**Issue AC-2: Path Duplication**

```javascript
// nima-affect/index.js:
const nimaHome = process.env.NIMA_HOME || join(os.homedir(), ".nima");
const affectDir = join(nimaHome, "affect");

// nima-recall-live/index.js:
const nimaHome = process.env.NIMA_HOME || join(os.homedir(), ".nima");
// ... but doesn't use affectDir consistently
```

**Recommendation:** Centralized configuration module:
```javascript
// config/paths.js
export const NIMA_HOME = process.env.NIMA_HOME || join(os.homedir(), ".nima");
export const MEMORY_DIR = join(NIMA_HOME, "memory");
export const AFFECT_DIR = join(NIMA_HOME, "affect");
export const GRAPH_DB = join(MEMORY_DIR, "graph.sqlite");
```

---

### 5.2 Missing Abstractions

**Issue AC-3: No Repository Pattern**

Database access is scattered across inline Python scripts embedded as JavaScript strings:

```javascript
const storeSQL = `
import sqlite3, json, sys
# 60+ lines of Python as a JavaScript string...
`;
execFileSync("python3", ["-c", storeSQL, tempFile]);
```

**Problems:**
- No IDE support (no autocomplete, no syntax highlighting)
- No linting for SQL/Python
- No unit testing possible
- Changes require rebuilding JavaScript

**Recommendation:** Extract to separate Python modules and JavaScript repository layer:

```javascript
// repositories/memoryRepository.js
export class MemoryRepository {
  constructor(db) {
    this.db = db;  // better-sqlite3 Database instance
  }

  async storeTurn(turn) {
    const stmt = this.db.prepare(`
      INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score)
      VALUES (@timestamp, @layer, @text, @summary, @who, @affect_json, @session_key, @conversation_id, @turn_id, @fe_score)
    `);
    
    return this.db.transaction(() => {
      const inputId = stmt.run({ ...turn.input, layer: 'input' }).lastInsertRowid;
      const contempId = stmt.run({ ...turn.contemplation, layer: 'contemplation' }).lastInsertRowid;
      const outputId = stmt.run({ ...turn.output, layer: 'output' }).lastInsertRowid;
      this.createEdges(inputId, contempId, outputId);
      this.createTurnGroup(turn.turnId, inputId, contempId, outputId, turn);
      return { inputId, contempId, outputId };
    })();
  }
  
  // ... other methods
}
```

---

**Issue AC-4: No Service Layer**

Business logic is mixed with storage logic in hooks:

```javascript
// Current: Everything in the hook
api.on("agent_end", (event, ctx) => {
  // Extraction logic
  const layers = extractLayers(event.messages);
  
  // Business logic
  const feScore = calculateFEScoreWithConfig(...);
  
  // Storage logic
  const stored = storeMemory(record);
  
  // Error handling
  if (!stored) { ... }
});
```

**Recommendation:** Service layer architecture:
```javascript
// services/MemoryService.js
export class MemoryService {
  constructor(repository, affectService, config) {
    this.repository = repository;
    this.affectService = affectService;
    this.config = config;
  }

  async captureMemory(messages, context) {
    const layers = this.extractLayers(messages);
    if (!layers || this.isLowQuality(layers)) return null;
    
    const affect = await this.affectService.getCurrentState(context.conversationId);
    const feScore = this.calculateFreeEnergy(layers, affect);
    
    if (feScore < this.config.minFeThreshold) {
      return { skipped: true, reason: 'low-fe-score' };
    }
    
    const record = this.createRecord(layers, affect, context, feScore);
    return this.repository.storeTurn(record);
  }
}

// Hook becomes thin:
api.on("agent_end", async (event, ctx) => {
  await memoryService.captureMemory(event.messages, ctx);
});
```

---

### 5.3 Technical Debt Inventory

| ID | Location | Issue | Severity | Effort |
|----|----------|-------|----------|--------|
| TD-1 | nima-memory L287-350 | Inline Python script as string | High | Medium |
| TD-2 | nima-recall-live L23 | Global mutable state | Critical | Medium |
| TD-3 | nima-affect L145-160 | No versioning for state | Medium | Low |
| TD-4 | All files | `console.error` for logging | Low | Low |
| TD-5 | nima-recall-live L180-280 | Deprecated `quickRecallLegacy` function | Low | Low |
| TD-6 | nima-memory L430-440 | Fallback path with manual recovery script | Medium | Medium |
| TD-7 | All files | Magic strings for paths | Medium | Low |
| TD-8 | nima-recall-live L350-360 | Debug trace file write | Low | Low |

---

## 6. SECURITY CONSIDERATIONS

### 6.1 Input Validation

**SQL Injection Risk:** LOW (parameterized queries used)

```python
# Good: Parameterized query
db.execute(
    "INSERT INTO memory_nodes (...) VALUES (?, ?, ?, ...)",
    (data['timestamp'], data['input']['text'], ...)
)
```

**File Path Traversal Risk:** MEDIUM

```javascript
// ConversatonId used in filename without full sanitization:
const safeId = conversationId.replace(/[^a-zA-Z0-9_-]/g, "_").slice(0, 64);
return join(convDir, `${identityName}_${safeId}.json`);
```

**Recommendation:**
```javascript
// Use UUIDs instead of user-provided IDs:
const conversationUuid = createHash('sha256')
  .update(conversationId)
  .digest('hex')
  .substring(0, 32);
```

### 6.2 DoS Vectors

| Vector | Risk | Mitigation |
|--------|------|------------|
| Memory bomb (huge text) | Medium | Text truncation exists (MAX_TEXT_LENGTH) |
| Rapid-fire messages (DB lock) | High | No rate limiting |
| Embedding API exhaustion | High | No caching, no fallback |
| FTS5 query injection | Low | Basic sanitization exists |
| Process spawn flood | High | No concurrency limit |

---

## 7. RECOMMENDATIONS SUMMARY

### Critical (Fix Immediately)

1. **RC-4: Session state contamination** - Use Map keyed by conversationId
2. **FM-1: Process spawn exhaustion** - Implement operation queue
3. **Missing circuit breaker** - All external calls need circuit breaker

### High (Fix in Next Sprint)

4. **RC-3: Affect state race condition** - Implement optimistic locking
5. **Issue #1: Turn ID uniqueness** - Add unique constraint
6. **FM-2: SQLite write contention** - Implement connection pooling
7. **FM-3: Voyage API rate limiting** - Implement caching + retry

### Medium (Technical Debt)

8. **TD-1: Inline Python scripts** - Extract to repository layer
9. **TD-6: Manual recovery script** - Automate with DLQ
10. **Missing indexes** - Add schema migration with new indexes

### Low (Nice to Have)

11. **TD-4: Structured logging** - Use proper logging framework
12. **TD-7: Magic strings** - Centralize configuration
13. **Horizontal scaling prep** - Design for future scalability

---

## 8. PROPOSED ARCHITECTURE (Target State)

```
┌─────────────────────────────────────────────────────────────────────────┐
│                           NIMA Memory System v2                         │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ┌─────────────┐     ┌─────────────────┐     ┌─────────────────────┐   │
│  │ Hook Layer  │────▶│ Service Layer   │────▶│ Repository Layer    │   │
│  │             │     │                 │     │                     │   │
│  │ agent_end   │     │ MemoryService   │     │ MemoryRepository    │   │
│  │ before_...  │     │ AffectService   │     │ AffectRepository    │   │
│  │ message_... │     │ RecallService   │     │ RecallRepository    │   │
│  └─────────────┘     └────────┬────────┘     └──────────┬──────────┘   │
│                               │                         │              │
│                               ▼                         ▼              │
│                      ┌────────────────────────────────────────┐        │
│                      │            Infrastructure              │        │
│                      │                                        │        │
│                      │  ┌──────────┐  ┌─────────┐  ┌───────┐ │        │
│                      │  │better-   │  │ Redis   │  │Circuit│ │        │
│                      │  │sqlite3   │  │ (cache) │  │Breaker│ │        │
│                      │  │(pool)    │  │         │  │ (ops) │ │        │
│                      │  └────┬─────┘  └────┬────┘  └───────┘ │        │
│                      │       │             │                  │        │
│                      └───────┼─────────────┼──────────────────┘        │
│                              ▼             ▼                           │
│                       ┌────────────┐  ┌─────────────┐                  │
│                       │ SQLite WAL │  │ Embedding   │                  │
│                       │ Database   │  │ Cache       │                  │
│                       │ (~100GB)   │  │ (Redis)     │                  │
│                       └────────────┘  └─────────────┘                  │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘

Key Properties:
✓ No global mutable state
✓ Proper connection pooling
✓ Circuit breaker on all external calls
✓ Repository pattern for data access
✓ Service layer for business logic
✓ Redis for distributed caching
✓ Event-driven module communication
✓ Structured logging
✓ Circuit breaker + retry policies
```

---

## 9. METRICS TO MONITOR

Post-refactoring, implement these observability metrics:

```javascript
// Prometheus metrics:
memory_writes_total{status="success|failure|skipped"}
memory_write_latency_seconds{quantile="0.5|0.9|0.99"}
recall_queries_total{mode="fts|hybrid|fallback"}
recall_latency_seconds{quantile="0.5|0.9|0.99"}
affect_updates_total
sqlite_pool_connections_active
sqlite_pool_connections_idle
sqlite_query_latency_seconds
voyage_api_calls_total{status="success|rate_limited|error"}
voyage_api_latency_seconds
circuit_breaker_state{service="memory_db|voyage|redis"}
session_state_entries{type="memory_ids|token_budget"}
```

---

## 10. CONCLUSION

The NIMA memory system has a solid conceptual foundation but suffers from implementation patterns that are unsuitable for production load:

**Immediate Actions Required:**
1. Fix session state contamination (RC-4) - Critical for correctness
2. Add operation queue to prevent process exhaustion
3. Implement circuit breaker for external calls

**Medium-Term Refactoring:**
4. Replace execFileSync with better-sqlite3
5. Extract business logic to service layer
6. Add proper connection pooling
7. Implement embedding caching

The system will function for light personal use but will fail unpredictably under concurrent load or sustained high throughput. The architecture needs significant strengthening before production deployment.

---

**End of Review**