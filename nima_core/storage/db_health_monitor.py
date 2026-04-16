"""Background thread that periodically runs PRAGMA quick_check on a NIMA DB.

The FastAPI startup hook builds a singleton and calls ``start()``. The
shutdown hook calls ``stop()``. The monitor uses its own ``sqlite3``
connection so it never contends with request-path connections or the
schema-init cache and does not need to load sqlite extensions.

Frequency defaults to 5 minutes which is cheap (sub-100 ms on a 30k
row DB) and catches drift between startup and the next restart.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from nima_core.storage.db_health import (
    DBHealthStatus,
    mark_db_corrupt,
    run_integrity_check,
    set_db_health,
)

logger = logging.getLogger(__name__)


class DBHealthMonitor(threading.Thread):
    """Periodic PRAGMA quick_check loop for a single DB path.

    Runs a best-effort quick_check every ``interval_seconds`` and
    updates the shared health flag via
    :func:`nima_core.storage.db_health.set_db_health` /
    :func:`mark_db_corrupt`. The thread is a daemon so it will not
    block process exit; use ``stop()`` for clean shutdown during
    tests and graceful API shutdown.
    """

    def __init__(self, *, db_path: Path, interval_seconds: float = 300.0) -> None:
        super().__init__(daemon=True, name="nima-db-health-monitor")
        self._db_path = Path(db_path)
        self._interval = float(interval_seconds)
        self._stop_event = threading.Event()

    def stop(self) -> None:
        """Request the monitor to exit and join the thread (up to 5s)."""
        self._stop_event.set()
        self.join(timeout=5.0)

    def run(self) -> None:  # pragma: no cover - thread entrypoint
        logger.info(
            "db_health_monitor: starting for %s (interval=%.1fs)",
            self._db_path, self._interval,
        )
        # Run once immediately so the flag is populated without waiting
        # a full interval.
        self._check_once()
        while not self._stop_event.wait(self._interval):
            self._check_once()
        logger.info("db_health_monitor: stopped for %s", self._db_path)

    def _check_once(self) -> None:
        path_key = str(self._db_path)
        try:
            conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        except sqlite3.Error as exc:
            mark_db_corrupt(path_key, reason=f"monitor cannot connect: {exc}")
            return
        try:
            ok, details = run_integrity_check(conn)
        finally:
            conn.close()
        if ok:
            set_db_health(
                path_key,
                DBHealthStatus.OK,
                reason="monitor quick_check",
            )
        else:
            # Only permanently flag CORRUPT for genuine structural
            # malformation. ``disk I/O error`` (SQLITE_IOERR) is a
            # transient OS-level error — typically a file-lock race
            # between concurrent connections — and does not mean the
            # DB pages are unrecoverable. Treating it as sticky CORRUPT
            # would block all subsequent writes unnecessarily.
            _transient_patterns = ("disk i/o error", "ioerr", "i/o error")
            _detail_lower = details.lower()
            if any(p in _detail_lower for p in _transient_patterns):
                logger.warning(
                    "db_health_monitor: transient I/O error on quick_check "
                    "for %s (not marking CORRUPT): %s",
                    path_key, details,
                )
            else:
                mark_db_corrupt(
                    path_key,
                    reason=f"monitor quick_check: {details}",
                )
