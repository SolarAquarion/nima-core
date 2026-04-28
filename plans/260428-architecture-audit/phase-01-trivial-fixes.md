# Phase 1 — Trivial Fixes

**Priority:** High (zero risk, cleans up noise before heavier work)
**Status:** pending
**Effort:** ~30 min

---

## Context

Three low-risk fixes from §7.2 / §7.3 that have no behavior impact:

1. `_try_merge_graph_db` fires `WARNING` for expected skip codes (`no_source_file`, `already_migrated`)
2. Stale comments in `server.py` reference `'enriched'` as canonical `extraction_status` target (it's now `'done'`)
3. Three undocumented edge cases in §7.3 need inline code comments to prevent future confusion

---

## Implementation Steps

### 1. Fix `_try_merge_graph_db` WARN noise

**File:** `nima_core/storage/unified_db.py:463`

Current:
```python
_log.warning("Auto-migration 007 skipped: %s", result.get("skipped"))
```

Change: downgrade to `debug` for `no_source_file` / `already_migrated`; keep `warning` for unexpected codes.

```python
skip_reason = result.get("skipped")
if skip_reason in ("no_source_file", "already_migrated"):
    _log.debug("Auto-migration 007 skipped (expected): %s", skip_reason)
else:
    _log.warning("Auto-migration 007 skipped (unexpected): %s", skip_reason)
```

### 2. Fix stale comments referencing `'enriched'`

**File:** `nima_core/api/server.py:2076-2077`

Current comments say:
```
`extraction_status` to 'enriched' so the background enrichment
worker's `extraction_status != 'enriched'` scan can skip this
```

Update to reference `ExtractionStatus.DONE` (`'done'`). Also fix the same stale reference at lines 1762 and 1824 in the enrichment worker comment block.

### 3. Code comments for three undocumented edge cases

**3a. Reranker shared availability cache (§7.3 Q6)**

**File:** `nima_core/cognition/reranker.py` — near `_availability_cache` class var

Add comment: two `CrossEncoderReranker` instances share the class-level Ollama-availability cache but have separate score caches (keyed by backend in cache_key). This is intentional — Ollama availability is process-global.

**3b. Writer lock race window (§7.3 Q7)**

**File:** `nima_core/storage/open.py` — near the inode-rotation logic (~line 309-336)

Add comment: brief window during stale-lock rotation where two processes could both acquire; bounded to <5 s by retry loop. Acceptable under normal operation; not safe under deliberate fork-bomb.

**3c. AGE no-auto-recovery (§7.3 Q9)**

**File:** `nima_core/federation/hub_ner_worker.py` — near `_graph_ok=False` path

Add comment: if AGE extension is removed from PG mid-flight, `_graph_ok` flips False and the worker stops writing graph edges; there is no auto-recovery — operator must reinstall AGE and restart the hub process.

---

## Todo

- [ ] Fix `_try_merge_graph_db` log level split (unified_db.py:463)
- [ ] Fix stale `'enriched'` comments in server.py (lines 1762, 1824, 2076-2077)
- [ ] Add reranker availability cache comment
- [ ] Add writer lock race window comment
- [ ] Add AGE no-auto-recovery comment
- [ ] Run test suite — confirm no regressions

---

## Success Criteria

- `grep -n "enriched" nima_core/api/server.py` returns only the OR-clause check lines (1861, 1880) and the migration function line (2094), not comment lines
- `_try_merge_graph_db` does not emit WARNING in a fresh install (no legacy `memory_graph.db`)
- All three edge-case comments are present and accurate
