# Phase 4 — Hub Observability & pg_fallback Hardening

**Priority:** Medium
**Status:** pending
**Effort:** ~1.5 h

---

## Context

### 4a. Hub fallback chain monitoring (§7.2)

`hub_endpoints.py:418-579` has a four-layer fallback chain:
1. `hub_rrf.retrieve_hub_rrf` (PG multi-signal RRF)
2. PG vector (`pg_storage.retrieve_memories_pg`)
3. PG recent (`get_recent_memories_pg`)
4. Local SQLite (`_retriever_factory()`)

Each layer logs WARN on failure but there is no structured counter, so operators
cannot see fallback rate in dashboards. A Prometheus-style counter already exists
(`metrics.record_auth_failure` uses label-based counters) — extend the pattern.

### 4b. `pg_with_sqlite_fallback` exception list (§7.3 Q8)

`nima_core/federation/pg_fallback.py:60`:
```python
if isinstance(exc, (TypeError, ValueError, AssertionError)):
    raise
```
Re-raises Python programming errors; swallows everything else.
A `psycopg2.errors.UniqueViolation` or `psycopg2.errors.ForeignKeyViolation` would
be silently swallowed and fall back to SQLite — where the insert might succeed against
a different schema, creating a silent data-integrity divergence between PG and SQLite.

### 4c. Hub fallback depth Q3 resolution (§7.3 Q3)

All four layers are intentional:
- RRF gives best recall
- PG vector is the graceful PG degradation (AGE/NER down)
- PG recent is last-resort when embeddings not yet backfilled
- Local SQLite covers total PG outage (leaf still answers)

No layer to remove. Document this in a code comment at the fallback chain entry point.

### 4d. AGE no-auto-recovery (§7.3 Q9 — documented, not fixed)

If the AGE extension is removed mid-flight, `HubNERWorker._graph_ok` flips False and
the worker stops writing edges. No auto-recovery path exists. Add a comment noting this
and the manual recovery procedure (reinstall AGE extension, restart hub).

---

## Related Files

- `nima_core/federation/hub_endpoints.py:418-579` — four-layer fallback chain
- `nima_core/federation/pg_fallback.py:41-65` — exception re-raise list
- `nima_core/federation/metrics.py` — existing Prometheus counter pattern
- `nima_core/federation/hub_ner_worker.py` — AGE `_graph_ok` flag

---

## Implementation Steps

### 1. Add `federation_retrieve_fallback_total` counter

In `nima_core/federation/metrics.py` (or wherever `record_auth_failure` lives), add:

```python
def record_retrieve_fallback(layer: str) -> None:
    """layer: 'rrf' | 'pg_vector' | 'pg_recent' | 'sqlite'"""
    _increment("federation_retrieve_fallback_total", {"layer": layer})
```

In `hub_endpoints.py` `_retrieve_pg` fallback chain, add a call at each tier drop:
- Before falling back from RRF → PG vector: `record_retrieve_fallback("rrf")`
- Before falling back from PG vector → PG recent: `record_retrieve_fallback("pg_vector")`
- Before falling back from PG recent → SQLite: `record_retrieve_fallback("pg_recent")`
- When actually serving from SQLite: `record_retrieve_fallback("sqlite")`

Return `federation_status` field in response body already present — verify it's set
correctly at each tier (`"hub-rrf"`, `"pg-vector"`, `"pg-recent"`, `"sqlite-fallback"`).

### 2. Harden `pg_with_sqlite_fallback` exception list

**File:** `nima_core/federation/pg_fallback.py:60`

Add `psycopg2.errors.Error` (base class for all psycopg2 DB errors) to the re-raise
tuple so data-integrity errors are not silently degraded:

```python
try:
    import psycopg2
    _PSYCOPG2_ERROR = psycopg2.Error
except ImportError:
    _PSYCOPG2_ERROR = None   # psycopg2 not installed — hub-only code path

# In the except block:
reraise_types = (TypeError, ValueError, AssertionError)
if _PSYCOPG2_ERROR is not None:
    reraise_types = reraise_types + (_PSYCOPG2_ERROR,)
if isinstance(exc, reraise_types):
    raise
```

**Important:** This changes behavior — previously a `psycopg2.errors.UniqueViolation`
would silently fall back to SQLite. After this change, it will propagate. Verify that
`/federation/ingest` handles the raised error gracefully (HTTP 409 or 500).

### 3. Add four-layer chain comment

**File:** `hub_endpoints.py` — at the top of `_retrieve_pg` or `retrieve`

Add comment explaining the four-layer intent (Q3 resolution): RRF → PG vector → PG recent → SQLite are all intentional; no layer is redundant.

### 4. Add AGE no-auto-recovery comment

**File:** `nima_core/federation/hub_ner_worker.py` — near `_graph_ok=False` path

See Phase 1 step 3c (may already be done).

---

## Todo

- [ ] Check `metrics.py` for existing counter API pattern
- [ ] Add `record_retrieve_fallback(layer)` to metrics
- [ ] Wire fallback counter at each tier in `hub_endpoints.py`
- [ ] Harden `pg_with_sqlite_fallback` with psycopg2.Error re-raise
- [ ] Verify `/federation/ingest` handles psycopg2.Error gracefully
- [ ] Add four-layer intent comment at fallback chain entry
- [ ] Add AGE no-auto-recovery comment (if Phase 1 not done yet)
- [ ] Run full test suite

---

## Success Criteria

- `record_retrieve_fallback` is called at all four tier drops
- A psycopg2 `UniqueViolation` from a hub ingest no longer silently falls back to SQLite
- `GET /metrics` (or equivalent scrape) includes `federation_retrieve_fallback_total`
- Four-layer intent is documented in code
