"""Lightweight in-process metrics for the NIMA federation hub.

RFC §Phase 4 (PR5) calls for three hub-side signals. The names below
diverge slightly from the RFC draft because the original
``federation_sync_rows_pending`` gauge was ineffective as specified —
the hub's ``/ingest`` endpoint marks incoming rows ``'synced'``
immediately, so a ``WHERE federation_sync_status='pending'`` gauge
would always return zero. Renaming gives the operator the signal they
actually wanted: "how much has each leaf pushed to the hub?".

Signals:

- ``federation_hub_rows_by_origin{origin_node}`` — gauge, derived from
  ``memory_nodes`` at scrape time. Counts ALL non-ghost rows per
  ``origin_node`` (the leaf that pushed them). NULL origins roll up
  under ``"<local>"`` so rows ingested directly on the hub aren't
  silently dropped. Operators monitor this to confirm each leaf is
  actually pushing: the count should grow between scrapes on an
  active leaf, and stay flat on a quiet one. Query is backed by the
  ``(origin_node, origin_local_id)`` unique index from PR4 so it
  stays O(log n) as ``memory_nodes`` grows.
- ``federation_retrieve_latency_ms`` — timing, sampled into a small
  ring buffer so the scrape endpoint can report count / p50 / p95
  without pulling a histogram library.
- ``federation_auth_failures_total{reason}`` — counter, incremented by
  ``verify_federation_jwt`` on every 401/403 path with a short reason
  label (``missing_header``, ``revoked``, ``expired``, ``invalid``).

**Multi-process caveat**: counters and the latency ring buffer live
in in-process globals. The RFC's federation is a small cluster (one
hub process per deployment) so single-process is the intended
topology. If you deploy the hub behind Gunicorn / Uvicorn with
multiple workers, each worker will maintain its own counters and the
scrape endpoint will only reflect whichever worker served the
request. In that case either swap this module for a Prometheus
client with a shared collector, or stick to a single worker.

No Prometheus client dependency — the ``/federation/metrics`` endpoint
returns plain JSON. This module is the single place to swap if you
later want Prometheus wire format.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Union

_LOCK = threading.Lock()

# ── Counters ──────────────────────────────────────────────────────────

# federation_auth_failures_total{reason} — rolled up by reason string.
_auth_failures: Dict[str, int] = {}

# federation_retrieve_fallback_total{layer} — counts how many times each
# tier of the four-layer retrieve fallback chain was triggered. Layer
# labels are bounded: "rrf", "pg_vector", "pg_recent", "sqlite".
_retrieve_fallbacks: Dict[str, int] = {}

# federation_dedup_*_total — read-path dedup counters. All three are
# monotonic counters keyed by a short label so the snapshot stays
# cheap. Bumped by nima_core.federation.hub_endpoints.retrieve() on
# every collapse / missing-embedding / soft-failure event.
_dedup_counters: Dict[str, int] = {
    "collapsed": 0,
    "missing_embedding": 0,
    "exceptions": 0,
}

# ── Timings ───────────────────────────────────────────────────────────

# Ring buffer of recent /retrieve latencies in *milliseconds* (float).
# 512 samples is ~5 minutes at a modest query rate and is small enough
# to keep per-request overhead negligible.
_RETRIEVE_RING_SIZE = 512
_retrieve_latencies_ms: Deque[float] = deque(maxlen=_RETRIEVE_RING_SIZE)


def record_retrieve_fallback(layer: str) -> None:
    """Bump the retrieve-fallback counter for a specific tier.

    ``layer`` should be one of the bounded set:
    "rrf"       — RRF (vector + keyword + entity) path failed,
                  falling back to single-signal PG vector.
    "pg_vector" — PG vector search failed, falling back to PG recent.
    "pg_recent" — PG recent query failed, falling back to SQLite.
    "sqlite"    — SQLite fallback was served (total PG outage path).

    Unknown labels are still accepted so a new tier does not silently
    drop, but callers should use the bounded set above.
    """
    with _LOCK:
        _retrieve_fallbacks[layer] = _retrieve_fallbacks.get(layer, 0) + 1


def record_auth_failure(reason: str) -> None:
    """Bump the auth-failure counter for a specific reason label.

    ``reason`` should be a short, bounded-cardinality string — the RFC
    expects the set to stay inside {missing_header, revoked, expired,
    invalid}. An unexpected reason is still accepted so new failure
    paths don't silently drop.
    """
    with _LOCK:
        _auth_failures[reason] = _auth_failures.get(reason, 0) + 1


def record_retrieve_latency(latency_ms: float) -> None:
    """Append a /retrieve latency sample to the ring buffer."""
    with _LOCK:
        _retrieve_latencies_ms.append(float(latency_ms))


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


class RetrieveTimer:
    """Context manager that records its elapsed time on exit.

    Usage::

        with RetrieveTimer():
            ...  # work to measure

    Uses ``time.perf_counter`` so the sample is monotonic and immune
    to system clock adjustments mid-request.
    """

    __slots__ = ("_start",)

    def __enter__(self) -> "RetrieveTimer":
        self._start = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        elapsed_ms = (time.perf_counter() - self._start) * 1000.0
        record_retrieve_latency(elapsed_ms)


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


# ── NIMA retrieval pipeline metrics (PR: db-health-repair) ────────────
#
# Separate ring buffers for the retrieve() pipeline so operators can
# watch end-to-end latency AND per-signal breakdowns without pulling
# in a histogram library. Per-signal ring buffers are keyed by signal
# name and lazily created on first sample so we never allocate for
# signals that are disabled.

_NIMA_RETRIEVE_RING_SIZE = 512
_nima_retrieve_latencies_ms: Deque[float] = deque(maxlen=_NIMA_RETRIEVE_RING_SIZE)

_NIMA_SIGNAL_RING_SIZE = 256
_nima_signal_latencies_ms: Dict[str, Deque[float]] = {}
_nima_signal_orphans: Dict[str, int] = {}


def record_nima_retrieve_latency(latency_ms: float) -> None:
    """Append an end-to-end retrieve() latency sample (milliseconds)."""
    with _LOCK:
        _nima_retrieve_latencies_ms.append(float(latency_ms))


def record_nima_signal_latency(signal: str, latency_ms: float) -> None:
    """Append a per-signal latency sample (milliseconds).

    ``signal`` is the bounded set the retriever pipeline uses:
    vector, keyword, response_patterns, emotional, graph, hebbian.
    Unknown signal names are still accepted so a new pipeline signal
    does not silently drop.
    """
    with _LOCK:
        ring = _nima_signal_latencies_ms.get(signal)
        if ring is None:
            ring = deque(maxlen=_NIMA_SIGNAL_RING_SIZE)
            _nima_signal_latencies_ms[signal] = ring
        ring.append(float(latency_ms))


def record_nima_signal_orphaned(signal: str) -> None:
    """Increment the orphan counter for *signal*.

    A signal is orphaned when it exceeds the wall-clock budget in
    ``RRFRetriever._run_parallel`` and the caller returns without
    its result. The orphaned thread keeps running on the persistent
    pool; the caller never blocks.
    """
    with _LOCK:
        _nima_signal_orphans[signal] = _nima_signal_orphans.get(signal, 0) + 1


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


# ── Gauge helpers ─────────────────────────────────────────────────────

def hub_rows_by_origin(conn: Any) -> Dict[str, int]:
    """Count all non-ghost rows on the hub grouped by ``origin_node``.

    Called at scrape time by the /federation/metrics endpoint so the
    reported gauge is always fresh. ``origin_node IS NULL`` is rolled
    up under the ``"<local>"`` label so rows ingested directly on
    the hub aren't silently dropped.

    The GROUP BY runs against the ``(origin_node, origin_local_id)``
    unique index from PR4, so the query stays O(log n) as the hub
    fills up.
    """
    rows = conn.execute(
        "SELECT COALESCE(origin_node, '<local>') AS leaf, COUNT(*) "
        "FROM memory_nodes "
        "WHERE is_ghost = 0 "
        "GROUP BY leaf"
    ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


# ── Snapshot (for the /metrics endpoint) ──────────────────────────────

def _percentile(values: list, p: float) -> float:
    """Nearest-rank percentile over a sorted list. Empty -> 0.0."""
    if not values:
        return 0.0
    k = max(0, min(len(values) - 1, int(round((p / 100.0) * (len(values) - 1)))))
    return values[k]


def snapshot(conn: Any) -> Dict[str, Any]:
    """Build the JSON payload returned by /federation/metrics."""
    # Import locally so metrics.py has no module-level cycle with
    # db_health (which imports nothing from federation).
    from nima_core.config import NIMA_DB_PATH
    from nima_core.storage.db_health import DBHealthStatus, get_db_health

    with _LOCK:
        auth_failures = dict(_auth_failures)
        retrieve_fallbacks = dict(_retrieve_fallbacks)
        retrieve_samples = sorted(_retrieve_latencies_ms)
        dedup_counters = dict(_dedup_counters)
        narrative_counters = dict(_narrative_counters)
        narrative_samples = sorted(_narrative_latencies_ms)
        nima_retrieve_samples = sorted(_nima_retrieve_latencies_ms)
        nima_signal_samples = {
            sig: sorted(ring) for sig, ring in _nima_signal_latencies_ms.items()
        }
        nima_signal_orphans = dict(_nima_signal_orphans)

    rows_by_leaf = hub_rows_by_origin(conn)

    retrieve_summary: Dict[str, Union[int, float]] = {
        # samples is a count, not a measurement — keep it an integer
        # so downstream consumers don't have to special-case the type.
        "samples": len(retrieve_samples),
        "p50_ms": _percentile(retrieve_samples, 50),
        "p95_ms": _percentile(retrieve_samples, 95),
        "max_ms": retrieve_samples[-1] if retrieve_samples else 0.0,
    }

    # NIMA DB health + retrieve pipeline metrics
    nima_health = get_db_health(str(NIMA_DB_PATH))
    nima_health_int = {
        DBHealthStatus.OK: 1,
        DBHealthStatus.UNKNOWN: 0,
        DBHealthStatus.CORRUPT: -1,
    }[nima_health]

    nima_retrieve_summary = {
        "samples": len(nima_retrieve_samples),
        "p50_ms": _percentile(nima_retrieve_samples, 50),
        "p95_ms": _percentile(nima_retrieve_samples, 95),
        "p99_ms": _percentile(nima_retrieve_samples, 99),
        "max_ms": nima_retrieve_samples[-1] if nima_retrieve_samples else 0.0,
    }
    nima_signal_summary = {
        sig: {
            "samples": len(samples),
            "p50_ms": _percentile(samples, 50),
            "p95_ms": _percentile(samples, 95),
            "max_ms": samples[-1] if samples else 0.0,
        }
        for sig, samples in nima_signal_samples.items()
    }

    return {
        "federation_hub_rows_by_origin": rows_by_leaf,
        "federation_retrieve_latency_ms": retrieve_summary,
        "federation_auth_failures_total": auth_failures,
        "federation_retrieve_fallback_total": retrieve_fallbacks,
        "federation_dedup_collapsed_total": dedup_counters["collapsed"],
        "federation_dedup_missing_embedding_total": dedup_counters[
            "missing_embedding"
        ],
        "federation_dedup_exceptions_total": dedup_counters["exceptions"],
        "federation_narrative_requests_total": narrative_counters,
        "federation_narrative_latency_ms": {
            "samples": len(narrative_samples),
            "p50_ms": _percentile(narrative_samples, 50),
            "p95_ms": _percentile(narrative_samples, 95),
            "max_ms": narrative_samples[-1] if narrative_samples else 0.0,
        },
        # NIMA DB + retrieve pipeline observability
        "nima_db_integrity_status": nima_health_int,
        "nima_db_integrity_label": nima_health.value,
        "nima_retrieve_latency_ms": nima_retrieve_summary,
        "nima_signal_latency_ms": nima_signal_summary,
        "nima_signal_orphaned_total": nima_signal_orphans,
    }


def _reset_for_tests() -> None:
    """Clear all counters + samples. Tests only.

    Narrative counters are fully cleared and re-seeded with the three
    known status keys so any dynamically-added labels from prior tests
    (e.g., an unknown status passed to ``record_narrative_event``) do
    not leak into the next test.
    """
    with _LOCK:
        _auth_failures.clear()
        _retrieve_fallbacks.clear()
        _retrieve_latencies_ms.clear()
        for key in _dedup_counters:
            _dedup_counters[key] = 0
        _narrative_counters.clear()
        _narrative_counters.update({
            "hub": 0,
            "hub-degraded": 0,
            "insufficient_data": 0,
        })
        _narrative_latencies_ms.clear()
        _nima_retrieve_latencies_ms.clear()
        _nima_signal_latencies_ms.clear()
        _nima_signal_orphans.clear()
