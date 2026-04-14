# Federation Temporal Narrative — Design

**Date:** 2026-04-14
**Status:** Approved, ready for implementation plan
**Scope:** NIMA federation hub, new `/federation/narrative` endpoint

## Problem

The hub aggregates memories across leaves but has no way to tell a user
"here's what happened this week, across all your devices." The existing
single-node `TemporalNarrativeSynthesizer` at
`nima_core/dream/temporal_narrative.py` already weaves a list of memory
dicts into a `NarrativeArc` with arc detection, dominant emotion, and an
LLM-generated (or fallback) key insight — but nothing on the federation
read path invokes it over aggregated rows.

## Goal

Ship a pull-based `POST /federation/narrative` endpoint that feeds the
caller's JWT-derived namespace slice (optionally RRF-ranked by query,
always time-windowed) into the existing synthesizer and returns a
narrative arc with per-leaf provenance. No schema changes, no scheduler,
no cache.

## Non-Goals (YAGNI)

- Caching / background bake / `federation_narratives` table.
- Per-row `emotion` / `domains` on `memory_nodes` — federation rows
  pass empty lists and rely on the synthesizer's keyword-based arc
  detection.
- Topic override parameter.
- Pre-clustering memories before synthesis.
- Dream pipeline on federation aggregate.
- Precognition on federation aggregate.
- Multi-hub narrative fusion.

## Architecture

One new FastAPI endpoint on the existing
`nima_core/federation/hub_endpoints.py` router. Handler authenticates
via `verify_federation_jwt`, derives namespaces from JWT claims (same
fail-closed pattern as `/retrieve`), pulls a window-scoped memory slice,
hands the dicts to `TemporalNarrativeSynthesizer.synthesize()`, shapes
the result, returns it.

No new module — the federation-specific logic lives in the endpoint
handler. The synthesizer is reused unchanged.

## Components

### Pydantic models (added to `hub_endpoints.py`)

```python
class NarrativeRequest(BaseModel):
    window_days: int = 7       # clamped to [1, 90] at runtime
    query: str = ""            # empty → recency slice, non-empty → RRF slice

class NarrativeBeatResponse(BaseModel):
    memory_id: int
    timestamp: str             # ISO-8601
    summary: str
    origin_node: Optional[str] = None
    emotion: Optional[str] = None

class NarrativeResponse(BaseModel):
    arc_type: str
    duration_days: int
    dominant_emotion: str
    key_insight: str
    lobe_signature: str
    beats: List[NarrativeBeatResponse]
    beats_by_origin: Dict[str, int]
    federation_status: str     # "hub" | "hub-degraded" | "insufficient_data"
```

### Endpoint handler

```
@router.post("/narrative", response_model=NarrativeResponse)
def narrative(
    req: NarrativeRequest,
    claims: dict = Depends(verify_federation_jwt),
) -> NarrativeResponse:
```

1. Validate JWT claim shape (`user_id` string, `groups` list of strings)
   — 403 on malformed, same pattern as `/retrieve` and `/pull`.
2. Derive `namespaces = {user_id} | set(groups)`, drop empties. If
   empty, return `insufficient_data` response.
3. Clamp `window_days` to `[1, 90]`. Compute
   `since_ts = now - window_days * 86400`.
4. Memory selection:
   - **`req.query == ""`**: recency slice.
     ```sql
     SELECT id, text, created_at, origin_node
     FROM memory_nodes
     WHERE namespace IN (…)
       AND is_ghost = 0
       AND created_at >= ?
     ORDER BY created_at DESC
     LIMIT 500
     ```
   - **`req.query != ""`**: RRF slice. Call `_retriever_factory()` with
     `top_k=100` and `namespaces=…`. Hydrate returned ids. Filter
     client-side to `created_at >= since_ts`. On retriever exception,
     fall back to the recency slice and continue with
     `federation_status="hub"` (see Error Handling).
5. Build `memories` list of dicts:
   `{"id": ..., "text": ..., "created_at": ..., "domains": [], "dominant_emotion": None}`.
   Federation rows don't carry per-row emotion or domains — the
   synthesizer degrades gracefully to text-keyword arc detection.
6. Compute `beats_by_origin` as
   `Counter(origin_node or "<local>" for row in rows)`.
7. Call `TemporalNarrativeSynthesizer().synthesize(memories)`. Wrap in
   `try/except`. On failure, return `hub-degraded` response with empty
   beats and `key_insight="Narrative synthesis temporarily unavailable."`.
8. Shape the `NarrativeArc` into `NarrativeResponse`. If the arc type
   came back as `"insufficient_data"`, set `federation_status` to
   `"insufficient_data"`; otherwise `"hub"`.

## Data Flow

```
client /federation/narrative {window_days: 7, query: ""}
  → JWT verify + namespace derive       (shared with /retrieve)
  → clamp window_days to [1, 90]
  → since_ts = now - window_days * 86400
  → memory selection:
       query == ""   → recency SQL, LIMIT 500
       query != ""   → RRF retriever top_k=100, filter by since_ts
  → hydrate rows (id, text, created_at, origin_node)
  → beats_by_origin = Counter(origin_node or "<local>")
  → memories = [{id, text, created_at, domains: [], dominant_emotion: None}, ...]
  → synthesize(memories)
  → NarrativeArc → NarrativeResponse
  → return
```

One DB hit for the recency path. Two hits for the query path (retriever
SQL + hydration). No extra round trips beyond what `/retrieve` already
does.

## Error Handling

- **Empty namespace set** after derivation → return
  `NarrativeResponse(..., beats=[], beats_by_origin={}, federation_status="insufficient_data")`.
- **No memories in window** → synthesizer's `_empty_arc()` runs
  naturally; return it with `federation_status="insufficient_data"`.
- **Retriever raises** (query path only) → log warning, fall back to
  the recency slice, still return a live arc with status `"hub"`.
- **Synthesizer raises** (ollama down, malformed input) → catch, log,
  bump `federation_narrative_requests_total{status="hub-degraded"}`,
  return empty arc with `federation_status="hub-degraded"` and
  `key_insight="Narrative synthesis temporarily unavailable."`.
- **LLM call falls back internally** (ollama slow → `_fallback_narrative`)
  → this is the synthesizer's own behavior; the returned arc is still
  real, so the endpoint reports `federation_status="hub"`.
- **Window clamp** — `window_days > 90` is silently clamped to 90;
  `< 1` is clamped to 1. No error.
- **Degraded path consistency** — the endpoint never 500s. Every error
  path returns 200 with a shaped response so the leaf client doesn't
  have to differentiate transient failures from protocol errors.

## Metrics

Two new signals in `nima_core/federation/metrics.py`, surfaced via
`/federation/metrics`:

- `federation_narrative_requests_total{status}` — counter keyed by
  response status (`hub`, `hub-degraded`, `insufficient_data`).
- `federation_narrative_latency_ms` — ring buffer (size 256, smaller
  than retrieve's 512 because narrative is a low-frequency endpoint).
  Operators read p50/p95 to track LLM latency.

New helper: `record_narrative_event(status)` and a `NarrativeTimer`
context manager mirroring `RetrieveTimer`. `_reset_for_tests` clears
both.

## Testing

### `tests/federation/test_narrative.py` (new)

Uses the existing `_build_test_app` / `_make_hub_db` fixtures from
`test_hub_endpoints.py`. LLM calls inside the synthesizer are
monkeypatched at module level to return a deterministic string so the
tests don't depend on a live ollama.

1. **Happy path, recency slice** — seed 5 memories across 3
   `origin_node` values in the 7-day window. POST `{window_days: 7}`.
   Assert 200, `federation_status="hub"`, `len(beats) >= 3`,
   `beats_by_origin` has all 3 leaves.
2. **Happy path, query slice** — seed 10 memories, monkeypatch
   `_retriever_factory` with a fake returning a subset. POST
   `{window_days: 7, query: "sarah"}`. Assert beats match the ranked
   subset and `federation_status="hub"`.
3. **Empty window** — seed memories older than `window_days`. Assert
   `federation_status="insufficient_data"`, `beats=[]`,
   `arc_type="insufficient_data"`.
4. **Window clamp** — POST `{window_days: 10000}` returns 200 without
   crash. POST `{window_days: 0}` returns 200 with window treated as 1.
5. **Namespace isolation** — seed rows under `alice` and `bob`, request
   as `alice`. Assert no `bob` rows in beats or `beats_by_origin`.
6. **JWT namespace validation** — malformed `groups` claim (bare
   string) → 403. Malformed `user_id` → 403. Same pattern as
   `/retrieve` tests.
7. **Synthesizer failure is hub-degraded** — monkeypatch
   `TemporalNarrativeSynthesizer.synthesize` to raise. Assert 200,
   `federation_status="hub-degraded"`, `beats=[]`,
   `key_insight="Narrative synthesis temporarily unavailable."`.
8. **Retriever failure falls back to recency** — query path:
   monkeypatch `_retriever_factory` to raise. Assert 200, beats come
   from the recency slice (non-empty), `federation_status="hub"`.
9. **beats_by_origin counts** — seed 3 rows from `leaf-a` and 2 from
   `leaf-b`. Assert the response dict equals
   `{"leaf-a": 3, "leaf-b": 2}`.
10. **Metrics counter bumps** — call the endpoint twice (one happy, one
    insufficient_data). Assert `/federation/metrics` shows both status
    keys under `federation_narrative_requests_total`.

## Rollout

Ships in one PR. The endpoint is additive — no existing contract
changes. Enabled as soon as the code lands. If LLM latency is a
problem in prod, the kill switch is "don't call the endpoint" — leaves
don't call it automatically, it's pull-only.

No migration, no data backfill, no schema change.
