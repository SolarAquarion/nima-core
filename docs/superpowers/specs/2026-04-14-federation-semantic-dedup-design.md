# Federation Semantic Near-Dedup — Design

**Date:** 2026-04-14
**Status:** Approved, ready for implementation plan
**Scope:** NIMA federation hub `/retrieve` read path only

## Problem

The hub `/federation/retrieve` endpoint runs RRF fusion over the aggregated
`memory_nodes` table. Today it only has the SQL-level `INSERT OR IGNORE` hash
dedup from PR2b. When the same real-world event is captured on multiple leaves
(phone + laptop, or slightly reworded transcripts of the same meeting), the
top-K contains near-duplicates that crowd out diverse hits and obscure
federation's core value prop: "one memory, seen everywhere."

## Goal

Collapse near-duplicate results in `/retrieve` responses so cross-device
captures of the same memory surface once, with duplicate provenance attached
to the winning row. Read-path only. No schema changes. No ingest-time logic.
No background jobs.

## Non-Goals (YAGNI)

- Ingest-time dedup on `/federation/ingest`.
- Background cluster job / `is_ghost` marking / cluster_id column.
- Shingling / MinHash fallback for rows without embeddings.
- UI-visible "merge memories" action.
- Cross-namespace dedup (tenant boundary stays absolute).
- Multi-hub dedup.

## Architecture

One new pure-function module (`nima_core/federation/dedup.py`), one call site
(`hub_endpoints.retrieve()`), two optional fields on `RetrieveResult`, three
env vars for config, three new metric counters.

### Components

**`nima_core/federation/dedup.py`** — pure function, no I/O:

```python
collapse_near_duplicates(
    results: list[RetrieveResult],
    embeddings: dict[int, bytes | None],   # id -> raw embedding blob
    threshold: float,
) -> list[RetrieveResult]
```

Iterates results in rank order. For each row, compares its embedding against
embeddings of already-accepted winners. If cosine ≥ threshold against any
winner, merge into that winner by bumping `duplicate_count` and appending the
row's `origin_node` to `duplicate_origins`. Otherwise, accept as a new winner.
Rows with `None` / malformed embedding are always accepted (fail-open).
O(N²) over the window — fine for N ≤ 40.

**`RetrieveResult` schema additions** — two optional fields with defaults so
existing clients aren't broken:

- `duplicate_count: int = 1`
- `duplicate_origins: list[str] = []` (winner's own origin is NOT included;
  only the merged rows' origins, so an un-collapsed result has `[]`)

**`hub_endpoints.retrieve()` changes:**

1. Read three env vars per request through `nima_core.config` accessors
   (`NIMA_FEDERATION_DEDUP_ENABLED`, `_COSINE_THRESHOLD`,
   `_WINDOW_MULTIPLIER`). Dynamic reads let tests monkeypatch the
   config and let operators flip the kill switch without restarting
   every hub worker.
2. If dedup is enabled, the retriever is called with
   `fetch_k = min(top_k * window_multiplier, 100)`.
3. Hydration SELECT gains one column: `embedding`. Still one round trip.
4. Hydrated rows + embedding map are passed to `collapse_near_duplicates`.
5. Collapsed list is trimmed to the clamped `top_k` and returned.
6. The existing `RetrieveTimer` wraps both the retriever call and
   the post-retrieve dedup block so `federation_retrieve_latency_ms`
   captures total `/retrieve` latency — a regression in the dedup
   hot path must show up in the same metric operators already watch.

**`nima_core/config.py` additions:**

- `NIMA_FEDERATION_DEDUP_ENABLED` (bool, default `True`)
- `NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD` (float, default `0.92`)
- `NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER` (int, default `2`)

## Data Flow

```text
client /retrieve {query, top_k=10}
  → JWT verify + namespace derive               (unchanged)
  → fetch_k = min(top_k * 2, 100) = 20          (new)
  → retriever.retrieve(..., top_k=fetch_k) → ranked[20]
  → hydrate ids → rows incl. embedding column   (new column)
  → collapse_near_duplicates(rows, emb, 0.92)   (new)
  → collapsed[:top_k]                            (new trim)
  → return
```

No extra DB round trips. One extra column in the existing hydration SELECT.

## Error Handling

- **Dedup disabled** → skip expansion + collapse, `fetch_k = top_k`. Behaves
  exactly like today.
- **Missing embedding on a row** → fail-open, row passes through as its own
  winner. Bumps `federation_dedup_missing_embedding_total`.
- **Malformed embedding blob** (wrong length, unpack error) → caught per-row,
  treated as missing embedding. Does not fail the request.
- **Collapse function raises** → the whole dedup block is wrapped in
  `try/except`. On failure, log warning, bump
  `federation_dedup_exceptions_total`, return the un-collapsed list trimmed
  to `top_k`. Retrieval never fails because dedup failed.
- **Degraded path** (`hub-degraded` fallback when retriever itself raises) →
  dedup is skipped. The degraded slice is already minimal and does not merit
  extra work.

## Metrics

Three new counters in `nima_core/federation/metrics.py`, surfaced via
`/federation/metrics`:

- `federation_dedup_collapsed_total` — rows merged away (i.e., losers)
- `federation_dedup_missing_embedding_total` — rows that couldn't be compared
- `federation_dedup_exceptions_total` — soft failures

No new histogram — dedup adds a few ms and is already captured by the
existing `federation_retrieve_latency_ms` ring buffer.

## Testing

### `tests/federation/test_dedup.py` (new)

Pure-function tests, no fixtures needed:

1. Empty / single result returned unchanged, `duplicate_count=1`.
2. Two identical embeddings collapse to one, `duplicate_count=2`, and
   the merged row's `origin_node` appears in `duplicate_origins` (the
   winner's own origin is excluded — see schema note above).
3. Two dissimilar embeddings both kept.
4. Threshold boundary — cosine 0.93 with threshold 0.92 collapses; cosine
   0.91 does not.
5. Missing embedding row passes through as its own winner (fail-open).
6. Malformed embedding blob treated as missing, no exception raised.
7. Three-way near-dup cluster (A, B near A, C near A and B) → one winner,
   `duplicate_count=3`, `duplicate_origins` lists the two merged rows'
   origins (B and C), not the winner's.
8. Rank preservation — winners retain the order they first appeared.

### `tests/federation/test_hub_endpoints.py` (extended)

Integration tests using existing hub fixtures:

9. End-to-end `/retrieve`: seed two memories with identical embeddings but
   different `origin_node`; request `top_k=5`; assert response has one
   result with `duplicate_count=2`.
10. Window expansion: seed 20 near-dup pairs; with `top_k=5` and
    `window_multiplier=2`, assert exactly 5 results returned.
11. Disabled via env: monkeypatch `NIMA_FEDERATION_DEDUP_ENABLED=false`,
    assert no merging and schema defaults preserved
    (`duplicate_count=1`, `duplicate_origins=[]`).
12. Dedup exception resilience: monkeypatch the collapse function to raise,
    assert `/retrieve` still returns 200 with ranked un-collapsed results.

## Rollout

Ships in one PR. Enabled by default — the fail-open behavior and try/except
wrap mean any misbehavior degrades to current behavior instead of breaking
retrieval. If an operator sees anomalies, `NIMA_FEDERATION_DEDUP_ENABLED=0`
is the kill switch and takes effect on the next process restart.

No migration, no data backfill, no schema change.
