# NIMA Core Hook System Security Audit Report

**Date:** 2026-02-15  
**Auditor:** GLM-5 Security Analysis  
**Scope:** nima-memory, nima-affect, nima-recall-live OpenClaw plugins  

---

## Executive Summary

### Top 5 Critical Findings

| # | Severity | Finding | Location |
|---|----------|---------|----------|
| 1 | **CRITICAL** | Synchronous `execFileSync` blocks Node.js event loop during DB operations and embedding calls - can freeze gateway for 10+ seconds | `nima-memory/index.js`, `nima-recall-live/index.js` |
| 2 | **CRITICAL** | SQL/Query injection vulnerability - LadybugDB uses string interpolation in queries without proper sanitization | `ladybug_recall.py:62-78` |
| 3 | **CRITICAL** | Unbounded memory growth - `SESSION_MEMORY_IDS` Set grows indefinitely; no cleanup mechanism | `nima-recall-live/index.js:28-30` |
| 4 | **HIGH** | Missing input validation - Python script output parsed as JSON without try/catch in multiple paths | `nima-memory/index.js`, `nima-recall-live/index.js` |
| 5 | **HIGH** | No database transaction rollback on Python script failure - partial writes possible on error | `nima-memory/index.js` (storeMemory function) |

---

## 1. Security Issues

### CRITICAL Issues

#### 1.1 Event Loop Blocking via Synchronous Child Process Execution

**Location:** 
- `nima-memory/index.js:298-322` (`initDatabase`)
- `nima-memory/index.js:378-432` (`storeMemory`)
- `nima-memory/index.js:495-514` (`healthCheck`)
- `nima-recall-live/index.js:142-180` (`quickRecall`)
- `recall-hook.js:94-142` (`quickRecall`)

**Issue:** All database operations use `execFileSync("python3", ...)` with timeouts of 5-30 seconds. This blocks the Node.js event loop, preventing the gateway from processing other requests. An attacker could trigger many memory writes simultaneously to freeze the system.

**Attack Vector:**
```
1. Send many messages rapidly
2. Each triggers storeMemory() which blocks for up to 10 seconds
3. Gateway becomes unresponsive
4. Potential DoS
```

**Recommendation:**
```javascript
// Replace execFileSync with promisified execFile
import { execFile } from "node:child_process";
import { promisify } from "node:util";
const execFileAsync = promisify(execFile);

// Use async/await in hook handlers
async function storeMemory(record) {
  try {
    const { stdout } = await execFileAsync("python3", ["-c", script, tempFile], {
      timeout: 10000
    });
    // ...
  } catch (err) {
    // Handle error
  }
}
```

---

#### 1.2 SQL Injection in LadybugDB Queries

**Location:** `ladybug_recall.py:62-78`

**Issue:** String interpolation is used directly in queries without proper parameterization:

```python
# VULNERABLE - user input directly in query
def text_search(query: str, limit: int = MAX_RESULTS) -> List[Dict]:
    result = conn.execute(f"""
        MATCH (n:MemoryNode)
        WHERE (n.text CONTAINS '{safe_query}' OR n.summary CONTAINS '{safe_query}')
        ...
    """)
```

The `sanitize_query` function only removes some characters but doesn't prevent all injection attacks:
```python
def sanitize_query(text: str) -> str:
    # Still vulnerable - can bypass with Unicode or edge cases
    sanitized = re.sub(r"[^a-zA-Z0-9\s\-\.,!?']", "", text)
```

**Attack Vector:**
```python
# Attacker crafts query like:
query = "memory') OR 1=1 RETURN n.password, n.secret //"
# Results in: WHERE (n.text CONTAINS 'memory') OR 1=1 RETURN n.password...
```

**Recommendation:**
- Use parameterized queries if LadybugDB supports them
- Escape all special characters including single quotes
- Consider using an allowlist approach for query patterns
- Add query logging for security monitoring

```python
# Better approach - escape properly
def sanitize_query_ladybug(text: str) -> str:
    if not text:
        return ""
    # Escape single quotes by doubling them (SQL standard)
    text = text.replace("'", "''")
    # Remove dangerous graph query keywords
    text = re.sub(r'\b(RETURN|MATCH|CREATE|DELETE|SET|WITH|UNWIND)\b', '', text, flags=re.IGNORECASE)
    # Limit length
    return text[:500]
```

---

#### 1.3 Unbounded Memory Growth (Memory Leak)

**Location:** `nima-recall-live/index.js:28-30`

```javascript
// Session-level memory tracking for deduplication and budget
const SESSION_MEMORY_IDS = new Set();
let sessionTokensUsed = 0;
```

**Issue:** 
1. `SESSION_MEMORY_IDS` Set grows indefinitely - never cleared
2. `sessionTokensUsed` only increases during session
3. No upper bound on either variable
4. In long-running sessions, this can consume all available memory

**Attack Vector:**
```
1. Attacker sends many unique messages
2. Each memory ID added to SESSION_MEMORY_IDS
3. After ~10M messages, Set could hold ~100MB+ of string data
4. Node process runs out of memory, gateway crashes
```

**Recommendation:**
```javascript
// Add session management with limits
const MAX_SESSION_MEMORIES = 1000;
const MAX_SESSION_TOKENS = 5000;

function addMemoryId(id) {
  if (SESSION_MEMORY_IDS.size >= MAX_SESSION_MEMORIES) {
    // Remove oldest entries (Need to track order)
    const oldest = SESSION_MEMORY_IDS_ITERATOR.next().value;
    SESSION_MEMORY_IDS.delete(oldest);
  }
  SESSION_MEMORY_IDS.add(id);
}

// Reset session state periodically or on conversation end
api.on("conversation_end", () => {
  SESSION_MEMORY_IDS.clear();
  sessionTokensUsed = 0;
});
```

---

#### 1.4 Command Injection Potential via Script Paths

**Location:** Multiple files construct Python script paths:

```javascript
// nima-memory/index.js:496
const embeddingScript = join(MEMORY_DIR, "..", "..", "openclaw_hooks", "nima-memory", "embeddings.py");

// nima-recall-live/index.js:126-129
const ladybugPath = join(os.homedir(), ".openclaw", "extensions", "nima-recall-live", "ladybug_recall.py");
```

**Issue:** While paths are hardcoded with `join()`, if any component comes from user-controlled source (like `os.homedir()` in some environments), it could be manipulated. Additionally, if an attacker can create files at these locations, they could plant malicious Python scripts.

**Attack Vector:** 
- If attacker can write to `~/.openclaw/extensions/nima-recall-live/ladybug_recall.py`, they get code execution
- Python script runs with same permissions as gateway

**Recommendation:**
1. Verify script integrity with checksums before execution
2. Use absolute paths from configuration, not computed paths
3. Set file permissions to prevent modification
4. Consider embedding Python scripts in the Node package or using node-native solutions

---

### HIGH Severity Issues

#### 1.5 Missing JSON Parse Error Handling

**Location:** Multiple locations parse Python output as JSON without adequate error handling:

```javascript
// nima-memory/index.js:543 (healthCheck)
return JSON.parse(result);  // No try-catch around this

// nima-recall-live/index.js:175-182
const result = execFileSync("python3", ["-I", ...args], {...});
return JSON.parse(result);  // Will throw if Python outputs error message
```

**Issue:** If a Python script fails and outputs an error message instead of JSON, the entire hook crashes.

**Recommendation:**
```javascript
function safeJsonParse(str, fallback = null) {
  try {
    return JSON.parse(str);
  } catch (err) {
    console.error(`[nima-memory] JSON parse failed: ${err.message}`);
    console.error(`[nima-memory] Raw output: ${str?.substring(0, 200)}`);
    return fallback;
  }
}
```

---

#### 1.6 Database Transaction Not Rolled Back on Script Exit

**Location:** `nima-memory/index.js:396-430`

```python
# Python script in storeMemory function
db.execute("BEGIN TRANSACTION")
# ... inserts ...
db.commit()
db.close()
```

**Issue:** If the script crashes between BEGIN TRANSACTION and COMMIT (e.g., timeout killed by Node.js), the transaction is not explicitly rolled back. SQLite will auto-rollback when connection closes, but explicit handling is better.

**Recommendation:**
```python
try:
    db.execute("BEGIN TRANSACTION")
    # ... operations ...
    db.commit()
except Exception as e:
    db.execute("ROLLBACK")
    raise
finally:
    db.close()
```

---

#### 1.7 Temp File Race Condition

**Location:** `nima-memory/index.js:361-430`

```javascript
const tempFile = join(os.tmpdir(), `nima-memory-${randomBytes(8).toString("hex")}.json`);
try {
  writeFileSync(tempFile, JSON.stringify(data), "utf-8");
  // ... process ...
} finally {
  try {
    if (existsSync(tempFile)) {
      unlinkSync(tempFile);
    }
  } catch (cleanupErr) {
    console.error(`Failed to clean up temp file: ${cleanupErr.message}`);
  }
}
```

**Issue:** 
1. Temp files use predictable naming pattern with only 8 random bytes
2. If cleanup fails, temp files accumulate in `/tmp`
3. No cleanup of old temp files from previous crashes
4. Race condition: file could be read/deleted by another process between write and exec

**Recommendation:**
```javascript
// Use mkdtemp for isolation
import { mkdtempSync, rmSync } from "node:fs";
const tempDir = mkdtempSync(join(os.tmpdir(), "nima-memory-"));
const tempFile = join(tempDir, "data.json");
try {
  writeFileSync(tempFile, JSON.stringify(data));
  // ... process ...
} finally {
  // Remove entire directory
  rmSync(tempDir, { recursive: true, force: true });
}

// Add startup cleanup for orphaned temp directories
const tmpPrefix = join(os.tmpdir(), "nima-memory-");
// ... glob and clean old directories ...
```

---

#### 1.8 Temp Directory Cleanup Missing in Recall Hook

**Location:** `recall-hook.js:103-145`

```javascript
const tmpDir = mkdtempSync(join(os.tmpdir(), "nima-recall-live-"));
const queryFile = join(tmpDir, "query.json");
try {
  writeFileSync(queryFile, JSON.stringify({...}));
  // ... execFileSync can throw ...
} finally {
  try { unlinkSync(queryFile); } catch {}
  try { require("fs").rmdirSync(tmpDir); } catch {}
}
```

**Issue:** Cleanup is done but with empty catch blocks. If the directory contains any additional files, `rmdirSync` will fail silently. Additionally, the `require("fs")` inside the function is inconsistent.

**Recommendation:**
```javascript
import { rmSync } from "node:fs";

// In finally block:
try {
  rmSync(tmpDir, { recursive: true, force: true });
} catch (cleanupErr) {
  console.error(`[nima-recall-live] Failed to clean temp dir: ${cleanupErr.message}`);
}
```

---

### MEDIUM Severity Issues

#### 1.9 Debug Log File Without Rotation

**Location:** `nima-recall-live/index.js:311-320`

```javascript
const debugPath = join(os.homedir(), ".nima", "recall_trace.log");
try {
  writeFileSync(debugPath, JSON.stringify({...}, null, 2) + "\n", { flag: "a" });
} catch (e) {}
```

**Issue:** 
1. Log file grows indefinitely with every recall
2. No rotation mechanism
3. Empty catch block silently swallows errors
4. Could fill disk over time

**Recommendation:**
- Implement log rotation (size or time-based)
- Add log level control
- Use a proper logging library

---

#### 1.10 Affect State File Write Race Condition

**Location:** `nima-affect/index.js:145-152`

```javascript
function saveState(statePath, state) {
  try {
    // Atomic write: write to .tmp file, then rename
    const tmpPath = statePath + '.tmp';
    writeFileSync(tmpPath, JSON.stringify(state, null, 2));
    renameSync(tmpPath, statePath);
  } catch (e) {
    console.error("[nima-affect] Failed to save state:", e.message);
  }
}
```

**Issue:** The atomic write pattern is good, but concurrent writes could still cause issues:
1. Two processes writing to same `.tmp` file simultaneously
2. No lock mechanism
3. Error handling swallows the error without recovery

**Recommendation:**
```javascript
import { randomBytes } from "node:crypto";

function saveState(statePath, state) {
  // Use unique temp file per write
  const tmpPath = `${statePath}.${randomBytes(4).toString('hex')}.tmp`;
  try {
    writeFileSync(tmpPath, JSON.stringify(state, null, 2));
    renameSync(tmpPath, statePath);
  } catch (e) {
    console.error("[nima-affect] Failed to save state:", e.message);
    // Cleanup temp file on failure
    try { unlinkSync(tmpPath); } catch {}
  }
}
```

---

#### 1.11 No Rate Limiting on External API Calls

**Location:** `lazy_recall.py:98-101` and `embeddings.py:65-68`

```python
def get_embedding(text):
    client = voyageai.Client(api_key=VOYAGE_API_KEY)
    result = client.embed([text[:500]], model="voyage-3-lite")
    return result.embeddings[0]
```

**Issue:**
1. No timeout on Voyage API calls
2. No rate limiting (Voyage has 300 RPM limit)
3. No exponential backoff on failure
4. API key read from env on every call (not cached)

**Recommendation:**
```python
import voyageai
from functools import lru_cache

# Cache client
_voyage_client = None

def get_voyage_client():
    global _voyage_client
    if _voyage_client is None:
        _voyage_client = voyageai.Client(api_key=VOYAGE_API_KEY, max_retries=3)
    return _voyage_client

def get_embedding_with_retry(text, max_retries=3, timeout=10):
    client = get_voyage_client()
    for attempt in range(max_retries):
        try:
            result = client.embed([text[:500]], model="voyage-3-lite", timeout=timeout)
            return result.embeddings[0]
        except voyageai.error.RateLimitError:
            wait = 2 ** attempt
            time.sleep(wait)
        except Exception as e:
            if attempt == max_retries - 1:
                raise
            time.sleep(1)
    return None
```

---

## 2. Performance Issues

### 2.1 Synchronous File I/O on Every Message

**Location:** `nima-affect/index.js:116-138`

```javascript
function loadState(statePath, baseline) {
  try {
    if (existsSync(statePath)) {
      const state = JSON.parse(readFileSync(statePath, "utf-8"));
      // ...
    }
  } catch (e) { /* corrupted, start fresh */ }
  // ...
}

function saveState(statePath, state) {
  // ...
  writeFileSync(tmpPath, JSON.stringify(state, null, 2));
  // ...
}
```

**Issue:** Every message triggers both `loadState` and `saveState`, each performing synchronous file I/O. In high-throughput scenarios, this can bottleneck the system.

**Impact:** ~5-10ms of blocking per message on SSD, worse on HDD.

**Recommendation:**
```javascript
// Use in-memory cache with async persistence
let _stateCache = new Map();
let _dirtyStates = new Set();
let _flushInterval = null;

function loadStateCached(statePath, baseline) {
  if (_stateCache.has(statePath)) {
    return _stateCache.get(statePath);
  }
  // Load from disk and cache
  const state = loadState(statePath, baseline);
  _stateCache.set(statePath, state);
  return state;
}

function saveStateAsync(statePath, state) {
  _stateCache.set(statePath, state);
  _dirtyStates.add(statePath);
  
  // Batch flush every 5 seconds
  if (!_flushInterval) {
    _flushInterval = setInterval(flushStates, 5000);
  }
}

async function flushStates() {
  for (const path of _dirtyStates) {
    const state = _stateCache.get(path);
    await writeFileAsync(path, JSON.stringify(state, null, 2));
  }
  _dirtyStates.clear();
}
```

---

### 2.2 No Database Connection Pooling

**Location:** All SQLite operations open new connections:

```python
# nima-memory Python scripts
db = sqlite3.connect(params["db_path"])
# ... do work ...
db.close()
```

**Issue:** Each memory write opens a new connection, creates temp files, and closes. SQLite connection overhead is ~1-5ms but adds up.

**Recommendation:**
- Use connection pooling with `sqlite3.connect()` plus `check_same_thread=False`
- Or migrate to a connection pooler
- Or use WAL mode connection sharing

---

### 2.3 Embedding Indexing on Every Compaction

**Location:** `nima-memory/index.js:494-514`

```javascript
api.on("after_compaction", (event, ctx) => {
  // ...
  const result = execFileSync("python3", [embeddingScript, "backfill", "--batch-size", "100"], {
    timeout: 30000,  // 30 second block!
    encoding: "utf-8",
    cwd: dirname(embeddingScript)
  });
});
```

**Issue:** After every compaction, a backfill operation runs synchronously with a 30-second timeout. This blocks the gateway.

**Recommendation:**
1. Make this operation async
2. Use a background queue/process
3. Only run backfill if there are un-embedded nodes

---

### 2.4 Lexicon Lookup O(n) per Word

**Location:** `nima-affect/index.js:86-110`

```javascript
const words = text.toLowerCase().replace(/['']/g, "'").split(/[\s,.:;!?()\[\]{}"]+/).filter(Boolean);

for (const word of words) {
  const stems = [word];
  // ... stemming ...
  for (const stem of stems) {
    const mapping = LEXICON_LOWER[stem];
    // ...
  }
}
```

**Issue:** For each word, multiple stemming attempts are made. For a 100-word message, this could be 500+ lookups.

**Recommendation:** Build a Trie for the lexicon, or pre-stem words during lexicon build.

---

### 2.5 No Caching for Recall Queries

**Location:** `nima-recall-live/index.js:33-40`

```javascript
// Simple cache to avoid redundant queries
let lastQuery = "";
let lastQueryTime = 0;
let lastResult = "";
```

**Issue:** The cache only stores one result. Similar queries won't benefit from caching.

**Recommendation:**
```javascript
import QuickLRU from 'quick-lru';

const queryCache = new QuickLRU({ maxSize: 100, maxAge: 60000 }); // 100 queries, 60s TTL

function quickRecallWithCache(query) {
  const cached = queryCache.get(query);
  if (cached) return cached;
  
  const result = quickRecall(query);
  queryCache.set(query, result);
  return result;
}
```

---

## 3. Reliability Issues

### 3.1 No Retry Logic for Transient Failures

**Location:** All database and API calls lack retry logic.

**Issue:** Network blips, temporary file locks, or API timeouts cause permanent failures.

**Recommendation:**
```javascript
async function withRetry(fn, options = {}) {
  const { maxRetries = 3, baseDelay = 100, maxDelay = 5000 } = options;
  
  for (let attempt = 0; attempt < maxRetries; attempt++) {
    try {
      return await fn();
    } catch (err) {
      if (attempt === maxRetries - 1) throw err;
      
      const delay = Math.min(baseDelay * Math.pow(2, attempt), maxDelay);
      await new Promise(r => setTimeout(r, delay));
    }
  }
}
```

---

### 3.2 No Circuit Breaker for External APIs

**Location:** Voyage API calls, LadybugDB queries

**Issue:** If Voyage API is down, every message will wait for timeout before failing. No circuit breaking to fail fast.

**Recommendation:**
```javascript
class CircuitBreaker {
  constructor(options = {}) {
    this.failureThreshold = options.failureThreshold || 5;
    this.resetTimeout = options.resetTimeout || 30000;
    this.failures = 0;
    this.state = 'CLOSED';
    this.lastFailure = null;
  }
  
  async execute(fn) {
    if (this.state === 'OPEN') {
      if (Date.now() - this.lastFailure > this.resetTimeout) {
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
    this.lastFailure = Date.now();
    if (this.failures >= this.failureThreshold) {
      this.state = 'OPEN';
    }
  }
}
```

---

### 3.3 Health Check Race Condition on Startup

**Location:** `nima-memory/index.js:458-477`

```javascript
if (config?.database?.health_check_on_startup !== false) {
  setTimeout(() => {
    const health = healthCheck();
    // ...
  }, 1000);
}
```

**Issue:** `setTimeout` is unreliable for initialization timing. Gateway might not be fully ready in 1 second.

**Recommendation:**
```javascript
// Use gateway readiness hook instead
api.on("gateway_ready", async () => {
  try {
    const health = await healthCheck();
    // ...
  } catch (err) {
    log.error?.(`[nima-memory] Health check failed: ${err.message}`);
  }
});
```

---

### 3.4 Embedding API Timeout Not Handled

**Location:** `lazy_recall.py` and `embeddings.py`

**Issue:** No timeout on `voyageai.Client.embed()` calls. If Voyage API hangs, the entire recall operation hangs.

**Recommendation:**
```python
import signal

class TimeoutError(Exception):
    pass

def timeout_handler(signum, frame):
    raise TimeoutError("Embedding API timeout")

def get_embedding_with_timeout(text, timeout_seconds=10):
    signal.signal(signal.SIGALRM, timeout_handler)
    signal.alarm(timeout_seconds)
    try:
        result = get_embedding(text)
        signal.alarm(0)
        return result
    except TimeoutError:
        signal.alarm(0)
        return None
```

---

### 3.5 Missing Fallback When All Backends Fail

**Location:** `nima-recall-live/index.js:126-180`

```javascript
// Try LadybugDB backend first
if (USE_LADYBUG && existsSync(LADYBUG_DB)) {
  // ...
}

// Fallback to SQLite backend
if (!existsSync(GRAPH_DB)) {
  return null;  // No fallback beyond this!
}
```

**Issue:** If both backends fail, returns null with no indication to user. Silent data loss.

**Recommendation:**
```javascript
// Add in-memory fallback cache or return structured error
if (!result) {
  return {
    memories: [],
    error: "All recall backends failed",
    fallback: true
  };
}
```

---

## 4. Feature Gaps & Data Integrity

### 4.1 before_compaction Hook Doesn't Preserve Context

**Location:** `nima-recall-live/index.js:341-350`

```javascript
api.on("before_compaction", async (event, ctx) => {
  console.error(`[nima-recall-live] 🔄 PRE-COMPACTION HOOK FIRED`);
  return { 
    message: "Pre-compaction memory flush..."
  };
});
```

**Issue:** The hook claims to "flush" memories but doesn't actually do anything. Just returns a message.

**Recommendation:**
- Implement actual memory preservation logic
- Or remove the hook if not needed

---

### 4.2 No Database Migration Versioning

**Location:** `nima-memory/index.js:210-290` (initDatabase)

**Issue:** Schema changes are applied without version tracking. Adding a column with `ALTER TABLE ... ADD COLUMN` in try/catch could hide migration failures.

**Recommendation:**
```python
# Track migrations in a table
db.execute("""
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT DEFAULT (datetime('now'))
    )
""")

current_version = db.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]

if current_version < 1:
    # Migration 1: Add fe_score column
    db.execute("ALTER TABLE memory_nodes ADD COLUMN fe_score REAL DEFAULT 0.5")
    db.execute("INSERT INTO schema_migrations (version) VALUES (1)")

if current_version < 2:
    # Migration 2: Add indexes
    db.execute("CREATE INDEX IF NOT EXISTS idx_nodes_fe_score ON memory_nodes(fe_score)")
    db.execute("INSERT INTO schema_migrations (version) VALUES (2)")
```

---

### 4.3 No Memory Expiration / Compaction

**Issue:** Memories accumulate indefinitely. No mechanism to:
- Expire old memories
- Archive low-FE-score memories
- Compress similar memories
- Prune emotional noise

**Recommendation:**
```javascript
// Add memory lifecycle management
api.on("maintenance", async () => {
  // Archive memories older than 90 days with FE < 0.3
  // Compress memories with similar embeddings
  // Prune exact duplicates
});
```

---

### 4.4 No Coordination Between Concurrent Writers

**Issue:** Multiple messages could trigger concurrent writes to the database. SQLite has locking, but no application-level coordination for:
- Deduplication
- Ordering
- Conflict resolution

**Recommendation:**
- Implement a write queue
- Use advisory locks
- Consider migrating to a database with better concurrency support

---

### 4.5 Session State Not Persisted

**Location:** `nima-recall-live/index.js:28-30`

```javascript
const SESSION_MEMORY_IDS = new Set();
let sessionTokensUsed = 0;
let lastConversationId = null;
```

**Issue:** Session state is lost on restart. If gateway restarts:
- Token budget resets
- Memory de-duplication resets (same memories could be injected again)

**Recommendation:**
```javascript
// Persist session state to file/database
import { writeFileSync, readFileSync, existsSync } from "node:fs";

const SESSION_FILE = join(NIMA_HOME, "session_state.json");

function loadSessionState() {
  if (existsSync(SESSION_FILE)) {
    const data = JSON.parse(readFileSync(SESSION_FILE, "utf-8"));
    return {
      memoryIds: new Set(data.memoryIds || []),
      tokensUsed: data.tokensUsed || 0,
      conversationId: data.conversationId
    };
  }
  return { memoryIds: new Set(), tokensUsed: 0, conversationId: null };
}

function saveSessionState() {
  // Debounce writes
  clearTimeout(saveSessionState.timeout);
  saveSessionState.timeout = setTimeout(() => {
    writeFileSync(SESSION_FILE, JSON.stringify({
      memoryIds: [...SESSION_MEMORY_IDS],
      tokensUsed: sessionTokensUsed,
      conversationId: lastConversationId
    }));
  }, 1000);
}
```

---

## 5. Recommendations by Priority

### Immediate (Fix This Sprint)

| Priority | Issue | Effort | Impact |
|----------|-------|--------|--------|
| P0 | Replace `execFileSync` with async `execFile` | 4h | Critical - prevents DoS |
| P0 | Fix SQL injection in LadybugDB queries | 2h | Critical - security fix |
| P0 | Add memory limits to session Sets | 1h | Critical - prevents memory leak |
| P1 | Add JSON parse error handling | 1h | High - prevents crashes |
| P1 | Add transaction rollback | 2h | High - data integrity |

### Short Term (Next Sprint)

| Priority | Issue | Effort | Impact |
|----------|-------|--------|--------|
| P1 | Implement retry logic with exponential backoff | 4h | High - reliability |
| P1 | Add circuit breaker for Voyage API | 3h | High - fail fast |
| P1 | Fix temp file cleanup | 2h | Medium - resource management |
| P2 | Implement session state persistence | 4h | Medium - cross-restart consistency |
| P2 | Add database migration versioning | 3h | Medium - schema safety |

### Medium Term (Next Month)

| Issue | Effort | Impact |
|-------|--------|--------|
| Migrate synchronous file I/O to async with caching | 8h | Performance |
| Implement proper log rotation | 2h | Operations |
| Add memory lifecycle management (expiration, compaction) | 16h | Data management |
| Add schema validation for Python script output | 4h | Reliability |
| Implement write queue for concurrent operations | 8h | Concurrency |

### Long Term (Future)

| Issue | Effort | Impact |
|-------|--------|--------|
| Consider native Node.js SQLite bindings | 16h | Performance, reliability |
| Implement connection pooling | 8h | Performance |
| Add comprehensive monitoring/metrics | 8h | Observability |
| Consider migrating to PostgreSQL/LadybugDB | 40h | Scalability |

---

## 6. Recent Fix Validation

**Embedded Indexing in after_compaction Hook**

The recently added embedding indexing in `after_compaction` hook:

```javascript
api.on("after_compaction", (event, ctx) => {
  // ...
  const embeddingScript = join(MEMORY_DIR, "..", "..", "openclaw_hooks", "nima-memory", "embeddings.py");
  if (existsSync(embeddingScript)) {
    const result = execFileSync("python3", [embeddingScript, "backfill", "--batch-size", "100"], {
      timeout: 30000,
      encoding: "utf-8",
    });
  }
});
```

**Assessment:**

| Aspect | Status | Notes |
|--------|--------|-------|
| Correctness | ✅ | Logic is sound - backfills embeddings after compaction |
| Security | ⚠️ | Uses `execFileSync` (blocking - see Issue 1.1) |
| Reliability | ⚠️ | No error handling if script fails |
| Performance | ❌ | Blocks gateway for up to 30 seconds |

**Recommendations for this fix:**

1. Make async:
```javascript
api.on("after_compaction", async (event, ctx) => {
  if (existsSync(embeddingScript)) {
    execFileAsync("python3", [embeddingScript, "backfill", "--batch-size", "100"], {
      timeout: 30000
    }).catch(err => {
      log.warn?.(`[nima-memory] Embedding backfill failed: ${err.message}`);
    });
  }
});
```

2. Add existence check before backfill:
```python
# Only backfill if there are un-embedded nodes
unembedded = db.execute("SELECT COUNT(*) FROM memory_nodes WHERE embedding IS NULL").fetchone()[0]
if unembedded == 0:
    print("No un-embedded nodes found")
    return
```

3. Run in background queue instead of inline

---

## 7. Security Checklist

| Item | Status | Notes |
|------|--------|-------|
| Input validation | ⚠️ | Some validation, needs improvement |
| SQL injection prevention | ❌ | LadybugDB vulnerable |
| Command injection prevention | ✅ | Paths are not user-controlled |
| Path traversal prevention | ✅ | Uses `join()` correctly |
| Rate limiting | ❌ | Not implemented |
| Authentication/Authorization | ❌ | Not applicable (local plugin) |
| Secrets management | ⚠️ | VOYAGE_API_KEY from env (acceptable) |
| Audit logging | ❌ | No security audit logs |
| Error handling | ⚠️ | Partial, needs improvement |
| Resource cleanup | ⚠️ | Temp files, connections, need improvement |
| Dependency scanning | ❓ | Not reviewed |

---

## 8. Testing Recommendations

### Security Tests

1. **Fuzzing tests** for all input fields (message content, conversation IDs)
2. **Injection tests** for FTS5 queries (special FTS characters)
3. **Load tests** for memory limits (send 1M messages, verify no OOM)
4. **Failover tests** (kill Python processes mid-operation, verify recovery)

### Performance Tests

1. **Benchmark** message processing latency with/without hooks
2. **Memory profiling** during long sessions
3. **Database growth** tests (measure DB size after 100K memories)

### Reliability Tests

1. **Power loss simulation** (kill gateway during write, verify no corruption)
2. **API failure simulation** (mock Voyage API returning errors)
3. **Concurrent write tests** (send multiple messages simultaneously)

---

## Conclusion

The NIMA Core hook system is functionally sound but has several critical security and performance issues that should be addressed before production deployment at scale. The most pressing concerns are:

1. **Event loop blocking** - synchronous Python calls can freeze the gateway
2. **SQL injection** in LadybugDB queries
3. **Memory leak** from unbounded session state

The good news is that the architecture is solid - the three-layer memory capture, affect system integration, and lazy recall are well-designed concepts. With the security hardening and performance improvements outlined above, this system would be robust enough for production use.

**Recommended Action Order:**
1. Fix critical security issues (P0 items)
2. Add error handling and retry logic
3. Migrate to async operations
4. Add monitoring and observability
5. Implement memory lifecycle management

---

*Audit completed: 2026-02-15 21:45 EST*
*Report version: 1.0*