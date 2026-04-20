"""Hub-side entity resolution polling worker.

Drains ``entity_resolution_pairs`` rows with ``status='pending'`` and
decides whether to auto-merge, flag for review, or reject each candidate
pair. Scoring combines the trigram similarity that seeded the pair with
three additional signals:

  - Token-Jaccard on the names (post-honorific-strip).
  - Prefix containment (one name's token set is a subset of the other).
  - Graph proximity (shared Memory mentions via AGE).

Thresholds are configurable via ``NIMA_HUB_ER_THRESHOLD_AUTO`` and
``NIMA_HUB_ER_THRESHOLD_REVIEW``. Auto-merge re-points AGE edges using
:func:`entity_merge.merge_entities` inside a single AGE transaction,
then updates ``entity_inventory.canonical_id`` so the alias row is
excluded from future candidate enqueues.

Uses ``FOR UPDATE SKIP LOCKED`` to claim pairs so multiple worker
instances can coexist without double-processing the same row.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, List, Optional, Tuple

from nima_core.federation import entity_merge, pg_graph
from nima_core.federation.pg_graph import _age_conn
from nima_core.federation.pg_storage import _PGConn

logger = logging.getLogger(__name__)

_IDLE_SLEEP_SECS = 900.0
_BUSY_SLEEP_SECS = 5.0

# Small-word blocklist stripped from name token sets before comparing.
_HONORIFICS = {
    "mr", "mrs", "ms", "dr", "sr", "jr", "prof", "the", "a", "an", "of",
}


# ── Pure-Python scoring helpers ──────────────────────────────────────────────


def _token_jaccard(a: str, b: str) -> float:
    """Jaccard similarity of name tokens after stripping honorifics."""
    ta = set(str(a).lower().split()) - _HONORIFICS
    tb = set(str(b).lower().split()) - _HONORIFICS
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _prefix_contain(a: str, b: str) -> float:
    """1.0 if one token set contains the other, else 0.0."""
    ta = set(str(a).lower().split()) - _HONORIFICS
    tb = set(str(b).lower().split()) - _HONORIFICS
    if not ta or not tb:
        return 0.0
    return 1.0 if ta <= tb or tb <= ta else 0.0


def _graph_proximity(
    name_a: str, type_a: str, name_b: str, type_b: str
) -> float:
    """Shared-mention ratio normalized by the smaller endpoint's count."""
    shared, ca, cb = pg_graph.get_entity_shared_memories(
        name_a, type_a, name_b, type_b
    )
    denom = min(ca, cb)
    if denom == 0:
        return 0.0
    return float(shared) / float(denom)


def _combined_score(trgm: float, token: float, prefix: float, graph: float) -> float:
    """Weighted combination of the four similarity signals."""
    return 0.40 * float(trgm) + 0.25 * float(token) + 0.10 * float(prefix) + 0.25 * float(graph)


# ── Worker ───────────────────────────────────────────────────────────────────


class HubEntityResolver:
    """Background thread that resolves candidate entity-pair rows."""

    def __init__(
        self,
        batch_size: Optional[int] = None,
        threshold_auto: Optional[float] = None,
        threshold_review: Optional[float] = None,
    ):
        if batch_size is None:
            from nima_core.config import NIMA_HUB_ER_BATCH_SIZE
            batch_size = NIMA_HUB_ER_BATCH_SIZE
        if threshold_auto is None:
            from nima_core.config import NIMA_HUB_ER_THRESHOLD_AUTO
            threshold_auto = NIMA_HUB_ER_THRESHOLD_AUTO
        if threshold_review is None:
            from nima_core.config import NIMA_HUB_ER_THRESHOLD_REVIEW
            threshold_review = NIMA_HUB_ER_THRESHOLD_REVIEW
        self._batch_size = max(1, int(batch_size))
        self._threshold_auto = float(threshold_auto)
        self._threshold_review = float(threshold_review)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._listener: Optional[Any] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.run, name="hub-entity-resolver", daemon=True
        )
        self._thread.start()
        logger.info(
            "[hub-er] worker started (batch_size=%d, auto=%.2f, review=%.2f)",
            self._batch_size, self._threshold_auto, self._threshold_review,
        )

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        logger.info("[hub-er] worker stopped")

    # ── Main loop ─────────────────────────────────────────────────────────────

    def run(self) -> None:
        """Poll-and-process loop. Exits cleanly when stop_event is set."""
        try:
            from nima_core.federation.pg_listener import PGListener
            self._listener = PGListener("nima_hub_er")
            self._listener.open()
        except Exception as exc:
            logger.warning(
                "[hub-er] LISTEN setup failed (falling back to sleep-poll): %s", exc
            )
            self._listener = None

        try:
            while not self._stop_event.is_set():
                try:
                    processed = self._drain_batch()
                except Exception as exc:
                    logger.warning("[hub-er] batch failed: %s", exc)
                    processed = 0

                if processed == 0:
                    self._wait_for_work()
                else:
                    self._stop_event.wait(timeout=_BUSY_SLEEP_SECS)
        finally:
            if self._listener is not None:
                self._listener.close()
                self._listener = None

    def _wait_for_work(self) -> None:
        """Wait for a NOTIFY or fall back to sleep-poll if listener is unavailable."""
        if self._listener is not None and self._listener.is_healthy:
            fired = self._listener.wait_or_stop(self._stop_event, _IDLE_SLEEP_SECS)
            if not fired and not self._stop_event.is_set() and not self._listener.is_healthy:
                try:
                    self._listener.close()
                    self._listener.open()
                except Exception:
                    pass
        else:
            self._stop_event.wait(timeout=_IDLE_SLEEP_SECS)

    # ── Batch processing ──────────────────────────────────────────────────────

    def _drain_batch(self) -> int:
        """Claim and process a batch of pending resolution pairs."""
        claimed: List[Tuple] = []
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT p.id, p.lo_id, p.hi_id, p.trgm_score, "
                    "       lo.name, lo.entity_type, lo.canonical_id, "
                    "       hi.name, hi.entity_type, hi.canonical_id "
                    "FROM entity_resolution_pairs p "
                    "JOIN entity_inventory lo ON lo.id = p.lo_id "
                    "JOIN entity_inventory hi ON hi.id = p.hi_id "
                    "WHERE p.status = 'pending' "
                    "ORDER BY p.trgm_score DESC NULLS LAST, p.id ASC "
                    "LIMIT %s "
                    "FOR UPDATE OF p SKIP LOCKED",
                    (self._batch_size,),
                )
                claimed = list(cur.fetchall())
                if claimed:
                    ids = [r[0] for r in claimed]
                    placeholders = ",".join("%s" for _ in ids)
                    cur.execute(
                        f"UPDATE entity_resolution_pairs "
                        f"SET status='in_progress' "
                        f"WHERE id IN ({placeholders})",
                        ids,
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()

        if not claimed:
            return 0

        processed_ids: set = set()
        for row in claimed:
            if self._stop_event.is_set():
                break
            (
                pair_id, lo_id, hi_id, trgm_score,
                lo_name, lo_type, lo_canon,
                hi_name, hi_type, hi_canon,
            ) = row
            try:
                self._process_pair(
                    int(pair_id), int(lo_id), int(hi_id),
                    float(trgm_score or 0.0),
                    str(lo_name), str(lo_type), lo_canon,
                    str(hi_name), str(hi_type), hi_canon,
                )
            except Exception as exc:
                logger.warning(
                    "[hub-er] pair id=%s (%s/%s) failed: %s",
                    pair_id, lo_name, hi_name, exc,
                )
                self._mark_pair_status(int(pair_id), "pending", reason=f"error: {exc}")
            processed_ids.add(int(pair_id))

        unprocessed = [int(r[0]) for r in claimed if int(r[0]) not in processed_ids]
        if unprocessed:
            self._requeue_ids(unprocessed)

        return len(claimed)

    def _requeue_ids(self, ids: List[int]) -> None:
        """Reset ``in_progress`` pair rows back to ``pending``."""
        if not ids:
            return
        try:
            with _PGConn() as conn:
                cur = conn.cursor()
                try:
                    placeholders = ",".join("%s" for _ in ids)
                    cur.execute(
                        f"UPDATE entity_resolution_pairs SET status='pending' "
                        f"WHERE id IN ({placeholders}) AND status='in_progress'",
                        ids,
                    )
                    conn.commit()
                finally:
                    cur.close()
        except Exception as exc:
            logger.warning("[hub-er] requeue_ids failed: %s", exc)

    # ── Per-pair pipeline ─────────────────────────────────────────────────────

    def _process_pair(
        self,
        pair_id: int,
        lo_id: int,
        hi_id: int,
        trgm_score: float,
        lo_name: str, lo_type: str, lo_canon,
        hi_name: str, hi_type: str, hi_canon,
    ) -> None:
        """Score a candidate pair and take the appropriate action."""
        # If either side has already been merged into a canonical row,
        # this pair is stale — mark superseded and move on.
        if lo_canon is not None or hi_canon is not None:
            self._mark_pair_status(
                pair_id, "superseded", reason="one side already merged"
            )
            return

        if lo_type != hi_type:
            # Blocking on entity_type already happens at enqueue time, but
            # belt-and-braces: cross-type pairs cannot be auto-merged.
            self._mark_pair_status(
                pair_id, "rejected", reason=f"type mismatch {lo_type}/{hi_type}"
            )
            return

        token = _token_jaccard(lo_name, hi_name)
        prefix = _prefix_contain(lo_name, hi_name)
        try:
            graph = _graph_proximity(lo_name, lo_type, hi_name, hi_type)
        except Exception as exc:
            logger.debug("[hub-er] graph_proximity failed for %r/%r: %s",
                         lo_name, hi_name, exc)
            graph = 0.0
        combined = _combined_score(trgm_score, token, prefix, graph)

        reason = (
            f"trgm={trgm_score:.3f} token={token:.3f} "
            f"prefix={prefix:.3f} graph={graph:.3f} combined={combined:.3f}"
        )

        if combined >= self._threshold_auto:
            # Re-read canonical_id fresh to catch concurrent merges since claim snapshot.
            # Use FOR UPDATE NOWAIT to serialize overlapping pair workers.
            try:
                with _PGConn() as conn:
                    cur = conn.cursor()
                    try:
                        cur.execute(
                            "SELECT id, canonical_id FROM entity_inventory "
                            "WHERE id IN (%s, %s) FOR UPDATE NOWAIT",
                            (lo_id, hi_id),
                        )
                        fresh = {int(r[0]): r[1] for r in cur.fetchall()}
                        conn.commit()  # release lock immediately
                    finally:
                        cur.close()
            except Exception as _nowait_exc:
                logger.debug(
                    "[hub-er] NOWAIT lock failed for pair %d, requeuing: %s",
                    pair_id, _nowait_exc,
                )
                self._mark_pair_status(pair_id, "pending", reason=f"lock contention: {_nowait_exc}")
                return
            if fresh.get(lo_id) is not None or fresh.get(hi_id) is not None:
                self._mark_pair_status(pair_id, "superseded", reason="concurrent merge detected")
                return

            # Prefer the inventory row with the higher mention_count as
            # canonical; fall back to lo_id on ties so the choice is
            # deterministic.
            canonical_id, canonical_name, canonical_type, alias_id, alias_name, alias_type = (
                self._pick_canonical(lo_id, lo_name, lo_type, hi_id, hi_name, hi_type)
            )
            ok = self._do_merge(
                alias_id, alias_name, alias_type,
                canonical_id, canonical_name, canonical_type,
            )
            if ok:
                self._mark_pair_status(
                    pair_id, "merged",
                    reason=reason + f" auto_merge→{canonical_id}",
                    combined_score=combined,
                )
            else:
                self._mark_pair_status(
                    pair_id, "pending",
                    reason=reason + " merge_failed_retry",
                    combined_score=combined,
                )
        elif combined >= self._threshold_review:
            self._mark_pair_status(
                pair_id, "review", reason=reason, combined_score=combined
            )
        else:
            self._mark_pair_status(
                pair_id, "rejected", reason=reason, combined_score=combined
            )

    def _pick_canonical(
        self,
        lo_id: int, lo_name: str, lo_type: str,
        hi_id: int, hi_name: str, hi_type: str,
    ) -> Tuple[int, str, str, int, str, str]:
        """Return (canonical_id, canonical_name, canonical_type, alias_id, alias_name, alias_type).

        Canonical = side with higher ``mention_count`` (ties broken by
        lower id). This keeps merges deterministic across runs and biases
        toward the more frequently seen spelling.
        """
        try:
            with _PGConn() as conn:
                cur = conn.cursor()
                try:
                    cur.execute(
                        "SELECT id, mention_count FROM entity_inventory "
                        "WHERE id IN (%s, %s) FOR UPDATE NOWAIT",
                        (lo_id, hi_id),
                    )
                    rows = {int(r[0]): int(r[1] or 0) for r in cur.fetchall()}
                    conn.commit()  # release lock immediately
                finally:
                    cur.close()
        except Exception as exc:
            logger.warning("[hub-er] _pick_canonical fetch failed, using defaults: %s", exc)
            # Fall through to deterministic tie-breaker; counts default to 0.
            rows = {}

        lo_count = rows.get(lo_id, 0)
        hi_count = rows.get(hi_id, 0)
        if hi_count > lo_count or (hi_count == lo_count and hi_id < lo_id):
            return (hi_id, hi_name, hi_type, lo_id, lo_name, lo_type)
        return (lo_id, lo_name, lo_type, hi_id, hi_name, hi_type)

    def _do_merge(
        self,
        alias_id: int, alias_name: str, alias_type: str,
        canonical_id: int, canonical_name: str, canonical_type: str,
    ) -> bool:
        """Perform AGE merge + inventory canonical-id update atomically per-store.

        Returns True on success, False if either store refused the merge.
        """
        # Step 1: AGE merge in one transaction.
        try:
            with _age_conn() as conn:
                try:
                    merged = entity_merge.merge_entities(
                        conn,
                        alias_name=alias_name,
                        alias_type=alias_type,
                        canonical_name=canonical_name,
                        canonical_type=canonical_type,
                    )
                    if not merged:
                        conn.rollback()
                        return False
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        except Exception as exc:
            logger.warning(
                "[hub-er] AGE merge failed %r→%r: %s",
                alias_name, canonical_name, exc,
            )
            return False

        # Step 2: flip canonical_id on the alias inventory row.
        try:
            with _PGConn() as conn:
                cur = conn.cursor()
                try:
                    cur.execute(
                        "UPDATE entity_inventory "
                        "SET canonical_id = %s, "
                        "    last_merged_at = extract(epoch from now())::bigint * 1000 "
                        "WHERE id = %s AND canonical_id IS NULL",
                        (canonical_id, alias_id),
                    )
                    if cur.rowcount != 1:
                        logger.warning(
                            "[hub-er] inventory UPDATE touched %d rows for alias_id=%s (expected 1)",
                            cur.rowcount, alias_id,
                        )
                        conn.rollback()
                        return False
                    conn.commit()
                finally:
                    cur.close()
        except Exception as exc:
            logger.warning(
                "[hub-er] inventory canonical_id update failed after AGE merge — "
                "AGE is ahead of inventory, pair may need manual resolution: %s", exc,
            )
            # AGE merge already committed; returning True prevents infinite
            # retry loop (merge_entities will return False on next attempt
            # since the alias is already gone).
            return True
        return True

    def _mark_pair_status(
        self,
        pair_id: int,
        status: str,
        reason: str = "",
        combined_score: Optional[float] = None,
        retries: int = 3,
    ) -> None:
        """Flip a pair row's status with retry on transient PG errors."""
        for attempt in range(1, retries + 1):
            try:
                with _PGConn() as conn:
                    cur = conn.cursor()
                    try:
                        cur.execute(
                            "UPDATE entity_resolution_pairs SET "
                            "  status = %s, "
                            "  decision_reason = %s, "
                            "  combined_score = COALESCE(%s, combined_score), "
                            "  decided_at = CASE WHEN %s IN ('pending','in_progress') "
                            "                    THEN decided_at "
                            "                    ELSE extract(epoch from now())::bigint * 1000 "
                            "               END "
                            "WHERE id = %s",
                            (status, reason, combined_score, status, pair_id),
                        )
                        conn.commit()
                    finally:
                        cur.close()
                return
            except Exception as exc:
                logger.warning(
                    "[hub-er] mark_pair_status(id=%d, %s) attempt %d/%d failed: %s",
                    pair_id, status, attempt, retries, exc,
                )
                if attempt < retries:
                    time.sleep(0.5 * attempt)
        logger.error(
            "[hub-er] mark_pair_status(id=%d, %s) failed after %d attempts",
            pair_id, status, retries,
        )
