"""Hub-side embedding backfill worker.

Drains ``memory_nodes`` rows where ``embedding IS NULL`` and writes the
Ollama-generated vector back to the row.  Uses ``FOR UPDATE SKIP LOCKED``
to claim IDs under lock; the lock is released when the claim transaction
commits. Embedding + UPDATE happen afterward on a fresh connection.

This means there is a small race window between claim-commit and the final
UPDATE in which a second worker could re-claim the same rows. That is
**benign** here because embedding is idempotent: the same text always
produces the same vector, so the second worker's UPDATE is a redundant
no-op overwrite with an identical value.

Rows that fail embedding (Ollama unreachable, empty text, etc.) are left
with ``embedding=NULL`` and retried on the next poll cycle — no permanent
error state, since the failure is typically transient.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Optional

import requests as _requests

from nima_core.federation.pg_storage import _PGConn, _binary_to_pg_vector

logger = logging.getLogger(__name__)

_IDLE_SLEEP_SECS = 60.0
_BUSY_SLEEP_SECS = 2.0


def _embed_text(text: str) -> Optional[list]:
    """Return a float-list embedding from Ollama, or None on failure."""
    ollama_url = os.environ.get("NIMA_OLLAMA_BASE_URL", "http://localhost:11434")
    model = os.environ.get("NIMA_OLLAMA_MODEL", "nomic-embed-text:latest")
    try:
        resp = _requests.post(
            f"{ollama_url}/api/embeddings",
            json={"model": model, "prompt": text},
            timeout=30,
        )
        resp.raise_for_status()
        vec = resp.json().get("embedding", [])
        if not vec:
            return None
        if len(vec) != 768:
            raise ValueError(
                f"embedding dimension mismatch: expected 768, got {len(vec)}. "
                "Check NIMA_OLLAMA_MODEL — the configured model must produce 768-dim vectors."
            )
        return vec
    except Exception as exc:
        logger.warning("[hub-embed] Ollama embedding failed: %s", exc)
        return None


class HubEmbeddingWorker:
    """Background thread that fills NULL embeddings on hub memory_nodes."""

    def __init__(self, batch_size: int = 20):
        self._batch_size = max(1, int(batch_size))
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._listener: Optional[Any] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.run, name="hub-embed-worker", daemon=True
        )
        self._thread.start()
        logger.info("[hub-embed] worker started (batch_size=%d)", self._batch_size)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        logger.info("[hub-embed] worker stopped")

    # ── Main loop ─────────────────────────────────────────────────────────────

    def run(self) -> None:
        # Open the NOTIFY listener on this thread — psycopg2 connections must
        # be used only from the thread that created them.
        try:
            from nima_core.federation.pg_listener import PGListener
            self._listener = PGListener("nima_hub_embed")
            self._listener.open()
        except Exception as exc:
            logger.warning("[hub-embed] LISTEN setup failed (falling back to sleep-poll): %s", exc)
            self._listener = None

        try:
            while not self._stop_event.is_set():
                try:
                    processed = self._drain_batch()
                except Exception as exc:
                    logger.warning("[hub-embed] batch failed: %s", exc)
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
        """Claim IDs under lock, then embed+store each on a fresh connection.

        The SELECT ... FOR UPDATE SKIP LOCKED row lock is released when the
        claim transaction commits below. Processing happens afterward on a
        separate connection so we don't hold the row lock during the Ollama
        HTTP call (which can take up to 30s and would otherwise exhaust the
        pool). The trade-off is a small race window in which another worker
        could re-claim the same rows before we write the embedding — that is
        benign because the UPDATE is idempotent (same text → same vector).
        """
        claimed: list = []
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id, text FROM public.memory_nodes "
                    "WHERE embedding IS NULL AND is_ghost = 0 "
                    "LIMIT %s FOR UPDATE SKIP LOCKED",
                    (self._batch_size,),
                )
                claimed = list(cur.fetchall())
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()

        if not claimed:
            return 0

        for hub_id, text in claimed:
            if self._stop_event.is_set():
                break
            if not text or not str(text).strip():
                # Write a zero-vector so this row exits the NULL-embedding queue
                # and never re-enters. Blank memories cannot be embedded.
                self._write_zero_vector(int(hub_id))
                continue
            try:
                self._embed_and_store(int(hub_id), str(text))
            except Exception as exc:
                logger.warning("[hub-embed] id=%s failed: %s", hub_id, exc)

        return len(claimed)

    _ZERO_VECTOR = "[" + ",".join(["0.0"] * 768) + "]"

    def _write_zero_vector(self, hub_id: int) -> None:
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    "UPDATE public.memory_nodes SET embedding = %s::vector WHERE id = %s",
                    (self._ZERO_VECTOR, hub_id),
                )
                conn.commit()
            except Exception as exc:
                conn.rollback()
                logger.warning("[hub-embed] zero-vector write failed for id=%s: %s", hub_id, exc)
            finally:
                cur.close()

    def _embed_and_store(self, hub_id: int, text: str) -> None:
        vec = _embed_text(text)
        if vec is None:
            return
        query_pg = "[" + ",".join(str(v) for v in vec) + "]"
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    "UPDATE public.memory_nodes SET embedding = %s::vector WHERE id = %s",
                    (query_pg, hub_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                cur.close()
