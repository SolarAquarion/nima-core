# PR #40 Review Issues - Fixes Needed

## ✅ COMPLETED
1. **migrate_to_ladybug.py implementation** - Replaced skeleton with actual Cypher CREATE statements

## 🔧 CRITICAL FIXES NEEDED

### 1. Resource Leaks (Medium Priority)
**File:** `health_check.py` line 42  
**Issue:** `sqlite3.connect` not wrapped in context manager - connection leaks on exception  
**Fix:** Replace `db = sqlite3.connect(...)` with `with sqlite3.connect(...) as db:`

**File:** `migrate_to_ladybug.py` line 82-103  
**Issue:** `get_sqlite_stats` function doesn't close connection on error  
**Fix:** Wrap in `with sqlite3.connect(...) as db:` or add try/finally

### 2. Broken Fallback Logic (High Priority)
**File:** `nima-recall-live/index.js` line 152-173  
**Issue:** After renaming files, fallback paths still reference old names  
**Current:**
```javascript
const fallbackPath = join(..., "lazy_recall_v2.py");  // ❌ Wrong - file renamed!
const legacyPath = join(..., "lazy_recall.py");       // ❌ Wrong - now canonical!
```
**Fix:**
```javascript
const fallbackPath = join(..., "lazy_recall_legacy_v2.py");  // ✅ Correct
const legacyPath = join(..., "lazy_recall_legacy_v1.py");    // ✅ Correct

const isV3 = actualPath.endsWith("lazy_recall.py") || actualPath.includes("v3");  // Treat canonical as v3+
```

### 3. Hardcoded Paths (Medium Priority)
**File:** `index.js` line 179, 270, 320, etc.  
**Issue:** Hardcoded `~/.nima/memory/graph.sqlite` instead of using config  
**Fix:** Read from plugin config `database.path` or use `GRAPH_DB` constant consistently

### 4. Duplicate Code (Low Priority)
**File:** `index.js` line 71-177  
**Issue:** `calculateFEScore` and `calculateFEScoreWithConfig` are nearly identical  
**Fix:** Make `calculateFEScore` call `calculateFEScoreWithConfig` with default config

### 5. Bare Exception Handlers (Medium Priority)
**File:** `lazy_recall_legacy_v1.py` line 421-425  
**Issue:** `except:` catches all exceptions including KeyboardInterrupt  
**Fix:** `except json.JSONDecodeError:` instead

**File:** `lazy_recall.py` line 208-239, 425-429  
**Same issue** - replace bare `except:` with specific exception types

### 6. Unused Config Variables (High Priority - Functional Bug!)
**File:** `index.js` line 849-873  
**Issue:** Config objects `contentLimits` and `noiseConfig` are built but NEVER USED  
**Fix:** Pass these to `createMemoryRecord`, `summarize`, `isLowQualityMemory` and actually use them instead of hardcoded constants

## 📝 DOCUMENTATION ISSUES

### 1. MIGRATION.md Table Formatting
**Line 314-319** - Table row has 3 cells instead of 4 (missing "Improvement" column)

### 2. Retry Logic Ambiguity
**Line 106-115** - Says "3 retries" but lists 4 attempts (initial + 3). Clarify wording.

### 3. RECALL_VERSIONS.md False Claims
**Line 7-15** - Claims "configurable via environment variables" but only `VOYAGE_API_KEY` is actually used. Either implement env vars for `TIME_WINDOW_DAYS`, `RECENCY_BOOST`, etc. or remove the claim.

## 🔒 SECURITY NOTE (Out of Audit Scope)
**File:** `lazy_recall.py`  
**Issue:** No session isolation - memories from all sessions can leak to any session  
**Status:** Not a risk for David's single-user setup, but should be noted for multi-user deployments  
**Fix (future):** Add `--session-key` argument and filter SQL queries by `session_key`

## ⏭️ NEXT STEPS
1. Fix critical issues (#2, #6) - these break functionality
2. Fix resource leaks (#1) - prevents crashes under load  
3. Fix bare exceptions (#5) - improves error handling
4. Fix documentation (#1, #2, #3 above) - prevents confusion
5. Consider hardcoded paths (#3) and duplicate code (#4) as cleanup

---
**Status:** Ready for fixes. Most are quick edits (5-10 lines each).
