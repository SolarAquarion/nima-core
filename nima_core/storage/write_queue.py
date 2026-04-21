"""
WriteQueue — single-writer-thread SQLite pattern.

One background thread owns the write connection and processes jobs
sequentially from a queue. Callers submit fn(conn) -> result; the
worker serializes execution with no threading locks or lock files.

This eliminates in-process write contention entirely — the single thread
IS the serializer. For cross-process coordination writer_lock() in
open.py still applies, but in-process code should use this instead of
with_writer_lock() from db_health.

Usage:
    from nima_core.storage.write_queue import get_write_queue

    q = get_write_queue(NIMA_DB_PATH)
    last_id = q.submit(lambda conn: conn.execute("INSERT ...").lastrowid)
    q.submit(lambda conn: (conn.execute("UPDATE ..."), conn.commit()))
"""

from __future__ import annotations

import logging
import os
import queue
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_SENTINEL = object()


class WriteQueue:
    """Process-wide single-writer-thread for NIMA's SQLite DB.

    Start once with ensure_started(db_path); submit write callables
    via submit(fn). The queue is a daemon thread and exits with the process.
    """

    def __init__(self) -> None:
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._db_path: Optional[str] = None
        self._start_lock = threading.Lock()
        self._submit_lock = threading.Lock()  # guards is_running check in submit
        self._shutdown = False  # atomic shutdown flag

    def ensure_started(self, db_path: "str | Path") -> None:
        """Start the writer thread if not already running."""
        # Normalize to realpath so equivalent paths (relative/abs/resolved)
        # compare equal and the singleton key is stable.
        db_path = os.path.realpath(str(db_path))
        with self._start_lock:
            if self._thread and self._thread.is_alive():
                if self._db_path != db_path:
                    logger.warning(
                        "WriteQueue already started for %s; ignoring %s",
                        self._db_path, db_path,
                    )
                return
            self._db_path = db_path
            self._shutdown = False
            self._ready.clear()
            t = threading.Thread(
                target=self._run,
                name="nima-write-queue",
                daemon=True,
            )
            t.start()
            self._thread = t
        if not self._ready.wait(timeout=10.0):
            raise RuntimeError(f"WriteQueue: writer thread failed to start within 10s for {db_path}")

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._shutdown)

    def submit(self, fn: Callable[[Any], Any], timeout: float = 30.0) -> Any:
        """Submit fn(conn) -> result. Blocks until complete; re-raises on error."""
        # Synchronized check to avoid enqueueing after stop() inserts sentinel
        with self._submit_lock:
            if not self.is_running:
                raise RuntimeError("WriteQueue not running — call ensure_started(db_path) first")
            fut: Future = Future()
            self._q.put((fn, fut))
        return fut.result(timeout=timeout)

    def stop(self) -> None:
        """Graceful shutdown — drains in-flight jobs then closes connection."""
        with self._start_lock:
            self._shutdown = True
            if self._thread and self._thread.is_alive():
                self._q.put(_SENTINEL)
                self._thread.join(timeout=10.0)

    def _run(self) -> None:
        from nima_core.storage.open import open_nima_db
        try:
            conn = open_nima_db(self._db_path)
        except Exception as exc:
            logger.error("WriteQueue: failed to open connection to %s: %s", self._db_path, exc)
            self._ready.set()
            return

        self._ready.set()
        logger.info("WriteQueue: writer thread ready — %s", self._db_path)

        while True:
            item = self._q.get()
            if item is _SENTINEL:
                break
            fn, fut = item
            try:
                result = fn(conn)
                fut.set_result(result)
            except Exception as exc:
                logger.error("WriteQueue: job raised %s: %s", type(exc).__name__, exc)
                try:
                    conn.rollback()
                except Exception:
                    pass
                fut.set_exception(exc)

        try:
            conn.close()
        except Exception:
            pass
        logger.info("WriteQueue: writer thread stopped")


# Module-level singletons keyed by canonical db_path — prevents silent
# writes to the wrong database when different paths resolve to the same file.
_QUEUES: dict[str, WriteQueue] = {}
_QUEUES_LOCK = threading.Lock()


def get_write_queue(db_path: "str | Path") -> WriteQueue:
    """Return the process-wide WriteQueue for db_path, starting it if needed."""
    canonical = os.path.realpath(str(db_path))
    with _QUEUES_LOCK:
        q = _QUEUES.get(canonical)
        if q is None:
            q = WriteQueue()
            _QUEUES[canonical] = q
        q.ensure_started(canonical)
        return q
