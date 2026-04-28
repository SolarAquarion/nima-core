"""Hub-side NER polling worker.

Drains ``memory_nodes`` rows with ``ner_status='pending'`` and writes their
extracted entities/relations into the Apache AGE knowledge graph. Uses
``FOR UPDATE SKIP LOCKED`` so multiple worker instances can coexist without
double-processing the same row.

Each memory is handled in two separate transactions:

  1. AGE graph writes (Memory/HubNode/Entity vertices + MENTIONS/AUTHORED_BY
     + relation edges) on a single AGE-primed connection, commit.
  2. ``UPDATE memory_nodes SET ner_status='enriched'`` on a fresh plain
     connection, commit.

If the status update fails the graph data is already persisted; idempotent
MERGE semantics mean the next poll will re-process the row without creating
duplicates. Conversely, if the AGE write fails, the row stays at
``ner_status='pending'`` and the next poll retries it.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional

from nima_core.cognition.ner_extractor import NERExtractor
from nima_core.cognition.ontology import NIMA_ONTOLOGY
from nima_core.federation import pg_graph
from nima_core.federation.pg_storage import _PGConn
from nima_core.storage.status_constants import NERStatus

logger = logging.getLogger(__name__)

_IDLE_SLEEP_SECS = 300.0
_BUSY_SLEEP_SECS = 2.0


class HubNERWorker:
    """Background thread that runs NER over hub-synced memories."""

    def __init__(self, batch_size: Optional[int] = None):
        if batch_size is None:
            from nima_core.config import NIMA_HUB_NER_BATCH_SIZE
            batch_size = NIMA_HUB_NER_BATCH_SIZE
        self._batch_size = max(1, int(batch_size))
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._extractor: Optional[NERExtractor] = None
        self._listener: Optional[Any] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.run, name="hub-ner-worker", daemon=True
        )
        self._thread.start()
        logger.info("[hub-ner] worker started (batch_size=%d)", self._batch_size)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        logger.info("[hub-ner] worker stopped")

    # ── Main loop ─────────────────────────────────────────────────────────────

    def run(self) -> None:
        """Poll-and-process loop. Exits cleanly when stop_event is set."""
        # Open the NOTIFY listener on this thread — psycopg2 connections must
        # be used only from the thread that created them.
        try:
            from nima_core.federation.pg_listener import PGListener
            self._listener = PGListener("nima_hub_ner")
            self._listener.open()
        except Exception as exc:
            logger.warning("[hub-ner] LISTEN setup failed (falling back to sleep-poll): %s", exc)
            self._listener = None

        try:
            self._extractor = NERExtractor()
        except Exception as exc:
            logger.error("[hub-ner] failed to init NERExtractor: %s", exc)
            return
        finally:
            pass

        try:
            while not self._stop_event.is_set():
                try:
                    processed = self._drain_batch()
                except Exception as exc:
                    logger.warning("[hub-ner] batch failed: %s", exc)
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
                # Listener became unhealthy mid-wait — try to reconnect.
                try:
                    self._listener.close()
                    self._listener.open()
                except Exception:
                    pass
        else:
            self._stop_event.wait(timeout=_IDLE_SLEEP_SECS)

    # ── Batch processing ──────────────────────────────────────────────────────

    def _drain_batch(self) -> int:
        """Claim and process a batch of pending memories.

        Returns the number of rows processed (0 means the queue was empty).
        """
        # Step 1: claim rows with FOR UPDATE SKIP LOCKED inside one
        # transaction so competing workers don't see the same IDs.
        claimed: list = []
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id, text, namespace, origin_node "
                    "FROM public.memory_nodes "
                    "WHERE ner_status = %s AND is_ghost = 0 "
                    "LIMIT %s "
                    "FOR UPDATE SKIP LOCKED",
                    (NERStatus.PENDING, self._batch_size),
                )
                claimed = list(cur.fetchall())
                # Mark as 'in_progress' so a second worker thread within
                # the same process (or another hub replica) skips them.
                if claimed:
                    ids = [r[0] for r in claimed]
                    placeholders = ",".join("%s" for _ in ids)
                    cur.execute(
                        f"UPDATE public.memory_nodes "
                        f"SET ner_status=%s "
                        f"WHERE id IN ({placeholders})",
                        [NERStatus.IN_PROGRESS] + ids,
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
            hub_id, text, namespace, origin_node = row
            try:
                self._process_memory(int(hub_id), text, namespace, origin_node)
            except Exception as exc:
                # Per-memory isolation: one bad row cannot stop the batch.
                # Reset to 'pending' so transient failures retry on next poll
                # rather than becoming permanent errors requiring manual reset.
                logger.warning(
                    "[hub-ner] memory id=%s failed: %s", hub_id, exc
                )
                self._mark_status(int(hub_id), NERStatus.PENDING)
            processed_ids.add(int(hub_id))

        # Requeue any rows we claimed but didn't process due to early stop —
        # otherwise they'd remain stuck in 'in_progress' status.
        unprocessed = [int(r[0]) for r in claimed if int(r[0]) not in processed_ids]
        if unprocessed:
            self._requeue_ids(unprocessed)

        return len(claimed)

    def _requeue_ids(self, ids: list) -> None:
        """Reset in_progress rows back to pending (e.g. on early stop)."""
        if not ids:
            return
        try:
            with _PGConn() as conn:
                cur = conn.cursor()
                try:
                    placeholders = ",".join("%s" for _ in ids)
                    cur.execute(
                        f"UPDATE public.memory_nodes SET ner_status=%s "
                        f"WHERE id IN ({placeholders}) AND ner_status=%s",
                        [NERStatus.PENDING] + ids + [NERStatus.IN_PROGRESS],
                    )
                    conn.commit()
                finally:
                    cur.close()
        except Exception as exc:
            logger.warning("[hub-ner] requeue_ids failed: %s", exc)

    # ── Per-memory pipeline ───────────────────────────────────────────────────

    def _process_memory(
        self, hub_id: int, text: str, namespace, origin_node
    ) -> None:
        """Extract entities/relations and write them to AGE; mark enriched."""
        if not text or not str(text).strip():
            self._mark_status(hub_id, NERStatus.ENRICHED)
            return

        assert self._extractor is not None
        try:
            ner_result = self._extractor.extract(str(text), NIMA_ONTOLOGY)
        except Exception as exc:
            # Transient LLM failure — leave at 'pending' for retry on next poll.
            logger.warning("[hub-ner] extract failed for id=%d: %s", hub_id, exc)
            self._mark_status(hub_id, NERStatus.PENDING)
            return

        entities = ner_result.get("entities", []) or []
        relations = ner_result.get("relations", []) or []

        # NERExtractor swallows LLM/JSON errors and returns an empty payload.
        # Treat that as a transient failure so the row retries rather than
        # permanently losing graph data.
        if not entities and not relations:
            logger.warning("[hub-ner] extract returned empty payload for id=%d; requeueing", hub_id)
            self._mark_status(hub_id, NERStatus.PENDING)
            return

        # Step 1: AGE writes — one transaction.
        # Collect inventory tuples during the loop so we can mirror them
        # into entity_inventory AFTER the AGE transaction commits.  Calling
        # upsert_entity_inventory inside the AGE transaction would create
        # orphaned inventory rows if the AGE commit later fails.
        inventory_tuples: list = []
        try:
            with pg_graph._age_conn() as conn:
                try:
                    pg_graph.upsert_memory_vertex(
                        conn, hub_id, namespace, origin_node
                    )
                    if origin_node:
                        pg_graph.upsert_hub_node_vertex(conn, str(origin_node))
                        pg_graph.link_memory_to_hub_node(
                            conn, hub_id, str(origin_node)
                        )
                    for ent in entities:
                        name = str(ent.get("name", "")).strip()
                        etype = str(ent.get("type", "Entity")).strip() or "Entity"
                        if not name:
                            continue
                        confidence = float(ent.get("confidence", 1.0) or 1.0)
                        pg_graph.upsert_entity_vertex(
                            conn, name, etype, namespace=str(namespace or "")
                        )
                        pg_graph.link_memory_to_entity(
                            conn, hub_id, name, etype, confidence
                        )
                        inventory_tuples.append(
                            (
                                str(name).lower().strip(),
                                etype,
                                str(namespace or ""),
                            )
                        )
                    # Build a lookup for entity types so relation edges link
                    # to the same Entity vertices we just upserted.
                    type_by_name = {
                        str(e.get("name", "")).strip().lower(): str(
                            e.get("type", "Entity")
                        ).strip()
                        or "Entity"
                        for e in entities
                        if e.get("name")
                    }
                    for rel in relations:
                        source = str(rel.get("source", "")).strip()
                        target = str(rel.get("target", "")).strip()
                        relation = str(rel.get("type", "RELATED_TO")).strip()
                        fact = str(rel.get("fact", "") or "")
                        if not source or not target or not relation:
                            continue
                        stype = type_by_name.get(source.lower(), "Entity")
                        ttype = type_by_name.get(target.lower(), "Entity")
                        try:
                            pg_graph.upsert_relation_edge(
                                conn, source, stype, target, ttype, relation, fact
                            )
                        except ValueError as verr:
                            logger.debug(
                                "[hub-ner] skipping bad relation %r→%r [%s]: %s",
                                source, target, relation, verr,
                            )
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        except Exception as exc:
            # Transient PG/AGE failure — leave at 'pending' for retry on next poll.
            # NOTE: if the AGE extension is removed from PG mid-flight, writes will
            # keep failing here and the worker stops writing graph edges for all
            # subsequent rows. There is no auto-recovery — the operator must
            # reinstall AGE and restart the hub process to resume graph writes.
            logger.warning(
                "[hub-ner] AGE write failed for id=%d: %s", hub_id, exc
            )
            self._mark_status(hub_id, NERStatus.PENDING)
            return

        # Step 1b: mirror entities into plain-PG inventory now that the AGE
        # transaction has committed successfully.  Best-effort: a failure here
        # should not block the ner_status flip.
        # Deduplicate by (name, type) — NER may return duplicate mentions of
        # the same entity, but AGE MERGE creates only one vertex; without
        # deduplication each duplicate would increment mention_count again.
        seen: set = set()
        deduped: list = []
        for tup in inventory_tuples:
            key = (tup[0], tup[1])
            if key not in seen:
                seen.add(key)
                deduped.append(tup)
        for inv_name, inv_type, inv_ns in deduped:
            try:
                pg_graph.upsert_entity_inventory(inv_name, inv_type, inv_ns)
            except Exception as exc:
                logger.warning(
                    "[hub-ner] inventory mirror failed for %r: %s", inv_name, exc
                )

        # Step 2: flip ner_status in a separate plain PG transaction.
        # If this fails, AGE data is already there — next poll will
        # re-process via idempotent MERGE.
        self._mark_status(hub_id, NERStatus.ENRICHED)

    def _mark_status(self, hub_id: int, status: str, retries: int = 3) -> None:
        for attempt in range(1, retries + 1):
            try:
                with _PGConn() as conn:
                    cur = conn.cursor()
                    try:
                        cur.execute(
                            "UPDATE public.memory_nodes "
                            "SET ner_status = %s WHERE id = %s",
                            (status, hub_id),
                        )
                        conn.commit()
                    finally:
                        cur.close()
                return
            except Exception as exc:
                logger.warning(
                    "[hub-ner] mark_status(id=%d, %s) attempt %d/%d failed: %s",
                    hub_id, status, attempt, retries, exc,
                )
                if attempt < retries:
                    time.sleep(0.5 * attempt)
        # All retries exhausted — row stays in_progress; operator must intervene.
        logger.error(
            "[hub-ner] mark_status(id=%d, %s) failed after %d attempts — row may be stuck",
            hub_id, status, retries,
        )
