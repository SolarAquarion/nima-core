# Federation Semantic Near-Dedup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Collapse near-duplicate results in the federation hub `/retrieve` response using cosine similarity over existing embeddings, with duplicate provenance attached to winning rows.

**Architecture:** Pure-function dedup module called from `hub_endpoints.retrieve()` after hydration. Window-expanded fetch (`top_k * multiplier`) → rank-preserving collapse → trim. Fail-open on missing/malformed embeddings. Try/except wrap so dedup never breaks retrieval.

**Tech Stack:** Python 3.11+, FastAPI, numpy (already a dep — see `nima_core/darwinism.py:84`), pytest. No new deps.

**Spec:** `docs/superpowers/specs/2026-04-14-federation-semantic-dedup-design.md`

---

## Execution Note

Task 1's unit tests instantiate `RetrieveResult` with `duplicate_count` / `duplicate_origins` — fields added in Task 2. **Run Task 2 Step 2.1 before Task 1 Step 1.4.** The rest of Task 1 can otherwise precede Task 2.

---

## File Structure

**Create:**
- `nima_core/federation/dedup.py` — pure-function module, ~80 lines
- `tests/federation/test_dedup.py` — unit tests for the pure function

**Modify:**
- `nima_core/config.py` — three new env vars in the Federation section (after line 231)
- `nima_core/federation/metrics.py` — three new counters + snapshot fields
- `nima_core/federation/hub_endpoints.py` — `RetrieveResult` fields + call dedup in `retrieve()`
- `tests/federation/test_hub_endpoints.py` — four integration tests

---

## Task 1: Dedup module (pure function, TDD)

**Files:**
- Create: `nima_core/federation/dedup.py`
- Test: `tests/federation/test_dedup.py`

- [ ] **Step 1.1: Write the failing test file**

Create `tests/federation/test_dedup.py`:

```python
"""Unit tests for nima_core.federation.dedup.collapse_near_duplicates.

Pure-function tests — no DB, no fixtures. Embeddings are tiny 4-dim
float32 blobs built inline so the cosine values are trivial to reason
about.
"""
from __future__ import annotations

import numpy as np
import pytest

from nima_core.federation.dedup import collapse_near_duplicates
from nima_core.federation.hub_endpoints import RetrieveResult


def _emb(*values: float) -> bytes:
    """Build a float32 embedding blob from literal values."""
    return np.asarray(values, dtype=np.float32).tobytes()


def _result(rid: int, score: float, origin: str) -> RetrieveResult:
    return RetrieveResult(
        id=rid, text=f"row {rid}", score=score, origin_node=origin
    )


def test_empty_input_returns_empty():
    out = collapse_near_duplicates([], {}, threshold=0.92)
    assert out == []


def test_single_result_unchanged():
    r = _result(1, 1.0, "leaf-a")
    out = collapse_near_duplicates([r], {1: _emb(1, 0, 0, 0)}, threshold=0.92)
    assert len(out) == 1
    assert out[0].id == 1
    assert out[0].duplicate_count == 1
    assert out[0].duplicate_origins == []


def test_identical_embeddings_collapse():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    e = _emb(1, 0, 0, 0)
    out = collapse_near_duplicates([r1, r2], {1: e, 2: e}, threshold=0.92)
    assert len(out) == 1
    assert out[0].id == 1
    assert out[0].duplicate_count == 2
    assert out[0].duplicate_origins == ["leaf-b"]


def test_dissimilar_embeddings_both_kept():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1, 0, 0, 0), 2: _emb(0, 1, 0, 0)},
        threshold=0.92,
    )
    assert len(out) == 2
    assert [r.id for r in out] == [1, 2]
    assert all(r.duplicate_count == 1 for r in out)


def test_threshold_boundary_collapses_above():
    # cosine = 5 / (1 * sqrt(26)) ~= 0.9806 — above 0.92 threshold
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1.0, 0.0, 0.0, 0.0), 2: _emb(5.0, 1.0, 0.0, 0.0)},
        threshold=0.92,
    )
    assert len(out) == 1
    assert out[0].duplicate_count == 2


def test_threshold_boundary_keeps_below():
    # cosine = 2 / sqrt(5) ~= 0.8944 — below 0.92 threshold
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1.0, 0.0, 0.0, 0.0), 2: _emb(2.0, 1.0, 0.0, 0.0)},
        threshold=0.92,
    )
    assert len(out) == 2


def test_missing_embedding_fails_open():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2], {1: _emb(1, 0, 0, 0), 2: None}, threshold=0.92
    )
    assert len(out) == 2
    assert out[1].id == 2
    assert out[1].duplicate_count == 1


def test_malformed_embedding_treated_as_missing():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    out = collapse_near_duplicates(
        [r1, r2],
        {1: _emb(1, 0, 0, 0), 2: b"\x00\x01\x02"},  # wrong length
        threshold=0.92,
    )
    assert len(out) == 2


def test_three_way_cluster():
    r1 = _result(1, 1.0, "leaf-a")
    r2 = _result(2, 0.9, "leaf-b")
    r3 = _result(3, 0.8, "leaf-c")
    e = _emb(1, 0, 0, 0)
    out = collapse_near_duplicates(
        [r1, r2, r3], {1: e, 2: e, 3: e}, threshold=0.92
    )
    assert len(out) == 1
    assert out[0].id == 1
    assert out[0].duplicate_count == 3
    assert sorted(out[0].duplicate_origins) == ["leaf-b", "leaf-c"]


def test_rank_preservation():
    r1 = _result(1, 1.0, "leaf-a")  # winner 1
    r2 = _result(2, 0.9, "leaf-b")  # winner 2 (different embedding)
    r3 = _result(3, 0.8, "leaf-c")  # merges into r1
    out = collapse_near_duplicates(
        [r1, r2, r3],
        {
            1: _emb(1, 0, 0, 0),
            2: _emb(0, 1, 0, 0),
            3: _emb(1, 0, 0, 0),
        },
        threshold=0.92,
    )
    assert [r.id for r in out] == [1, 2]
    assert out[0].duplicate_count == 2
    assert out[0].duplicate_origins == ["leaf-c"]
    assert out[1].duplicate_count == 1
```

- [ ] **Step 1.2: Run tests — should fail with ImportError**

Run: `pytest tests/federation/test_dedup.py -v`
Expected: All tests fail with `ImportError: cannot import name 'collapse_near_duplicates' from 'nima_core.federation.dedup'`.

- [ ] **Step 1.3: Create the dedup module**

Create `nima_core/federation/dedup.py`:

```python
"""Semantic near-duplicate collapse for federation /retrieve responses.

Pure function — no I/O, no config reads. The hub endpoint layer decides
whether to call this, supplies the threshold, and handles metrics.

The algorithm is O(N^2) over the input window, which is fine because the
caller clamps the window to ~40 rows. We iterate in rank order and, for
each row, compare it to every already-accepted winner. A row that
clears the cosine threshold against any winner is merged into that
winner (bumping duplicate_count, appending origin_node). Otherwise it
becomes a new winner.

Fail-open: if a row has no embedding, or a malformed blob, or any
per-pair comparison raises, the row passes through as its own winner.
Dedup should never reduce recall below the current behavior.
"""
from __future__ import annotations

from typing import Dict, List, Optional

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:  # pragma: no cover — numpy is a hard dep elsewhere
    _HAS_NUMPY = False

from nima_core.federation.hub_endpoints import RetrieveResult


def _cosine(a: bytes, b: bytes) -> float:
    """Cosine similarity between two float32 blobs. Returns 0.0 on error.

    Mirrors ``nima_core.darwinism._cosine_similarity`` so both code paths
    treat malformed blobs identically.
    """
    if not _HAS_NUMPY or not a or not b:
        return 0.0
    try:
        n_a = len(a) // 4
        n_b = len(b) // 4
        if n_a != n_b or n_a == 0:
            return 0.0
        va = np.frombuffer(a, dtype=np.float32)
        vb = np.frombuffer(b, dtype=np.float32)
        norm_a = float(np.linalg.norm(va))
        norm_b = float(np.linalg.norm(vb))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return float(np.dot(va, vb) / (norm_a * norm_b))
    except Exception:
        return 0.0


def collapse_near_duplicates(
    results: List[RetrieveResult],
    embeddings: Dict[int, Optional[bytes]],
    threshold: float,
) -> List[RetrieveResult]:
    """Collapse near-duplicate results in rank order.

    Args:
        results: Ranked RetrieveResult list (highest score first).
        embeddings: Mapping from result.id to the row's float32 embedding
            blob. Missing keys or ``None`` values are treated as
            "no embedding available" and the row passes through.
        threshold: Cosine similarity at or above which two rows are
            considered duplicates.

    Returns:
        A new list of RetrieveResults preserving the input rank order.
        Merged rows have ``duplicate_count`` bumped on the winner and
        their ``origin_node`` appended to the winner's
        ``duplicate_origins``.
    """
    if not results:
        return []

    winners: List[RetrieveResult] = []
    winner_embeddings: List[Optional[bytes]] = []

    for row in results:
        row_emb = embeddings.get(row.id)
        merged = False
        if row_emb:
            for idx, w_emb in enumerate(winner_embeddings):
                if not w_emb:
                    continue
                if _cosine(row_emb, w_emb) >= threshold:
                    winner = winners[idx]
                    winner.duplicate_count += 1
                    if row.origin_node:
                        winner.duplicate_origins.append(row.origin_node)
                    merged = True
                    break
        if not merged:
            # Make a defensive copy so the caller's input list is not
            # mutated when we bump duplicate_count on winners later.
            winners.append(
                RetrieveResult(
                    id=row.id,
                    text=row.text,
                    score=row.score,
                    origin_node=row.origin_node,
                    duplicate_count=1,
                    duplicate_origins=[],
                )
            )
            winner_embeddings.append(row_emb)

    return winners
```

- [ ] **Step 1.4: (After Task 2 Step 2.1 lands) run tests — should pass**

Run: `pytest tests/federation/test_dedup.py -v`
Expected: 10 passed.

- [ ] **Step 1.5: Commit**

```bash
git add nima_core/federation/dedup.py tests/federation/test_dedup.py
git commit -m "feat(federation): semantic near-dedup pure function

Collapse near-duplicate RetrieveResults by cosine similarity over
float32 embedding blobs. Rank-preserving, fail-open on missing or
malformed embeddings. Called by hub /retrieve in a follow-up commit.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 2: Schema fields on RetrieveResult

**Files:**
- Modify: `nima_core/federation/hub_endpoints.py:137-142`

- [ ] **Step 2.1: Add duplicate fields to RetrieveResult**

Replace the `RetrieveResult` class definition (currently lines 137-142) in `nima_core/federation/hub_endpoints.py`:

```python
class RetrieveResult(BaseModel):
    id: int
    text: str
    score: float
    origin_node: Optional[str] = None
    # Populated by nima_core.federation.dedup.collapse_near_duplicates:
    # duplicate_count = 1 + number of merged near-dup rows; when > 1,
    # duplicate_origins lists origin_node values of the merged rows
    # (the winner's own origin is NOT included).
    duplicate_count: int = 1
    duplicate_origins: List[str] = []
```

- [ ] **Step 2.2: Confirm import still works**

Run: `python -c "from nima_core.federation.hub_endpoints import RetrieveResult; r = RetrieveResult(id=1, text='x', score=1.0); print(r.duplicate_count, r.duplicate_origins)"`
Expected: `1 []`

- [ ] **Step 2.3: Commit**

```bash
git add nima_core/federation/hub_endpoints.py
git commit -m "feat(federation): duplicate_count + duplicate_origins on RetrieveResult

Schema additions consumed by the dedup collapse function. Defaults
preserve backwards compat for existing clients.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 3: Config env vars

**Files:**
- Modify: `nima_core/config.py` (append to Federation section, after line 231)

- [ ] **Step 3.1: Add the three dedup knobs**

Append after line 231 (the `NIMA_FEDERATION_KEY_PATH` block) in `nima_core/config.py`:

```python

# ── Federation dedup (read-path semantic near-dedup) ─────────────────
# All three are read by nima_core.federation.hub_endpoints.retrieve().
# Enabled: master switch. Threshold: cosine similarity above which two
# rows collapse. Window multiplier: fetch top_k * N so the post-dedup
# trim still returns top_k results even under heavy collision.
NIMA_FEDERATION_DEDUP_ENABLED: bool = (
    os.environ.get("NIMA_FEDERATION_DEDUP_ENABLED", "1").strip() == "1"
)
NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD: float = _get_env_float(
    "NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD", 0.92
)
NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER: int = _get_env_int(
    "NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER", 2
)
```

- [ ] **Step 3.2: Verify the module still imports cleanly**

Run: `python -c "from nima_core.config import NIMA_FEDERATION_DEDUP_ENABLED, NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD, NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER; print(NIMA_FEDERATION_DEDUP_ENABLED, NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD, NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER)"`
Expected: `True 0.92 2`

- [ ] **Step 3.3: Commit**

```bash
git add nima_core/config.py
git commit -m "feat(federation): env vars for read-path dedup knobs

NIMA_FEDERATION_DEDUP_ENABLED (default on), cosine threshold (0.92),
window multiplier (2). Consumed by hub /retrieve in a follow-up.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 4: Metrics counters

**Files:**
- Modify: `nima_core/federation/metrics.py`

- [ ] **Step 4.1: Add dedup counters + record helper**

In `nima_core/federation/metrics.py`, add this block right after the `_auth_failures: Dict[str, int] = {}` line (near line 55):

```python
# federation_dedup_*_total — read-path dedup counters. All three are
# monotonic counters keyed by a short label so the snapshot stays
# cheap. Bumped by nima_core.federation.hub_endpoints.retrieve() on
# every collapse / missing-embedding / soft-failure event.
_dedup_counters: Dict[str, int] = {
    "collapsed": 0,
    "missing_embedding": 0,
    "exceptions": 0,
}
```

Then add this helper right after the `record_retrieve_latency` function:

```python
def record_dedup_event(kind: str, amount: int = 1) -> None:
    """Bump a federation_dedup_*_total counter.

    ``kind`` must be one of: "collapsed", "missing_embedding",
    "exceptions". Unknown kinds are ignored rather than crashing the
    request path.
    """
    if kind not in _dedup_counters:
        return
    with _LOCK:
        _dedup_counters[kind] += amount
```

- [ ] **Step 4.2: Surface counters in snapshot**

In `nima_core/federation/metrics.py`, modify the `snapshot` function. Change:

```python
    with _LOCK:
        auth_failures = dict(_auth_failures)
        retrieve_samples = sorted(_retrieve_latencies_ms)
```

to:

```python
    with _LOCK:
        auth_failures = dict(_auth_failures)
        retrieve_samples = sorted(_retrieve_latencies_ms)
        dedup_counters = dict(_dedup_counters)
```

And extend the return dict:

```python
    return {
        "federation_hub_rows_by_origin": rows_by_leaf,
        "federation_retrieve_latency_ms": retrieve_summary,
        "federation_auth_failures_total": auth_failures,
        "federation_dedup_collapsed_total": dedup_counters["collapsed"],
        "federation_dedup_missing_embedding_total": dedup_counters[
            "missing_embedding"
        ],
        "federation_dedup_exceptions_total": dedup_counters["exceptions"],
    }
```

- [ ] **Step 4.3: Extend _reset_for_tests**

Change `_reset_for_tests` to also clear the new counters:

```python
def _reset_for_tests() -> None:
    """Clear all counters + samples. Tests only."""
    with _LOCK:
        _auth_failures.clear()
        _retrieve_latencies_ms.clear()
        for key in _dedup_counters:
            _dedup_counters[key] = 0
```

- [ ] **Step 4.4: Smoke test the metrics module**

Run: `python -c "
from nima_core.federation.metrics import record_dedup_event, _dedup_counters, _reset_for_tests
_reset_for_tests()
record_dedup_event('collapsed', 3)
record_dedup_event('missing_embedding')
record_dedup_event('exceptions')
record_dedup_event('bogus')  # should be ignored
print(_dedup_counters)
assert _dedup_counters == {'collapsed': 3, 'missing_embedding': 1, 'exceptions': 1}
print('OK')
"`
Expected: `{'collapsed': 3, 'missing_embedding': 1, 'exceptions': 1}` then `OK`.

- [ ] **Step 4.5: Commit**

```bash
git add nima_core/federation/metrics.py
git commit -m "feat(federation): dedup counters in hub metrics snapshot

Three new labels — collapsed_total, missing_embedding_total,
exceptions_total — surfaced via /federation/metrics for operator
visibility into dedup behavior.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 5: Wire dedup into hub_endpoints.retrieve

**Files:**
- Modify: `nima_core/federation/hub_endpoints.py:322-468` (the `retrieve` function)

- [ ] **Step 5.1: Expand the window when dedup is enabled**

Find the block around line 367-372:

```python
    # Clamp top_k so a pathological caller can't exhaust the SQLite
    # variable limit (SQLITE_LIMIT_VARIABLE_NUMBER defaults to 999)
    # or hammer the retriever with an unreasonable fanout. 100 is
    # well above any sensible UI page size and leaves headroom for
    # the per-id + per-namespace placeholders in the hydration query.
    top_k = min(max(1, req.top_k), 100)
```

Replace with:

```python
    # Clamp top_k so a pathological caller can't exhaust the SQLite
    # variable limit (SQLITE_LIMIT_VARIABLE_NUMBER defaults to 999)
    # or hammer the retriever with an unreasonable fanout. 100 is
    # well above any sensible UI page size and leaves headroom for
    # the per-id + per-namespace placeholders in the hydration query.
    top_k = min(max(1, req.top_k), 100)

    # Dedup widens the fetch window so that after collapse we can
    # still return `top_k` rows. Knobs are read through the config
    # module so env overrides at test time take effect.
    import nima_core.config as _cfg
    dedup_enabled = bool(_cfg.NIMA_FEDERATION_DEDUP_ENABLED)
    if dedup_enabled:
        multiplier = max(1, int(_cfg.NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER))
        fetch_k = min(top_k * multiplier, 100)
    else:
        fetch_k = top_k
```

- [ ] **Step 5.2: Use fetch_k in the retriever call**

Find around line 385:

```python
            ranked = retriever.retrieve(
                query=req.query,
                namespaces=namespaces,
                top_k=top_k,
            )
```

Replace with:

```python
            ranked = retriever.retrieve(
                query=req.query,
                namespaces=namespaces,
                top_k=fetch_k,
            )
```

- [ ] **Step 5.3: Add embedding column to the hydration SELECT**

Find the hydration block around line 440-451:

```python
    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        id_placeholders = ",".join("?" * len(ids))
        ns_placeholders = ",".join("?" * len(namespaces))
        rows = conn.execute(
            f"SELECT id, text, origin_node FROM memory_nodes "  # noqa: S608
            f"WHERE id IN ({id_placeholders}) "
            f"AND namespace IN ({ns_placeholders}) "
            f"AND is_ghost=0",
            (*ids, *namespaces),
        ).fetchall()
    finally:
        conn.close()
```

Replace with:

```python
    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        id_placeholders = ",".join("?" * len(ids))
        ns_placeholders = ",".join("?" * len(namespaces))
        rows = conn.execute(
            f"SELECT id, text, origin_node, embedding "  # noqa: S608
            f"FROM memory_nodes "
            f"WHERE id IN ({id_placeholders}) "
            f"AND namespace IN ({ns_placeholders}) "
            f"AND is_ghost=0",
            (*ids, *namespaces),
        ).fetchall()
    finally:
        conn.close()
```

- [ ] **Step 5.4: Build embedding map + dedup + trim**

Find the results-building block (around line 454-468):

```python
    row_by_id = {r[0]: r for r in rows}
    results: List[RetrieveResult] = []
    for mid in ids:
        r = row_by_id.get(mid)
        if r is None:
            continue  # row vanished between retrieve and hydrate
        results.append(
            RetrieveResult(
                id=r[0],
                text=r[1],
                score=id_to_score.get(mid, 0.0),
                origin_node=r[2],
            )
        )
    return RetrieveResponse(results=results, federation_status="hub")
```

Replace with:

```python
    row_by_id = {r[0]: r for r in rows}
    results: List[RetrieveResult] = []
    embeddings_by_id: Dict[int, Optional[bytes]] = {}
    for mid in ids:
        r = row_by_id.get(mid)
        if r is None:
            continue  # row vanished between retrieve and hydrate
        results.append(
            RetrieveResult(
                id=r[0],
                text=r[1],
                score=id_to_score.get(mid, 0.0),
                origin_node=r[2],
            )
        )
        embeddings_by_id[r[0]] = r[3]

    if dedup_enabled and results:
        from nima_core.federation.dedup import collapse_near_duplicates
        from nima_core.federation.metrics import record_dedup_event
        # Count rows that couldn't be compared — only meaningful when
        # dedup is enabled. If dedup is off, a missing embedding has
        # no consequence so the counter stays quiet.
        missing_count = sum(1 for emb in embeddings_by_id.values() if not emb)
        if missing_count:
            record_dedup_event("missing_embedding", missing_count)
        try:
            before = len(results)
            results = collapse_near_duplicates(
                results,
                embeddings_by_id,
                threshold=float(_cfg.NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD),
            )
            record_dedup_event("collapsed", before - len(results))
        except Exception as exc:
            logger.warning(
                "[federation] dedup collapse failed for user=%r: %s; "
                "returning un-collapsed results",
                user_id, exc,
            )
            record_dedup_event("exceptions")

    # Trim back to the clamped top_k — not req.top_k — so a pathological
    # caller that asked for top_k=0 or top_k=10000 can't bypass the
    # earlier [1, 100] clamp.
    results = results[:top_k]
    return RetrieveResponse(results=results, federation_status="hub")
```

> **Note**: After the initial implementation landed, PR #272 review
> feedback moved the `RetrieveTimer` context to wrap both the
> retriever call and the post-retrieve dedup block so the dedup hot
> path is visible in `federation_retrieve_latency_ms`. The Step 5.1
> snippet above still shows the narrower timer scope; when touching
> this code check the landed handler for the widened `with
> RetrieveTimer():` structure.

- [ ] **Step 5.5: Run existing hub tests to confirm nothing regressed**

Run: `pytest tests/federation/test_hub_endpoints.py -v`
Expected: All existing tests still pass. The `duplicate_count` / `duplicate_origins` fields default to `1` / `[]` so old assertions are unaffected.

- [ ] **Step 5.6: Commit**

```bash
git add nima_core/federation/hub_endpoints.py
git commit -m "feat(federation): wire semantic near-dedup into hub /retrieve

Expands fetch window by NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER when
dedup is enabled, hydrates the embedding column, calls the dedup
collapse pure function, trims back to the caller's top_k. Fails
open on any per-row or collapse-level error so dedup can never
reduce recall below the pre-dedup behavior.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 6: End-to-end integration tests

**Files:**
- Modify: `tests/federation/test_hub_endpoints.py`

- [ ] **Step 6.1: Append integration tests**

Append to the end of `tests/federation/test_hub_endpoints.py`:

```python


# ── Federation dedup integration tests ────────────────────────────────

def _emb_blob(*values: float) -> bytes:
    """Build a float32 embedding blob from literal values."""
    import numpy as np
    return np.asarray(values, dtype=np.float32).tobytes()


def _seed_memory(
    db_path: Path,
    text: str,
    namespace: str,
    origin_node: str,
    embedding: bytes,
) -> int:
    """Insert a single seed row and return its id.

    Uses a plain sqlite3 connection so we don't reach into
    get_unified_conn from test code.
    """
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(
            "INSERT INTO memory_nodes "
            "(namespace, text, embedding, created_at, origin_node, "
            "origin_local_id, federation_sync_status, is_ghost) "
            "VALUES (?, ?, ?, ?, ?, ?, 'synced', 0)",
            (namespace, text, embedding, int(time.time()),
             origin_node, None),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _fake_retriever_factory(ranked_ids):
    """Return a factory producing a retriever that ignores `query` and
    returns the given (id, score) list as-is. Keeps the test DB rows
    deterministic and independent of the real RRF signals.
    """
    class _Fake:
        def retrieve(self, query, namespaces, top_k):
            return list(ranked_ids)[:top_k]
    return lambda: _Fake()


def test_retrieve_dedup_collapses_identical_embeddings(tmp_path, monkeypatch):
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod

    db = cfg_mod.NIMA_DB_PATH
    same = _emb_blob(1.0, 0.0, 0.0, 0.0)
    id_a = _seed_memory(db, "meeting with Sarah", "alice", "leaf-a", same)
    id_b = _seed_memory(db, "Sarah meeting notes", "alice", "leaf-b", same)

    monkeypatch.setattr(
        hub_mod, "_retriever_factory",
        _fake_retriever_factory([(id_a, 1.0), (id_b, 0.9)]),
    )

    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t1"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "sarah", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["results"]) == 1
    winner = body["results"][0]
    assert winner["id"] == id_a
    assert winner["duplicate_count"] == 2
    assert winner["duplicate_origins"] == ["leaf-b"]


def test_retrieve_dedup_window_expansion_preserves_top_k(tmp_path, monkeypatch):
    """Seed 5 unique embeddings each as a near-dup pair, top_k=5."""
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod

    db = cfg_mod.NIMA_DB_PATH
    # Use 5 distinct orthogonal-ish embeddings so cosine between
    # different winners is well below 0.92, but identical within each
    # pair.
    vectors = [
        (1.0, 0.0, 0.0, 0.0),
        (0.0, 1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
        (1.0, 1.0, 0.0, 0.0),
    ]
    ranked = []
    score = 1.0
    for i, v in enumerate(vectors):
        e = _emb_blob(*v)
        a = _seed_memory(db, f"row-{i}-a", "alice", f"leaf-a-{i}", e)
        b = _seed_memory(db, f"row-{i}-b", "alice", f"leaf-b-{i}", e)
        ranked.append((a, score)); score -= 0.01
        ranked.append((b, score)); score -= 0.01

    monkeypatch.setattr(
        hub_mod, "_retriever_factory", _fake_retriever_factory(ranked),
    )
    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t2"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "rows", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    # Window multiplier = 2 means fetch_k = 10 (all 5 pairs). After
    # collapse we expect 5 winners (one per unique embedding), each
    # with duplicate_count=2. Trim to top_k=5 is then a no-op.
    assert len(body["results"]) == 5
    assert all(r["duplicate_count"] == 2 for r in body["results"])


def test_retrieve_dedup_disabled_preserves_defaults(tmp_path, monkeypatch):
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod

    monkeypatch.setattr(cfg_mod, "NIMA_FEDERATION_DEDUP_ENABLED", False)

    db = cfg_mod.NIMA_DB_PATH
    same = _emb_blob(1.0, 0.0, 0.0, 0.0)
    id_a = _seed_memory(db, "first", "alice", "leaf-a", same)
    id_b = _seed_memory(db, "second", "alice", "leaf-b", same)
    monkeypatch.setattr(
        hub_mod, "_retriever_factory",
        _fake_retriever_factory([(id_a, 1.0), (id_b, 0.9)]),
    )
    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t3"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "x", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["results"]) == 2
    assert all(r["duplicate_count"] == 1 for r in body["results"])
    assert all(r["duplicate_origins"] == [] for r in body["results"])


def test_retrieve_dedup_failure_falls_back_to_uncollapsed(tmp_path, monkeypatch):
    client, priv, pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod
    import nima_core.federation.dedup as dedup_mod

    db = cfg_mod.NIMA_DB_PATH
    same = _emb_blob(1.0, 0.0, 0.0, 0.0)
    id_a = _seed_memory(db, "first", "alice", "leaf-a", same)
    id_b = _seed_memory(db, "second", "alice", "leaf-b", same)

    def _boom(*a, **kw):
        raise RuntimeError("synthetic dedup failure")

    monkeypatch.setattr(dedup_mod, "collapse_near_duplicates", _boom)
    monkeypatch.setattr(
        hub_mod, "_retriever_factory",
        _fake_retriever_factory([(id_a, 1.0), (id_b, 0.9)]),
    )
    token = sign_jwt(
        {"iss": "nima-hub", "sub": "alice", "user_id": "alice",
         "groups": [], "exp": int(time.time()) + 60, "jti": "t4"},
        priv,
    )
    resp = client.post(
        "/federation/retrieve",
        json={"query": "x", "top_k": 5},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    # Fail-open: both rows returned un-collapsed.
    assert len(body["results"]) == 2
```

- [ ] **Step 6.2: Run the new tests**

Run: `pytest tests/federation/test_hub_endpoints.py -v -k dedup`
Expected: 4 passed.

- [ ] **Step 6.3: Run the full federation test module**

Run: `pytest tests/federation/ -v`
Expected: All tests pass (existing + 14 new).

- [ ] **Step 6.4: Commit**

```bash
git add tests/federation/test_hub_endpoints.py
git commit -m "test(federation): integration tests for hub /retrieve dedup

Four end-to-end cases: collapse identical embeddings, window expansion
preserves top_k, kill switch preserves defaults, collapse failure
falls back to un-collapsed results.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 7: Final verification

- [ ] **Step 7.1: Run the full test suite**

Run: `pytest tests/ -x --tb=short`
Expected: All tests pass. No unrelated failures.

- [ ] **Step 7.2: Manually verify the metrics endpoint surfaces the new counters**

Run: `python -c "
import sqlite3, tempfile
from nima_core.federation.metrics import _reset_for_tests, record_dedup_event, snapshot
_reset_for_tests()
record_dedup_event('collapsed', 2)
record_dedup_event('missing_embedding')
with tempfile.NamedTemporaryFile(suffix='.db') as f:
    conn = sqlite3.connect(f.name)
    conn.execute('CREATE TABLE memory_nodes (id INTEGER, origin_node TEXT, is_ghost INTEGER)')
    snap = snapshot(conn)
    assert snap['federation_dedup_collapsed_total'] == 2
    assert snap['federation_dedup_missing_embedding_total'] == 1
    assert snap['federation_dedup_exceptions_total'] == 0
    print('OK', snap)
"`
Expected: `OK {...}` with the three new counter keys present.

- [ ] **Step 7.3: Confirm no stray changes**

Run: `git status && git log --oneline -10`
Expected: Clean working tree. Last ~6 commits are the ones from Tasks 1-6.

---

## Self-Review Checklist

1. **Spec coverage:**
   - Pure-function dedup module (spec §Components) → Task 1 ✓
   - `duplicate_count` / `duplicate_origins` on RetrieveResult (spec §Components) → Task 2 ✓
   - Three env vars (spec §Components) → Task 3 ✓
   - Three metric counters (spec §Metrics) → Task 4 ✓
   - Window expansion + embedding hydration + collapse + trim (spec §Data Flow) → Task 5 ✓
   - Fail-open on missing/malformed embedding, try/except wrap on collapse (spec §Error Handling) → Task 5 Step 5.4 ✓
   - Fifteen test cases from spec §Testing → Task 1.1 (11 unit: 8 spec cases + rank preservation + three-way cluster variant + post-review `origin_node=None` case) + Task 6.1 (4 integration) ✓
   - Degraded path skips dedup (spec §Error Handling) → Task 5 preserves the existing early-return for `degraded` before dedup runs ✓

2. **Placeholders:** none — every step contains actual code, commands, and expected output.

3. **Type consistency:** `collapse_near_duplicates` signature and `RetrieveResult` field names are identical across Task 1 (definition), Task 2 (schema), Task 5 (call site), and Task 6 (integration tests). Metric label strings (`"collapsed"`, `"missing_embedding"`, `"exceptions"`) match across Task 4 and Task 5.
