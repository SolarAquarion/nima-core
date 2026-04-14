# Federation Temporal Narrative Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `POST /federation/narrative` endpoint that runs the existing `TemporalNarrativeSynthesizer` over aggregated cross-device memories in a time window and returns a narrative arc with per-leaf provenance.

**Architecture:** New FastAPI endpoint on `nima_core/federation/hub_endpoints.py`. Handler reuses `verify_federation_jwt`, namespace derivation from `/retrieve`, and the single-node `TemporalNarrativeSynthesizer` unchanged. Two memory-selection paths: recency SQL (empty query) or RRF retriever top-K filtered by `since_ts` (non-empty query). Never 500s — every failure degrades to a 200 with a shaped status.

**Tech Stack:** Python 3.11+, FastAPI, pydantic, pytest. No new deps. LLM calls inside the synthesizer are monkeypatched in tests.

**Spec:** `docs/superpowers/specs/2026-04-14-federation-narrative-design.md`

---

## File Structure

**Modify:**
- `nima_core/federation/metrics.py` — new counter, new timer, extend snapshot + _reset_for_tests
- `nima_core/federation/hub_endpoints.py` — new Pydantic models + new `@router.post("/narrative")` handler

**Create:**
- `tests/federation/test_narrative.py` — integration tests using the existing `_build_test_app` / `_make_hub_db` fixtures from `test_hub_endpoints.py`

No new modules. The spec explicitly scopes the federation-specific logic to the endpoint handler.

---

## Task 1: Narrative metrics

**Files:**
- Modify: `nima_core/federation/metrics.py`

- [ ] **Step 1.1: Add narrative counter + latency ring buffer**

In `nima_core/federation/metrics.py`, add this block right after the `_dedup_counters` block (added in the previous PR):

```python
# federation_narrative_requests_total{status} — counter keyed by the
# final response status of /federation/narrative. Bounded label set:
# "hub", "hub-degraded", "insufficient_data". Unknown statuses are
# still accepted so a new path doesn't silently drop.
_narrative_counters: Dict[str, int] = {
    "hub": 0,
    "hub-degraded": 0,
    "insufficient_data": 0,
}

# Ring buffer of recent /narrative latencies in milliseconds. Smaller
# than the retrieve ring buffer because narrative is a low-frequency,
# LLM-bound endpoint — 256 samples is plenty for p50/p95.
_NARRATIVE_RING_SIZE = 256
_narrative_latencies_ms: Deque[float] = deque(maxlen=_NARRATIVE_RING_SIZE)
```

- [ ] **Step 1.2: Add the event recorder + timer**

Add these helpers right after `record_dedup_event`:

```python
def record_narrative_event(status: str) -> None:
    """Bump the federation_narrative_requests_total counter for a status.

    ``status`` should be one of the bounded set {"hub", "hub-degraded",
    "insufficient_data"}. Unknown statuses are still accepted (counter
    grows new keys) so a new response path doesn't silently drop.
    """
    with _LOCK:
        _narrative_counters[status] = _narrative_counters.get(status, 0) + 1


def record_narrative_latency(latency_ms: float) -> None:
    """Append a /narrative latency sample to the ring buffer."""
    with _LOCK:
        _narrative_latencies_ms.append(float(latency_ms))


class NarrativeTimer:
    """Context manager that records its elapsed time on exit.

    Mirrors ``RetrieveTimer`` so the narrative endpoint can sample
    latency the same way retrieve does.
    """

    __slots__ = ("_start",)

    def __enter__(self) -> "NarrativeTimer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        elapsed_ms = (time.perf_counter() - self._start) * 1000.0
        record_narrative_latency(elapsed_ms)
```

- [ ] **Step 1.3: Extend snapshot() with the two new signals**

In the `snapshot` function, the existing `with _LOCK:` block currently reads:

```python
    with _LOCK:
        auth_failures = dict(_auth_failures)
        retrieve_samples = sorted(_retrieve_latencies_ms)
        dedup_counters = dict(_dedup_counters)
```

Extend it to:

```python
    with _LOCK:
        auth_failures = dict(_auth_failures)
        retrieve_samples = sorted(_retrieve_latencies_ms)
        dedup_counters = dict(_dedup_counters)
        narrative_counters = dict(_narrative_counters)
        narrative_samples = sorted(_narrative_latencies_ms)
```

Then extend the returned dict. Add these two keys alongside the existing ones:

```python
        "federation_narrative_requests_total": narrative_counters,
        "federation_narrative_latency_ms": {
            "samples": len(narrative_samples),
            "p50_ms": _percentile(narrative_samples, 50),
            "p95_ms": _percentile(narrative_samples, 95),
            "max_ms": narrative_samples[-1] if narrative_samples else 0.0,
        },
```

- [ ] **Step 1.4: Extend _reset_for_tests**

Change `_reset_for_tests` to also clear the narrative state:

```python
def _reset_for_tests() -> None:
    """Clear all counters + samples. Tests only."""
    with _LOCK:
        _auth_failures.clear()
        _retrieve_latencies_ms.clear()
        for key in _dedup_counters:
            _dedup_counters[key] = 0
        for key in _narrative_counters:
            _narrative_counters[key] = 0
        _narrative_latencies_ms.clear()
```

- [ ] **Step 1.5: Smoke test**

Run:

```bash
python -c "
from nima_core.federation.metrics import (
    record_narrative_event, NarrativeTimer, _reset_for_tests, _narrative_counters
)
import sqlite3, tempfile
from nima_core.federation.metrics import snapshot
_reset_for_tests()
record_narrative_event('hub')
record_narrative_event('hub')
record_narrative_event('hub-degraded')
record_narrative_event('insufficient_data')
with NarrativeTimer():
    pass
with tempfile.NamedTemporaryFile(suffix='.db') as f:
    conn = sqlite3.connect(f.name)
    conn.execute('CREATE TABLE memory_nodes (id INTEGER, origin_node TEXT, is_ghost INTEGER)')
    snap = snapshot(conn)
    assert snap['federation_narrative_requests_total'] == {'hub': 2, 'hub-degraded': 1, 'insufficient_data': 1}
    assert snap['federation_narrative_latency_ms']['samples'] == 1
    print('OK')
"
```

Expected output: `OK`

- [ ] **Step 1.6: Commit**

```bash
git add nima_core/federation/metrics.py
git commit -m "feat(federation): narrative request counter + latency timer

Adds federation_narrative_requests_total{status} and
federation_narrative_latency_ms ring buffer to the hub metrics
snapshot. Consumed by the /federation/narrative endpoint in a
follow-up commit.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 2: Pydantic models + endpoint skeleton + recency slice

**Files:**
- Modify: `nima_core/federation/hub_endpoints.py`
- Create: `tests/federation/test_narrative.py`

- [ ] **Step 2.1: Write the first failing test**

Create `tests/federation/test_narrative.py` with fixtures + one happy-path test:

```python
"""Integration tests for /federation/narrative.

Reuses _build_test_app / _make_hub_db fixtures from test_hub_endpoints
so the hub wiring (keys, JWT, DB path) is identical. LLM calls inside
the synthesizer are monkeypatched at module level so the tests don't
depend on a live ollama.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import List

import pytest

from nima_core.federation.jwt import sign_jwt
from tests.federation.test_hub_endpoints import _build_test_app, _make_hub_db  # noqa: F401


# ── Helpers ───────────────────────────────────────────────────────────

def _fixed_llm_narrative(*_args, **_kw) -> str:
    """Deterministic stand-in for the real LLM narrative call."""
    return "A fixed test narrative across the week."


@pytest.fixture(autouse=True)
def _patch_llm(monkeypatch):
    """Short-circuit the synthesizer's LLM call in every test."""
    import nima_core.dream.temporal_narrative as tn
    monkeypatch.setattr(tn, "_llm_narrative", _fixed_llm_narrative)


def _seed(
    db_path: Path,
    text: str,
    namespace: str,
    origin_node: str,
    created_at: int,
) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(
            "INSERT INTO memory_nodes "
            "(namespace, text, embedding, created_at, origin_node, "
            "origin_local_id, federation_sync_status, is_ghost) "
            "VALUES (?, ?, NULL, ?, ?, NULL, 'synced', 0)",
            (namespace, text, created_at, origin_node),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _make_token(priv: bytes, sub: str = "alice", groups=None) -> str:
    return sign_jwt(
        {
            "iss": "nima-hub",
            "sub": sub,
            "user_id": sub,
            "groups": list(groups or []),
            "exp": int(time.time()) + 60,
            "jti": f"t-{sub}-{int(time.time() * 1000)}",
        },
        priv,
    )


# ── Tests ─────────────────────────────────────────────────────────────

def test_narrative_recency_happy_path(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    # 5 rows, 3 origin_node values, all within a 7-day window.
    _seed(db, "monday standup with sarah", "alice", "leaf-a", now - 6 * day)
    _seed(db, "tuesday pull request review", "alice", "leaf-a", now - 5 * day)
    _seed(db, "wednesday lunch with sarah", "alice", "leaf-b", now - 4 * day)
    _seed(db, "thursday code review", "alice", "leaf-c", now - 3 * day)
    _seed(db, "friday wrap-up with sarah", "alice", "leaf-b", now - 1 * day)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "hub"
    assert len(body["beats"]) >= 3
    assert set(body["beats_by_origin"].keys()) == {"leaf-a", "leaf-b", "leaf-c"}
    assert body["key_insight"] == "A fixed test narrative across the week."
```

- [ ] **Step 2.2: Run the test — should fail with 404 or similar**

Run: `pytest tests/federation/test_narrative.py::test_narrative_recency_happy_path -v`
Expected: FAIL — the `/federation/narrative` route does not exist yet.

- [ ] **Step 2.3: Add imports for the handler**

At the top of `nima_core/federation/hub_endpoints.py`, the existing `from typing import List, Optional` import must be extended to include `Dict`. Find:

```python
from typing import List, Optional
```

Replace with:

```python
from typing import Dict, List, Optional
```

- [ ] **Step 2.4: Add Pydantic models**

In `nima_core/federation/hub_endpoints.py`, add these class definitions right after the existing `class GroupsResponse(BaseModel):` block (search for `class GroupsResponse` and add the new models immediately after):

```python
class NarrativeRequest(BaseModel):
    window_days: int = 7
    query: str = ""


class NarrativeBeatResponse(BaseModel):
    memory_id: int
    timestamp: str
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
    federation_status: str
```

- [ ] **Step 2.5: Add the endpoint handler (recency slice only)**

Add this handler at the end of `nima_core/federation/hub_endpoints.py`, right after the `metrics` endpoint:

```python
@router.post("/narrative", response_model=NarrativeResponse)
def narrative(
    req: NarrativeRequest, claims: dict = Depends(verify_federation_jwt)
) -> NarrativeResponse:
    """Synthesize a cross-device narrative arc from the hub aggregate.

    Runs the single-node TemporalNarrativeSynthesizer over a
    JWT-scoped, time-windowed slice of memory_nodes. Two memory
    selection paths:

    - ``req.query == ""`` → recency SQL (newest 500 in window).
    - ``req.query != ""`` → RRF retriever top_k=100 filtered by
      ``since_ts`` (added in a follow-up task).

    Namespace filter is derived from JWT claims — the request body
    never overrides it. Never 500s: every failure path returns 200
    with a shaped ``federation_status`` field.
    """
    from nima_core.federation.metrics import NarrativeTimer
    with NarrativeTimer():
        return _narrative_impl(req, claims)


def _narrative_empty(status: str, insight: Optional[str] = None) -> NarrativeResponse:
    """Build a well-formed empty narrative response for early-return paths."""
    return NarrativeResponse(
        arc_type="insufficient_data",
        duration_days=0,
        dominant_emotion="neutral",
        key_insight=insight or "Not enough memories to synthesize a narrative arc.",
        lobe_signature="none",
        beats=[],
        beats_by_origin={},
        federation_status=status,
    )


def _narrative_impl(req: NarrativeRequest, claims: dict) -> NarrativeResponse:
    from nima_core.federation.metrics import record_narrative_event

    # Validate claim shapes — same pattern as /retrieve and /pull.
    raw_user_id = claims.get("user_id", claims.get("sub", ""))
    raw_groups = claims.get("groups", [])
    if not isinstance(raw_user_id, str):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: user_id/sub must be a string"
        )
    if not isinstance(raw_groups, list) or not all(
        isinstance(g, str) for g in raw_groups
    ):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: groups must be a list of strings"
        )

    namespaces = {ns for ns in ({raw_user_id} | set(raw_groups)) if ns}
    if not namespaces:
        record_narrative_event("insufficient_data")
        return _narrative_empty("insufficient_data")

    # Clamp window. No error on pathological inputs — silently bound.
    window_days = max(1, min(int(req.window_days), 90))
    since_ts = int(time.time()) - window_days * 86400

    # Memory selection — recency path only for now. Query path wired
    # up in Task 3.
    import sqlite3 as _sqlite3
    import nima_core.config as _cfg
    conn = _sqlite3.connect(str(_cfg.NIMA_DB_PATH))
    try:
        placeholders = ",".join("?" * len(namespaces))
        rows = conn.execute(
            f"SELECT id, text, created_at, origin_node "  # noqa: S608
            f"FROM memory_nodes "
            f"WHERE namespace IN ({placeholders}) "
            f"  AND is_ghost = 0 "
            f"  AND created_at >= ? "
            f"ORDER BY created_at DESC LIMIT 500",
            (*namespaces, since_ts),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        record_narrative_event("insufficient_data")
        return _narrative_empty("insufficient_data")

    beats_by_origin: Dict[str, int] = {}
    memories: List[dict] = []
    for mid, text, created_at, origin_node in rows:
        key = origin_node or "<local>"
        beats_by_origin[key] = beats_by_origin.get(key, 0) + 1
        memories.append({
            "id": mid,
            "text": text,
            "created_at": created_at,
            "domains": [],
            "dominant_emotion": None,
        })

    try:
        from nima_core.dream.temporal_narrative import TemporalNarrativeSynthesizer
        synth = TemporalNarrativeSynthesizer()
        arc = synth.synthesize(memories)
    except Exception as exc:
        logger.warning(
            "[federation] narrative synthesis failed for user=%r: %s",
            raw_user_id, exc,
        )
        record_narrative_event("hub-degraded")
        return _narrative_empty(
            "hub-degraded",
            insight="Narrative synthesis temporarily unavailable.",
        )

    if arc.arc_type == "insufficient_data":
        record_narrative_event("insufficient_data")
        return _narrative_empty("insufficient_data", insight=arc.key_insight)

    beat_responses = [
        NarrativeBeatResponse(
            memory_id=b.memory_id,
            timestamp=b.timestamp.isoformat(),
            summary=b.summary,
            origin_node=None,
            emotion=b.emotion,
        )
        for b in arc.beats
    ]

    record_narrative_event("hub")
    return NarrativeResponse(
        arc_type=arc.arc_type,
        duration_days=arc.duration_days,
        dominant_emotion=arc.dominant_emotion,
        key_insight=arc.key_insight,
        lobe_signature=arc.lobe_signature,
        beats=beat_responses,
        beats_by_origin=beats_by_origin,
        federation_status="hub",
    )
```

- [ ] **Step 2.6: Run the test — should pass**

Run: `pytest tests/federation/test_narrative.py::test_narrative_recency_happy_path -v`
Expected: PASS.

- [ ] **Step 2.7: Run existing federation tests to confirm no regression**

Run: `pytest tests/federation/ -v`
Expected: all existing tests still pass.

- [ ] **Step 2.8: Commit**

```bash
git add nima_core/federation/hub_endpoints.py tests/federation/test_narrative.py
git commit -m "feat(federation): /narrative endpoint — recency slice path

New POST /federation/narrative endpoint. Runs the single-node
TemporalNarrativeSynthesizer over a JWT-scoped time window of
memory_nodes. Recency-slice memory selection; RRF query path wired
up in a follow-up commit. Never 500s — every failure path returns
200 with a shaped federation_status.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 3: Query slice + retriever fallback

**Files:**
- Modify: `nima_core/federation/hub_endpoints.py` (extend `_narrative_impl`)
- Modify: `tests/federation/test_narrative.py` (two new tests)

- [ ] **Step 3.1: Write the failing tests**

Append to `tests/federation/test_narrative.py`:

```python
def test_narrative_query_happy_path(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    ids: List[int] = []
    for i in range(10):
        ids.append(_seed(
            db, f"memory {i}", "alice", f"leaf-{i % 3}", now - (i % 6) * day
        ))

    subset = [(ids[0], 1.0), (ids[1], 0.9), (ids[2], 0.8), (ids[3], 0.7)]

    class _FakeRetriever:
        def retrieve(self, query, namespaces, top_k):
            return subset

    monkeypatch.setattr(hub_mod, "_retriever_factory", lambda: _FakeRetriever())

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7, "query": "sarah"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "hub"
    assert len(body["beats"]) >= 3
    returned_ids = {b["memory_id"] for b in body["beats"]}
    assert returned_ids <= {ids[0], ids[1], ids[2], ids[3]}


def test_narrative_query_retriever_failure_falls_back_to_recency(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.hub_endpoints as hub_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(5):
        _seed(db, f"memory {i}", "alice", "leaf-a", now - i * day)

    def _boom():
        raise RuntimeError("synthetic retriever failure")

    monkeypatch.setattr(hub_mod, "_retriever_factory", _boom)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7, "query": "anything"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    # Query-path retriever failure falls back to recency slice and
    # still reports healthy status.
    assert body["federation_status"] == "hub"
    assert len(body["beats"]) >= 3
```

- [ ] **Step 3.2: Run the tests — at least the query-happy-path should fail**

Run: `pytest tests/federation/test_narrative.py -v -k query`
Expected: at least one FAIL — the query path is not implemented yet.

- [ ] **Step 3.3: Implement the query path**

In `nima_core/federation/hub_endpoints.py`, find the block in `_narrative_impl` starting with `# Memory selection — recency path only for now.` and replace everything through (and including) the first `if not rows:` block with:

```python
    # Memory selection.
    rows: List[tuple] = []
    if req.query:
        # Query path: run the hub's RRFRetriever, then hydrate + time-filter.
        ranked = None
        try:
            retriever = _retriever_factory()
            ranked = retriever.retrieve(
                query=req.query, namespaces=namespaces, top_k=100
            )
        except Exception as exc:
            logger.warning(
                "[federation] narrative retriever failed for user=%r: %s; "
                "falling back to recency slice",
                raw_user_id, exc,
            )
            ranked = None

        if ranked:
            ids = [mid for (mid, _score) in ranked]
            import sqlite3 as _sqlite3
    import nima_core.config as _cfg
    conn = _sqlite3.connect(str(_cfg.NIMA_DB_PATH))
            try:
                id_placeholders = ",".join("?" * len(ids))
                ns_placeholders = ",".join("?" * len(namespaces))
                hydrated = conn.execute(
                    f"SELECT id, text, created_at, origin_node "  # noqa: S608
                    f"FROM memory_nodes "
                    f"WHERE id IN ({id_placeholders}) "
                    f"  AND namespace IN ({ns_placeholders}) "
                    f"  AND is_ghost = 0 "
                    f"  AND created_at >= ?",
                    (*ids, *namespaces, since_ts),
                ).fetchall()
            finally:
                conn.close()
            row_by_id = {r[0]: r for r in hydrated}
            rows = [row_by_id[mid] for mid in ids if mid in row_by_id]

    if not rows:
        # Either: no query, retriever failed (ranked is None), or
        # query returned zero rows after filtering. Fall through to
        # the recency slice so the caller still gets an arc.
        import sqlite3 as _sqlite3
    import nima_core.config as _cfg
    conn = _sqlite3.connect(str(_cfg.NIMA_DB_PATH))
        try:
            placeholders = ",".join("?" * len(namespaces))
            rows = conn.execute(
                f"SELECT id, text, created_at, origin_node "  # noqa: S608
                f"FROM memory_nodes "
                f"WHERE namespace IN ({placeholders}) "
                f"  AND is_ghost = 0 "
                f"  AND created_at >= ? "
                f"ORDER BY created_at DESC LIMIT 500",
                (*namespaces, since_ts),
            ).fetchall()
        finally:
            conn.close()

    if not rows:
        record_narrative_event("insufficient_data")
        return _narrative_empty("insufficient_data")
```

- [ ] **Step 3.4: Run the two new tests**

Run: `pytest tests/federation/test_narrative.py -v -k query`
Expected: 2 passed.

- [ ] **Step 3.5: Run the full narrative test module**

Run: `pytest tests/federation/test_narrative.py -v`
Expected: 3 passed.

- [ ] **Step 3.6: Commit**

```bash
git add nima_core/federation/hub_endpoints.py tests/federation/test_narrative.py
git commit -m "feat(federation): /narrative query path + retriever fallback

Non-empty query runs the hub RRFRetriever, hydrates ids, and filters
to rows within the window. On retriever exception or empty result,
falls back to the recency slice so the caller still gets an arc.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 4: Error handling — synthesizer failure, namespace validation, window clamp, empty window, isolation

**Files:**
- Modify: `tests/federation/test_narrative.py` (six new tests)

The handler already implements all four behaviors (synthesizer try/except, JWT validation, clamp, empty-window → insufficient_data, namespace SQL filter). This task verifies them with tests.

- [ ] **Step 4.1: Write the six tests**

Append to `tests/federation/test_narrative.py`:

```python
def test_narrative_empty_window(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    # All rows are older than 7 days.
    for i in range(5):
        _seed(db, f"old memory {i}", "alice", "leaf-a", now - (10 + i) * day)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "insufficient_data"
    assert body["arc_type"] == "insufficient_data"
    assert body["beats"] == []


def test_narrative_window_clamp_upper(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    for i in range(5):
        _seed(db, f"m{i}", "alice", "leaf-a", now - i * 86400)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 10000},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200  # clamped to 90 silently


def test_narrative_window_clamp_lower(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    _seed(db, "m0", "alice", "leaf-a", now - 10)  # within 1-day window

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 0},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200  # clamped to 1 silently


def test_narrative_namespace_isolation(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(4):
        _seed(db, f"alice memory {i}", "alice", "leaf-a", now - i * day)
    for i in range(4):
        _seed(db, f"bob memory {i}", "bob", "leaf-b", now - i * day)

    token = _make_token(priv, sub="alice")
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "leaf-b" not in body["beats_by_origin"]
    for beat in body["beats"]:
        assert "bob memory" not in beat["summary"]


def test_narrative_jwt_validation_malformed_groups(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)

    token = sign_jwt(
        {
            "iss": "nima-hub",
            "sub": "alice",
            "user_id": "alice",
            "groups": "sales",  # wrong shape — bare string
            "exp": int(time.time()) + 60,
            "jti": "bad-1",
        },
        priv,
    )
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_narrative_synthesizer_failure_is_hub_degraded(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.dream.temporal_narrative as tn_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(4):
        _seed(db, f"m{i}", "alice", "leaf-a", now - i * day)

    def _boom(self, memories, topic=None, force=False):
        raise RuntimeError("synthetic synth failure")

    monkeypatch.setattr(
        tn_mod.TemporalNarrativeSynthesizer, "synthesize", _boom
    )

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["federation_status"] == "hub-degraded"
    assert body["beats"] == []
    assert body["key_insight"] == "Narrative synthesis temporarily unavailable."
```

- [ ] **Step 4.2: Run the narrative test module**

Run: `pytest tests/federation/test_narrative.py -v`
Expected: 9 passed (3 from Tasks 2–3 + 6 new).

- [ ] **Step 4.3: Commit**

```bash
git add tests/federation/test_narrative.py
git commit -m "test(federation): /narrative error handling + clamp + isolation

Six new integration tests: empty window, upper/lower window clamp,
namespace isolation (alice cannot see bob's rows), malformed JWT
groups claim → 403, synthesizer exception → hub-degraded 200.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 5: beats_by_origin + metrics integration

**Files:**
- Modify: `tests/federation/test_narrative.py` (two new tests)

Both behaviors are already implemented in the handler (Task 2's `_narrative_impl`). This task locks them in with tests that would catch regressions.

- [ ] **Step 5.1: Write the tests**

Append to `tests/federation/test_narrative.py`:

```python
def test_narrative_beats_by_origin_counts(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    db = cfg_mod.NIMA_DB_PATH

    now = int(time.time())
    day = 86400
    for i in range(3):
        _seed(db, f"a {i}", "alice", "leaf-a", now - i * day)
    for i in range(2):
        _seed(db, f"b {i}", "alice", "leaf-b", now - i * day)

    token = _make_token(priv)
    resp = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["beats_by_origin"] == {"leaf-a": 3, "leaf-b": 2}


def test_narrative_metrics_counter_bumps(tmp_path, monkeypatch):
    client, priv, _pub = _build_test_app(tmp_path, monkeypatch)
    import nima_core.config as cfg_mod
    import nima_core.federation.metrics as metrics_mod
    db = cfg_mod.NIMA_DB_PATH

    metrics_mod._reset_for_tests()

    now = int(time.time())
    day = 86400
    for i in range(4):
        _seed(db, f"m{i}", "alice", "leaf-a", now - i * day)

    token = _make_token(priv)

    # Call 1: happy path → hub
    r1 = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 200
    assert r1.json()["federation_status"] == "hub"

    # Call 2: namespace "bob" has no rows → insufficient_data
    token_bob = _make_token(priv, sub="bob")
    r2 = client.post(
        "/federation/narrative",
        json={"window_days": 7},
        headers={"Authorization": f"Bearer {token_bob}"},
    )
    assert r2.status_code == 200
    assert r2.json()["federation_status"] == "insufficient_data"

    scrape = client.get(
        "/federation/metrics",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scrape.status_code == 200
    snap = scrape.json()
    assert snap["federation_narrative_requests_total"]["hub"] >= 1
    assert snap["federation_narrative_requests_total"]["insufficient_data"] >= 1
    assert snap["federation_narrative_latency_ms"]["samples"] >= 2
```

- [ ] **Step 5.2: Run the tests**

Run: `pytest tests/federation/test_narrative.py -v`
Expected: 11 passed.

- [ ] **Step 5.3: Run the full federation suite**

Run: `pytest tests/federation/ -v`
Expected: all tests pass (existing + 11 new narrative tests).

- [ ] **Step 5.4: Commit**

```bash
git add tests/federation/test_narrative.py
git commit -m "test(federation): /narrative beats_by_origin + metrics integration

Two tests locking in beats_by_origin counts per origin_node and
end-to-end metrics counter / latency ring buffer wiring for the
narrative endpoint.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Task 6: Final verification

- [ ] **Step 6.1: Run the full federation test module**

Run: `pytest tests/federation/ -v`
Expected: all federation tests pass. Narrative test count: 11.

- [ ] **Step 6.2: Run the full test suite**

Run: `pytest tests/ -x --tb=short`
Expected: no new failures. Pre-existing failures (e.g., `tests/mcp/test_dedup_end_to_end.py` teardown ordering issue documented in the dedup PR) are allowed and should be called out in the final report, not fixed here.

- [ ] **Step 6.3: Verify endpoint route is registered**

Run:

```bash
python -c "
from nima_core.federation.hub_endpoints import router
paths = sorted(getattr(r, 'path', '') for r in router.routes)
assert '/federation/narrative' in paths, f'narrative route missing: {paths}'
print('OK:', '/federation/narrative')
"
```

Expected: `OK: /federation/narrative`

- [ ] **Step 6.4: Manual smoke test — import and call**

Run:

```bash
python -c "
import sqlite3, tempfile, time
from nima_core.federation.hub_endpoints import (
    NarrativeRequest, _narrative_impl
)
import nima_core.config as cfg_mod
import nima_core.federation.metrics as m
import nima_core.dream.temporal_narrative as tn

with tempfile.NamedTemporaryFile(suffix='.db') as f:
    conn = sqlite3.connect(f.name)
    conn.executescript('''
        CREATE TABLE memory_nodes (
            id INTEGER PRIMARY KEY,
            namespace TEXT,
            text TEXT,
            embedding BLOB,
            created_at INTEGER,
            origin_node TEXT,
            origin_local_id INTEGER,
            federation_sync_status TEXT DEFAULT 'local',
            is_ghost INTEGER DEFAULT 0
        );
    ''')
    now = int(time.time())
    for i in range(5):
        conn.execute(
            'INSERT INTO memory_nodes (namespace, text, created_at, origin_node, is_ghost) '
            'VALUES (?, ?, ?, ?, 0)',
            ('alice', f'smoke {i}', now - i*86400, 'leaf-a'),
        )
    conn.commit()
    conn.close()

    cfg_mod.NIMA_DB_PATH = f.name
    m._reset_for_tests()
    tn._llm_narrative = lambda beats, arc_type: 'smoke test narrative'

    claims = {'sub': 'alice', 'user_id': 'alice', 'groups': []}
    resp = _narrative_impl(NarrativeRequest(window_days=7), claims)
    assert resp.federation_status == 'hub', resp.federation_status
    assert len(resp.beats) >= 3
    assert resp.beats_by_origin == {'leaf-a': 5}
    print('OK:', resp.arc_type, resp.duration_days, resp.key_insight)
"
```

Expected: `OK: <arc_type> <duration> smoke test narrative`

- [ ] **Step 6.5: Confirm clean working tree**

Run: `git status && git log --oneline -8`
Expected: clean working tree; last 5 commits are the narrative commits from Tasks 1-5 on top of `feat/federation-narrative`.

---

## Self-Review Checklist

1. **Spec coverage:**
   - `NarrativeRequest` / `NarrativeBeatResponse` / `NarrativeResponse` (spec §Components) → Task 2 ✓
   - JWT validation + namespace derivation + window clamp (spec §Components steps 1–3) → Task 2 ✓
   - Recency slice SQL (spec §Components step 4a) → Task 2 ✓
   - Query slice RRF + hydration + `since_ts` filter (spec §Components step 4b) → Task 3 ✓
   - Retriever failure falls back to recency (spec §Error Handling) → Task 3 ✓
   - Synthesizer failure → hub-degraded (spec §Error Handling) → Task 2 handler + Task 4 test ✓
   - Window clamp [1, 90] (spec §Error Handling) → Task 2 handler + Task 4 tests 2 & 3 ✓
   - Empty namespace / empty window → insufficient_data (spec §Error Handling) → Task 2 handler + Task 4 test 1 ✓
   - `beats_by_origin` counter (spec §Data Flow) → Task 2 handler + Task 5 test ✓
   - `federation_narrative_requests_total{status}` + latency ring buffer (spec §Metrics) → Task 1 ✓
   - `NarrativeTimer` + `record_narrative_event` helpers (spec §Metrics) → Task 1 ✓
   - Spec §Testing 10 cases → covered across Tasks 2, 3, 4, 5 with 11 tests total (upper- and lower-clamp split into two tests; retriever-failure added as a separate integration test).

2. **Placeholder scan:** none — every step has exact code, commands, and expected output.

3. **Type consistency:** `NarrativeRequest`, `NarrativeResponse`, `NarrativeBeatResponse`, `_narrative_impl`, `_narrative_empty`, `record_narrative_event`, `NarrativeTimer` names are identical across Task 1, Task 2, Task 3, and the test files. `federation_status` string literals (`"hub"`, `"hub-degraded"`, `"insufficient_data"`) match across handler code, metrics counters, and test assertions.
