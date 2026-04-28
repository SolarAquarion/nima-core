# Phase 5 — Thalamic Cache Per-Namespace Invalidation

**Priority:** Low-Medium (optimization; correctness not affected, only cache efficiency)
**Status:** pending
**Effort:** ~2.5 h

---

## Context (§7.3 Q10)

`RRFRetriever._thalamic_cache_invalidated_at` is a single `float` timestamp.
Any write to nima.db via `_store_turn` calls `invalidate_thalamic_cache()` which
bumps this one timestamp, flushing ALL cached spatial pre-filter results across ALL
namespaces.

On a single-tenant install this is fine. On a multi-tenant API (multiple users writing
concurrently), one user's write evicts every other user's thalamic cache entries even
though their namespace wasn't touched. Under high QPS this degrades to near-zero cache
hit rate.

Fix: key the invalidation timestamp by namespace so a write to namespace `alice` only
invalidates cache entries that include `alice` in their namespace set.

---

## Related Files

- `nima_core/cognition/rrf_retriever.py:501-510` — `invalidate_thalamic_cache()`
- `nima_core/cognition/rrf_retriever.py:1219-1251` — `_thalamic_cache` + TTL logic
- `nima_core/cognition/rrf_retriever.py:1710-1846` — `_thalamic_route` (reads cache)
- `nima_core/api/server.py:1535-1539` — call site: `retriever.invalidate_thalamic_cache()`

---

## Current Implementation (summarized)

```python
# rrf_retriever.py
_thalamic_cache_invalidated_at: float = 0.0  # class-level or instance-level

def invalidate_thalamic_cache(self) -> None:
    self._thalamic_cache_invalidated_at = time.monotonic()

# _thalamic_route uses:
cached_ts, cached_ids = self._thalamic_cache.get(cache_key, (0.0, set()))
if cached_ts < self._thalamic_cache_invalidated_at:
    # stale — recompute
```

Cache key is `(query, sorted_namespaces_tuple)`.

---

## Implementation Steps

### 1. Change invalidation store to per-namespace dict

```python
# Replace:
_thalamic_cache_invalidated_at: float = 0.0

# With:
_thalamic_ns_invalidated_at: dict[str, float] = {}   # namespace → monotonic ts
_thalamic_global_invalidated_at: float = 0.0          # for NAMESPACE_ADMIN_ALL writes
```

### 2. Update `invalidate_thalamic_cache` signature

```python
def invalidate_thalamic_cache(self, namespace: str | None = None) -> None:
    ts = time.monotonic()
    if namespace is None:
        # Admin write or unknown namespace — invalidate globally
        self._thalamic_global_invalidated_at = ts
    else:
        self._thalamic_ns_invalidated_at[namespace] = ts
```

### 3. Update staleness check in `_thalamic_route`

Cache key already includes sorted namespaces tuple. On lookup:

```python
cached_ts, cached_ids = self._thalamic_cache.get(cache_key, (0.0, set()))
# Entry is stale if:
# - global invalidation happened after entry was cached, OR
# - any namespace in the key was invalidated after entry was cached
namespaces_in_key = set(cache_key[1])  # cache_key = (query, ns_tuple)
ns_stale = any(
    self._thalamic_ns_invalidated_at.get(ns, 0.0) > cached_ts
    for ns in namespaces_in_key
)
if cached_ts < self._thalamic_global_invalidated_at or ns_stale:
    # recompute
```

### 4. Update call site in `server.py`

`api/server.py:1535-1539` calls `retriever.invalidate_thalamic_cache()` after
`_store_turn`. Pass the namespace of the written memory:

```python
retriever.invalidate_thalamic_cache(namespace=memory_namespace)
```

Where `memory_namespace` is already available in `_store_turn` context.

### 5. Bound `_thalamic_ns_invalidated_at` size

Add eviction: cap at 1000 entries (unlikely limit in practice but prevents unbounded
growth in a long-running process with many one-off namespaces):

```python
if len(self._thalamic_ns_invalidated_at) > 1000:
    # Evict oldest half by value
    sorted_ns = sorted(self._thalamic_ns_invalidated_at, key=self._thalamic_ns_invalidated_at.get)
    for ns in sorted_ns[:500]:
        del self._thalamic_ns_invalidated_at[ns]
    # Also bump global to be safe — evicted entries can no longer be checked
    self._thalamic_global_invalidated_at = time.monotonic()
```

---

## Todo

- [ ] Read `rrf_retriever.py:495-520` and `1210-1260` in full before editing
- [ ] Replace `_thalamic_cache_invalidated_at` float with per-namespace dict + global
- [ ] Update `invalidate_thalamic_cache` to accept optional `namespace`
- [ ] Update staleness check in `_thalamic_route`
- [ ] Update `server.py:1535-1539` call site to pass namespace
- [ ] Add size bound on `_thalamic_ns_invalidated_at`
- [ ] Run full test suite — confirm retrieval correctness
- [ ] Manual smoke: two namespaces, write to one, verify other's cache survives

---

## Risks

- Cache key is `(query, sorted_namespaces_tuple)` — a single request can span multiple
  namespaces (group retrieval). The staleness check must test ALL namespaces in the key,
  not just one. The implementation above does this correctly.
- Thread safety: `_thalamic_ns_invalidated_at` is a plain dict. Under the current
  `ThreadPoolExecutor` concurrency model, concurrent dict mutations are safe in CPython
  (GIL), but consider a `threading.Lock` if this ever moves off CPython.

---

## Success Criteria

- Write to namespace `alice` does not evict `bob`'s thalamic cache entries
- Cache hit rate under multi-namespace load improves (manual verification with two test namespaces)
- Full test suite passes
- `_thalamic_ns_invalidated_at` dict never exceeds 1001 entries in a long-running process
