# NIMA Core Error Handling

**Author:** NIMA Core Team  
**Date:** 2026-02-16  
**Audit Reference:** `docs/NIMA_HOOKS_CODE_REVIEW.md`

---

## Overview

This document describes the error handling patterns implemented in NIMA Core hooks following the code review audit of 2026-02-15. Four critical issues were identified and fixed:

1. **Silent Failures** - Errors were logged but not propagated
2. **No Transaction Rollback** - Partial writes could corrupt state
3. **No Retry Logic** - Transient failures caused permanent data loss
4. **Missing JSON Parse Handling** - Invalid output crashed hooks

---

## Issue #1: Silent Failures

### Problem

Many try/catch blocks logged errors but didn't propagate them:

```javascript
// BEFORE: Silent failure
try {
  await someOperation();
} catch (err) {
  log.error(`Failed: ${err}`);  // ERROR SWALLOWED
}
```

**Impact:** Data loss went unnoticed, partial state persisted, debugging was impossible.

### Solution

All error handlers now propagate errors with full context:

```javascript
// AFTER: Error propagation
try {
  await someOperation();
} catch (err) {
  log.error(`Failed: ${err}`);
  throw wrapError(err, 'someOperation', { context: 'relevant data' });
}
```

### Files Changed

- `openclaw_hooks/nima-memory/index.js` - `storeMemory()`, `initDatabase()`, `healthCheck()`
- `openclaw_hooks/nima-affect/index.js` - All hook handlers
- `openclaw_hooks/nima-recall-live/index.js` - `quickRecall()`

---

## Issue #2: Transaction Rollback

### Problem

SQLite writes could partially succeed, leaving corrupt state:

```javascript
// BEFORE: No transaction boundary
db.execute("INSERT INTO nodes VALUES (1, ...)");
db.execute("INSERT INTO nodes VALUES (2, ...)");  // Fails here
db.execute("INSERT INTO nodes VALUES (3, ...)");
// Result: Node 1 committed, nodes 2-3 lost, state inconsistent
```

### Solution

All database operations now use explicit transactions with rollback:

```python
# AFTER: Atomic transaction
db.execute("BEGIN TRANSACTION")
try:
    db.execute("INSERT INTO nodes VALUES (1, ...)")
    db.execute("INSERT INTO nodes VALUES (2, ...)")
    db.execute("INSERT INTO nodes VALUES (3, ...)")
    db.commit()
except Exception as e:
    db.rollback()  # Undo all changes
    raise
```

### Files Changed

- `openclaw_hooks/nima-memory/ladybug_store.py` - Added cleanup on failure
- `openclaw_hooks/nima-memory/embeddings.py` - Added explicit transactions
- `openclaw_hooks/nima-recall-live/lazy_recall.py` - Added connection cleanup

---

## Issue #3: Retry Logic

### Problem

Transient failures (network timeouts, rate limits, database locks) caused permanent data loss:

```javascript
// BEFORE: Single attempt
const result = await voyageAPI.embed(text);  // Timeout = lost forever
```

### Solution

Added retry with exponential backoff for all external calls:

```javascript
// AFTER: Retry with backoff
const result = await retryWithBackoff(
  async () => voyageAPI.embed(text),
  {
    maxRetries: 3,
    baseDelayMs: 1000,
    maxDelayMs: 10000,
    shouldRetry: isTransientError,
    onRetry: (attempt, err, delay) => {
      log.warn(`Attempt ${attempt} failed, retrying in ${delay}ms: ${err.message}`);
    }
  }
);
```

### Transient Error Detection

The following errors are considered transient and will be retried:

| Error Type | Pattern |
|------------|---------|
| Network | `ETIMEDOUT`, `ECONNRESET`, `ECONNREFUSED` |
| Database | `sqlite_busy`, `database is locked` |
| Rate Limit | HTTP 429, "rate limit exceeded" |
| Service | HTTP 500, 502, 503, 504 |

### Files Changed

- `openclaw_hooks/shared/error-handling.js` - New utility module
- `openclaw_hooks/nima-memory/index.js` - `storeMemory()`, `initDatabase()`
- `openclaw_hooks/nima-memory/embeddings.py` - `backfill()`

---

## Issue #4: JSON Parse Error Handling

### Problem

Python script output was parsed without validation:

```javascript
// BEFORE: Crashes on invalid JSON
const result = JSON.parse(stdout);  // Error if Python prints warning
```

### Solution

All JSON parsing now uses safe parsing with validation:

```javascript
// AFTER: Safe parsing with validation
const result = safeJsonParse(stdout, {
  context: 'Python script output',
  validator: (obj) => obj && typeof obj === 'object' && 'ok' in obj,
  defaultValue: { ok: false, error: 'Invalid JSON' }
});
```

### Files Changed

- `openclaw_hooks/shared/error-handling.js` - `safeJsonParse()` utility
- `openclaw_hooks/nima-memory/index.js` - `healthCheck()`, `storeMemory()`
- `openclaw_hooks/nima-recall-live/lazy_recall.py` - `parse_affect_json()`

---

## Shared Utilities

A new shared utilities module was created at `openclaw_hooks/shared/error-handling.js`:

### Functions

| Function | Description |
|----------|-------------|
| `sleep(ms)` | Promise-based sleep |
| `isTransientError(err)` | Detect retryable errors |
| `retryWithBackoff(fn, options)` | Async retry with exponential backoff |
| `retrySync(fn, options)` | Sync retry for `execFileSync` |
| `safeJsonParse(str, options)` | JSON parsing with validation |
| `validateStructure(obj, required, types)` | Object structure validation |
| `wrapError(err, context, metadata)` | Wrap errors with context |
| `createCircuitBreaker(options)` | Prevent cascade failures |

### Usage Example

```javascript
import { 
  retryWithBackoff, 
  safeJsonParse, 
  wrapError, 
  createCircuitBreaker 
} from '../shared/error-handling.js';

// Circuit breaker for external service
const apiBreaker = createCircuitBreaker({ failureThreshold: 5 });

async function callExternalAPI() {
  return apiBreaker.execute(async () => {
    return retryWithBackoff(
      async () => {
        const response = await fetch('https://api.example.com/data');
        const text = await response.text();
        return safeJsonParse(text, {
          context: 'External API',
          validator: obj => obj.success === true
        });
      },
      { maxRetries: 3 }
    );
  });
}
```

---

## Emergency Backup System

When primary storage fails, memories are backed up to prevent data loss:

```
~/.nima/memory/emergency_backups/
├── backup_1708070400_a1b2c3d4.json
├── backup_1708070500_e5f6g7h8.json
└── ...
```

### Recovery

Run the recovery script to replay failed writes:

```bash
python3 scripts/recover_backups.py
```

The script will:
1. Read all backup files
2. Attempt to write each to the database
3. Move successful backups to `recovered/`
4. Report any permanent failures

---

## Testing

Run the error handling test suite:

```bash
cd ~/.openclaw/workspace/nima-core
python3 -m pytest tests/test_error_handling.py -v
```

### Test Coverage

| Test Class | Description |
|------------|-------------|
| `TestSilentFailures` | Errors propagated correctly |
| `TestTransactionRollback` | Atomicity of database writes |
| `TestRetryLogic` | Backoff and retry behavior |
| `TestJsonParseErrors` | Safe JSON parsing |
| `TestConnectionManagement` | Connection lifecycle |
| `TestEmergencyBackup` | Backup creation on failure |

---

## Monitoring

### Log Patterns

Watch for these log patterns to detect error handling in action:

```
# Retry in progress
[nima-memory] SQLite write attempt 1 failed, retrying in 1000ms: database is locked

# Emergency backup created
[nima-memory] ⚠️ EMERGENCY BACKUP saved: ~/.nima/memory/emergency_backups/backup_xxx.json

# Circuit breaker tripped
[CircuitBreaker:store-memory] OPEN - too many failures (5)
```

### Metrics to Track

1. **Retry count** - High count indicates systemic issues
2. **Backup file count** - Non-zero indicates storage problems
3. **Circuit breaker state** - OPEN state requires investigation

---

## Configuration

Error handling behavior can be tuned via hook config:

```json
{
  "plugins": {
    "nima-memory": {
      "retry": {
        "maxRetries": 3,
        "baseDelayMs": 1000,
        "maxDelayMs": 10000
      },
      "circuitBreaker": {
        "failureThreshold": 5,
        "resetTimeoutMs": 60000
      }
    }
  }
}
```

---

## Summary

| Issue | Fix | Status |
|-------|-----|--------|
| Silent Failures | `wrapError()` + propagation | ✅ Fixed |
| No Rollback | `BEGIN/COMMIT/ROLLBACK` | ✅ Fixed |
| No Retry | `retryWithBackoff()` | ✅ Fixed |
| JSON Parse | `safeJsonParse()` | ✅ Fixed |

All changes are backward compatible. Existing configurations will use sensible defaults.
