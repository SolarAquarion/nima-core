# Phase 3 — extraction_status Normalization

**Priority:** Medium
**Status:** pending
**Effort:** ~1.5 h

---

## Context

Two terminal values exist for `extraction_status` (§7.2):
- `'done'` — current canonical value (`ExtractionStatus.DONE`)
- `'enriched'` — written by older code; still accepted as terminal by enrichment scan

The enrichment worker scan at `api/server.py:1861` checks:
```python
extraction_status NOT IN ('done', 'enriched')
```
And the post-dispatch guard at line 1880 also accepts both.

New writes (line 2094) correctly use `ExtractionStatus.DONE`. The OR clause is
maintenance debt that can be removed after a one-time migration.

---

## Related Files

- `nima_core/storage/status_constants.py` — `ExtractionStatus`, `NERStatus`
- `nima_core/api/server.py:1861,1880,2076-2077,2094` — scan + dispatch + comments
- `nima_core/storage/migrations/` — add `009_normalize_extraction_status.py`
- `nima_core/storage/migrations/nima_runner.py` — numbered runner

---

## Implementation Steps

### 1. Write migration `009_normalize_extraction_status.py`

```python
"""009 — Normalize extraction_status 'enriched' → 'done'."""

def migrate(nima_db_path: str, dry_run: bool = False) -> dict:
    import sqlite3
    from nima_core.storage.open import open_nima_db

    with open_nima_db(nima_db_path) as conn:
        cur = conn.execute(
            "SELECT COUNT(*) FROM memory_nodes WHERE extraction_status = 'enriched'"
        )
        count = cur.fetchone()[0]
        if dry_run:
            return {"migrated": 0, "would_migrate": count}
        conn.execute(
            "UPDATE memory_nodes SET extraction_status = 'done' "
            "WHERE extraction_status = 'enriched'"
        )
        conn.commit()
    return {"migrated": count}
```

### 2. Simplify enrichment scan (`api/server.py:1861`)

Before:
```python
f"         OR extraction_status NOT IN ('{ExtractionStatus.DONE}', 'enriched')) "
```

After:
```python
f"         OR extraction_status != '{ExtractionStatus.DONE}') "
```

### 3. Simplify post-dispatch guard (`api/server.py:1880`)

Before:
```python
if ext_status is None or ext_status not in (ExtractionStatus.DONE, "enriched"):
```

After:
```python
if ext_status is None or ext_status != ExtractionStatus.DONE:
```

### 4. Fix stale comments in server.py

Lines 1762, 1824, 2076-2077 still reference `'enriched'` as the target value — update
all to `ExtractionStatus.DONE` / `'done'`. (Overlaps with Phase 1 step 2; do here if
Phase 1 hasn't run yet.)

### 5. Update `status_constants.py` docstring

Docstring currently reads:
```
extraction_status lifecycle:  pending → in_progress → done | error
```
That's correct — just verify `'enriched'` doesn't appear as an accepted value in the
docstring or class body.

---

## Todo

- [ ] Write `009_normalize_extraction_status.py`
- [ ] Dry-run migration against local nima.db — confirm count
- [ ] Apply migration
- [ ] Simplify enrichment scan OR clause (server.py:1861)
- [ ] Simplify post-dispatch guard (server.py:1880)
- [ ] Fix remaining `'enriched'` comments (server.py:1762, 1824, 2076-2077)
- [ ] Run full test suite — confirm no regressions

---

## Success Criteria

- `SELECT COUNT(*) FROM memory_nodes WHERE extraction_status = 'enriched'` → 0
- `grep "enriched" nima_core/api/server.py` → 0 results (no code or comments)
- `grep "enriched" nima_core/storage/status_constants.py` → 0 results
- Enrichment worker scan uses single `!=` check
- Full test suite passes
