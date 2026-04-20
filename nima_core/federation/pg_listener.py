"""Dedicated PostgreSQL LISTEN connection for hub workers.

Opens a single long-lived connection (NOT from the shared pool) so that
LISTEN/NOTIFY semantics work correctly — psycopg2 requires the connection
to remain open and not be returned to a pool between notifications.

Thread-safety: open(), wait_or_stop(), and close() must all be called from
the same thread. Workers must call open() inside run(), not in start().
"""
from __future__ import annotations

import logging
import re
import select
import threading
import time
from typing import Optional

import psycopg2
from psycopg2 import sql

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT = 10
_CHANNEL_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class PGListener:
    """Wraps a dedicated psycopg2 connection subscribed to a NOTIFY channel.

    All methods must be called from the same thread that called open().

    Usage::

        listener = PGListener("nima_hub_ner")
        listener.open()
        while not stop_event.is_set():
            fired = listener.wait_or_stop(stop_event, timeout=300.0)
            if fired:
                process_batch()
        listener.close()
    """

    def __init__(self, channel: str) -> None:
        if not _CHANNEL_RE.match(channel):
            raise ValueError(
                f"Invalid LISTEN channel name {channel!r}: must match [a-z][a-z0-9_]{{0,62}}"
            )
        self._channel = channel
        self._conn: Optional[psycopg2.extensions.connection] = None
        self._healthy = False

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def open(self) -> None:
        """Open (or reopen) the dedicated listener connection."""
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        self._healthy = False

        from nima_core.federation.pg_storage import pg_connect_kwargs
        self._conn = psycopg2.connect(
            connect_timeout=_CONNECT_TIMEOUT,
            **pg_connect_kwargs(),
        )
        self._conn.autocommit = True
        cur = self._conn.cursor()
        try:
            # Use sql.Identifier to prevent SQL injection on the channel name.
            cur.execute(sql.SQL("LISTEN {}").format(sql.Identifier(self._channel)))
            self._healthy = True
        except Exception:
            self._healthy = False
            try:
                self._conn.close()
            finally:
                self._conn = None
            raise
        finally:
            cur.close()
        logger.debug("[pg-listener] LISTEN %s established", self._channel)

    def close(self) -> None:
        """Close the listener connection."""
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        self._healthy = False

    @property
    def is_healthy(self) -> bool:
        return self._healthy and self._conn is not None and self._conn.closed == 0

    # ── Waiting ───────────────────────────────────────────────────────────────

    def wait_or_stop(self, stop_event: threading.Event, timeout: float) -> bool:
        """Block until a NOTIFY arrives, the stop event fires, or timeout elapses.

        Returns True only if at least one notification was received.

        Uses ``select.select`` in 1-second slices so ``stop_event`` is
        checked frequently without burning CPU in a tight loop.
        """
        if not self.is_healthy:
            return False

        deadline = time.monotonic() + timeout

        while True:
            if stop_event.is_set():
                return False

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False

            slice_secs = min(1.0, remaining)
            try:
                readable, _, _ = select.select([self._conn], [], [], slice_secs)
            except Exception as exc:
                logger.warning("[pg-listener] select error on %s: %s", self._channel, exc)
                self._healthy = False
                return False

            if readable:
                try:
                    self._conn.poll()
                except psycopg2.OperationalError as exc:
                    logger.warning(
                        "[pg-listener] poll error on %s: %s", self._channel, exc
                    )
                    self._healthy = False
                    return False

                if self._conn.notifies:
                    # Drain all queued notifications; return True only when
                    # at least one real NOTIFY arrived (not a keep-alive).
                    while self._conn.notifies:
                        self._conn.notifies.pop()
                    return True
                # Readable but no notifies — server keep-alive or protocol
                # traffic; go back to waiting.
