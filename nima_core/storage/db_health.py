"""NIMA SQLite health: safety pragmas, integrity checks, emergency handlers.

This module is the single source of truth for:
  * what pragmas every connection MUST carry
  * how the DB's health is tracked at runtime
  * how corruption is detected and handled at query sites
  * how long-running writes are serialized (Tier C)

Every code path that opens a connection goes through
``nima_core.storage.unified_db.get_unified_conn``, which delegates pragma
application and integrity gating to this module.
"""

from __future__ import annotations

import enum
import logging
import os
import sqlite3
import threading
import time as _perf_time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, TypeVar

try:  # POSIX-only; we degrade gracefully on Windows
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - non-POSIX
    _fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Runtime health state
# ---------------------------------------------------------------------------


class DBHealthStatus(enum.Enum):
    """Runtime health of a NIMA DB path.

    ``UNKNOWN`` - no integrity check has run yet. This is the default for
        a path we have never opened.
    ``OK`` - the most recent ``PRAGMA quick_check`` returned ``ok``.
    ``CORRUPT`` - the most recent check returned errors OR a query at a
        guard site saw ``sqlite3.DatabaseError`` with a corruption
        pattern. CORRUPT is sticky - it cannot be cleared via
        :func:`set_db_health`. Use :func:`reset_health_for_tests` from
        test code.
    """

    UNKNOWN = "unknown"
    OK = "ok"
    CORRUPT = "corrupt"


_HEALTH_LOCK = threading.Lock()
_HEALTH: Dict[str, DBHealthStatus] = {}
_HEALTH_REASON: Dict[str, str] = {}


def get_db_health(path: str) -> DBHealthStatus:
    """Return the last-known health status for *path*, defaulting to UNKNOWN."""
    with _HEALTH_LOCK:
        return _HEALTH.get(str(path), DBHealthStatus.UNKNOWN)


def get_db_health_reason(path: str) -> Optional[str]:
    """Return the most recent free-text reason associated with *path*."""
    with _HEALTH_LOCK:
        return _HEALTH_REASON.get(str(path))


def set_db_health(path: str, status: DBHealthStatus, *, reason: str = "") -> None:
    """Set the health status for *path*.

    ``CORRUPT`` is sticky: once set, ``set_db_health`` cannot clear it. Use
    :func:`reset_health_for_tests` in test code only.
    """
    with _HEALTH_LOCK:
        current = _HEALTH.get(str(path), DBHealthStatus.UNKNOWN)
        if current is DBHealthStatus.CORRUPT and status is not DBHealthStatus.CORRUPT:
            return
        _HEALTH[str(path)] = status
        if reason:
            _HEALTH_REASON[str(path)] = reason


def mark_db_corrupt(path: str, *, reason: str) -> None:
    """Flip *path* to CORRUPT with a human-readable reason.

    Logs at ERROR level so corruption is always visible in production.
    """
    with _HEALTH_LOCK:
        _HEALTH[str(path)] = DBHealthStatus.CORRUPT
        _HEALTH_REASON[str(path)] = reason
    logger.error(
        "db_health: DB at %s marked CORRUPT - reason: %s", path, reason,
    )


def reset_health_for_tests() -> None:
    """TESTS ONLY - clear all health state."""
    with _HEALTH_LOCK:
        _HEALTH.clear()
        _HEALTH_REASON.clear()


def run_integrity_check(conn: Any) -> tuple[bool, str]:
    """Run ``PRAGMA quick_check`` and return ``(ok, details)``.

    ``quick_check`` is the fast integrity verifier - it detects out-of-
    order rowids, missing pages, and page corruption in well under 100 ms
    on a typical 30k row DB. Full ``integrity_check`` is roughly 100x
    slower and is reserved for operator-driven diagnosis.
    """
    try:
        rows = conn.execute("PRAGMA quick_check").fetchall()
    except Exception as exc:
        # sqlean wraps DatabaseError in its own class that is not a
        # subclass of sqlite3.DatabaseError, so catch broadly here.
        # Any failure of quick_check itself means the DB is unreadable,
        # which is indistinguishable from corruption for our purposes.
        return False, f"quick_check raised: {exc}"
    if not rows:
        return False, "quick_check returned no rows"
    first = rows[0][0]
    if first == "ok" and len(rows) == 1:
        return True, "ok"
    joined = "; ".join(str(r[0]) for r in rows[:5])
    return False, joined


# ---------------------------------------------------------------------------
# Emergency error handler
# ---------------------------------------------------------------------------


F = TypeVar("F", bound=Callable[..., Any])


_CORRUPTION_PATTERNS = (
    "malformed",
    "not a database",
    "disk image",
    "database corruption",
    "index corruption",
    "file is not a database",
)


def _looks_like_corruption(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(p in msg for p in _CORRUPTION_PATTERNS)


def guard_db_errors(*, path: str, default: Any) -> Callable[[F], F]:
    """Decorator that turns on-disk corruption into a soft failure.

    Wraps *fn*; on ``sqlite3.DatabaseError`` whose message matches a
    corruption pattern, flips the health flag to CORRUPT, logs at
    ERROR level (so production will see it), and returns *default*.
    Any other exception bubbles up unchanged so legitimate bugs are
    not masked.

    Use at every query site in the retrieval pipeline so a partial
    corruption in one table does not crash the whole pipeline and so
    the health flag updates without requiring the periodic monitor.
    """

    def decorator(fn: F) -> F:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except sqlite3.DatabaseError as exc:
                if _looks_like_corruption(exc):
                    mark_db_corrupt(path, reason=f"{fn.__name__}: {exc}")
                    logger.error(
                        "db_health: %s returned default due to corruption: %s",
                        fn.__name__, exc,
                    )
                    return default
                raise

        wrapper.__name__ = getattr(fn, "__name__", "wrapper")
        wrapper.__doc__ = fn.__doc__
        return wrapper  # type: ignore[return-value]

    return decorator


# ---------------------------------------------------------------------------
# Process-wide writer lock (Task C2)
# ---------------------------------------------------------------------------
#
# SQLite serializes writers via its file lock, but multiple Python
# threads calling write transactions at once will stack up on
# busy_timeout and in the worst case leave partial state if one is
# killed mid-transaction. A process-wide mutex ensures at most one
# writer holds an open transaction at a time, which both simplifies
# reasoning about concurrent writes AND logs when a writer is holding
# the lock for a suspiciously long time (the telltale of a stuck
# transaction).

# Reentrant: helpers wrap their SQL in with_writer_lock(), and callers may
# wrap whole transactions around several helper calls. An RLock lets both
# layers acquire the lock without deadlocking the outer holder. The
# advisory fcntl.flock below is also naturally reentrant on the same fd
# (per-open-file-description lock, re-acquire is a no-op), so the two
# layers are both safe under nested entry.
_WRITER_LOCK = threading.RLock()
_WRITER_HOLD_COUNT = 0
_WRITER_HOLD_LOCK = threading.Lock()
_LONG_HOLD_WARN_SECONDS = 1.0

# Cross-process file-lock state. ``with_writer_lock(db_path=...)`` opens
# (and caches per path) a sidecar lock file next to the DB and acquires
# an exclusive ``flock`` on it before yielding. The threading.Lock above
# remains the in-process serializer; the file lock is the cross-process
# layer required by the writers audit (the most common corruption
# source is two cooperating CLI scripts writing at once).
_WRITER_FLOCK_FDS: Dict[str, int] = {}
_WRITER_FLOCK_REGISTRY_LOCK = threading.Lock()

# Per-fd reentrancy counter for fcntl locks (keyed by fd)
_WRITER_FLOCK_COUNTS: Dict[int, int] = {}
_WRITER_FLOCK_COUNTS_LOCK = threading.Lock()


def _flock_path_for(db_path: "Path | str") -> Path:
    p = Path(str(db_path))
    return p.with_suffix(p.suffix + ".writer.lock")


def _get_or_open_flock_fd(db_path: "Path | str") -> Optional[int]:
    """Return a long-lived fd for the per-DB writer lock file.

    Cached process-wide so we are not opening + closing on every write.
    Returns ``None`` if ``fcntl`` is unavailable (Windows) or the parent
    directory is not writable — callers fall back to the in-process
    threading.Lock alone.
    """
    if _fcntl is None:
        return None
    key = str(Path(str(db_path)).resolve())
    with _WRITER_FLOCK_REGISTRY_LOCK:
        fd = _WRITER_FLOCK_FDS.get(key)
        if fd is not None:
            return fd
        try:
            lock_file = _flock_path_for(db_path)
            lock_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(lock_file), os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            logger.warning(
                "db_health: failed to open writer lock file %s: %s — "
                "falling back to in-process lock only",
                _flock_path_for(db_path), exc,
            )
            return None
        _WRITER_FLOCK_FDS[key] = fd
        return fd


def writer_lock_held_count() -> int:
    """Return the number of ``with_writer_lock`` frames currently active.

    With the RLock migration this can be >1 when helpers that acquire
    the lock internally are called from a caller that also holds it.
    Still exposed for observability and for the drift detector
    (``helpers should run inside a writer lock; zero means someone is
    writing without wrapping``).
    """
    with _WRITER_HOLD_LOCK:
        return _WRITER_HOLD_COUNT


def db_path_of(conn: Any) -> Optional[str]:
    """Extract the db_path associated with a connection (or return a path as-is).

    Resolution order:
      1. If ``conn`` is already a ``str`` or ``Path``, return its string form
         — supports decorators on functions that take a path directly.
      2. Connection wrappers (``_CheckpointOnCloseConn``, ``_StdlibConnWrapper``)
         store ``_nima_db_path`` in their own slot.
      3. Otherwise return ``None`` — caller's ``with_writer_lock`` engages
         the in-process threading layer only.

    The stdlib ``sqlite3.Connection`` type rejects both attribute
    assignment AND weak references, so we can't stamp directly or use a
    ``WeakKeyDictionary``. Wrapping is the only reliable way to thread
    db_path through; ``get_unified_conn`` already does that.
    """
    from pathlib import Path as _Path

    if isinstance(conn, (str, _Path)):
        return str(conn)

    return getattr(conn, "_nima_db_path", None)


# ---------------------------------------------------------------------------
# Drift detector — flags writers that bypass ``with_writer_lock``.
# ---------------------------------------------------------------------------
#
# Enabled when NIMA_WRITE_LOCK_STRICT=1. When enabled, install_drift_detector
# hooks sqlite3's per-statement trace callback on a connection; any
# INSERT/UPDATE/DELETE/REPLACE executed while writer_lock_held_count() == 0
# triggers a WARNING. Zero overhead when the env var is unset.
#
# This is the production safety net for "some new writer forgot to wrap".
# Cold-path writers that ship without the wrap will log a warning the
# first time they fire — operators can then add the wrap or suppress if
# deliberate.

_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE", "REPLACE")


def _drift_detector_enabled() -> bool:
    return os.environ.get("NIMA_WRITE_LOCK_STRICT", "").strip() in ("1", "true", "yes")


def _owns_writer_lock() -> bool:
    """Check if the current thread owns the writer lock.
    
    Uses RLock._is_owned() when available (Python 3.13+), otherwise
    approximates via _WRITER_LOCK._count for the current thread.
    """"
    # RLock._is_owned() is available in Python 3.13+
    is_owned = getattr(_WRITER_LOCK, "_is_owned", None)
    if is_owned is not None:
        return is_owned()
    # Fallback: check if this thread has acquired the lock
    # RLock._count tracks acquisitions by the owning thread
    return getattr(_WRITER_LOCK, "_count", 0) > 0

def install_drift_detector(conn: Any) -> None:
    """Install a tracer that warns if a write SQL runs without the writer lock.

    Opt-in via ``NIMA_WRITE_LOCK_STRICT=1``. Zero overhead when disabled.
    Call this once per connection; get_unified_conn does it automatically.
    """
    if not _drift_detector_enabled():
        return
    try:
        set_trace = getattr(conn, "set_trace_callback", None)
        if set_trace is None:
            return

        def _trace(statement: str) -> None:
            normalized = statement.lstrip()
            verb = normalized[:7].upper()
            if not any(verb.startswith(v) for v in _WRITE_VERBS):
                return
            if not _owns_writer_lock():
                # Log only the first two tokens (verb + table name).
                # SQL parameters bind separately from the statement text,
                # but the statement body itself can still contain user-
                # derived literals (comments, inlined text) — logging
                # even the tail risks exposing memory content. Two
                # tokens is enough to identify the site; full SQL text
                # is available in source.
                summary = " ".join(normalized.split(None, 2)[:2])
                logger.warning(
                    "writer_lock_drift: write executed outside with_writer_lock: %s",
                    summary,
                )

        set_trace(_trace)
    except Exception as exc:  # pragma: no cover - tracer is best-effort
        logger.debug("install_drift_detector: failed to attach tracer: %s", exc)


@contextmanager
def with_writer_lock(db_path: "Path | str | None" = None) -> Iterator[None]:
    """Serialize NIMA DB writes through a single process-wide lock.

    Every code path that ``INSERT``/``UPDATE``/``DELETE``s into the
    unified DB SHOULD wrap the transaction in this context manager.

    There are two layers:

    1. **In-process** (``threading.Lock``): always engaged. Prevents
       two writer threads in the same Python process from racing for
       SQLite's file lock — that race is where corruption risk lives
       under kill-9 + default synchronous modes.
    2. **Cross-process** (``fcntl.flock`` on a sidecar lock file):
       engaged when ``db_path`` is provided AND ``fcntl`` is available
       (POSIX). Closes the gap the writers audit identified — stray
       CLI scripts and a second API instance can no longer overlap
       writes on the same DB. The lock file lives next to the DB at
       ``<db>.writer.lock`` and is opened once per process.

    Emits a WARNING log line if the lock is held longer than
    ``_LONG_HOLD_WARN_SECONDS`` (default 1s).
    """
    global _WRITER_HOLD_COUNT
    t0 = _perf_time.perf_counter()
    _WRITER_LOCK.acquire()
    fd = _get_or_open_flock_fd(db_path) if (db_path is not None and _fcntl is not None) else None
    
    # Handle fcntl reentrancy: only acquire on first entry, release on last exit
    if fd is not None:
        with _WRITER_FLOCK_COUNTS_LOCK:
            count = _WRITER_FLOCK_COUNTS.get(fd, 0)
            _WRITER_FLOCK_COUNTS[fd] = count + 1
            should_lock = count == 0  # Only lock on first entry
        
        if should_lock:
            try:
                _fcntl.flock(fd, _fcntl.LOCK_EX)
            except OSError as exc:
                logger.warning(
                    "db_health: flock(LOCK_EX) on %s failed: %s — proceeding with "
                    "in-process lock only",
                    _flock_path_for(db_path) if db_path else "<none>", exc,
                )
                # Mark as failed so we don't try to unlock
                with _WRITER_FLOCK_COUNTS_LOCK:
                    _WRITER_FLOCK_COUNTS[fd] = 0
                fd = None
    
    with _WRITER_HOLD_LOCK:
        _WRITER_HOLD_COUNT += 1
    try:
        yield
    finally:
        held = _perf_time.perf_counter() - t0
        with _WRITER_HOLD_LOCK:
            _WRITER_HOLD_COUNT -= 1
        
        # Handle fcntl reentrancy: only unlock on last exit
        if fd is not None:
            with _WRITER_FLOCK_COUNTS_LOCK:
                count = _WRITER_FLOCK_COUNTS.get(fd, 0)
                if count > 0:
                    count -= 1
                    _WRITER_FLOCK_COUNTS[fd] = count
                should_unlock = count == 0  # Only unlock on last exit
            
            if should_unlock:
                try:
                    _fcntl.flock(fd, _fcntl.LOCK_UN)
                except OSError:
                    pass
        
        _WRITER_LOCK.release()
        if held > _LONG_HOLD_WARN_SECONDS:
            logger.warning(
                "db_health: writer lock held for %.2fs (threshold %.2fs) — "
                "long-held writes block every other writer",
                held, _LONG_HOLD_WARN_SECONDS,
            )


# ---------------------------------------------------------------------------
# Double-writer detector (Task C3)
# ---------------------------------------------------------------------------


def detect_concurrent_writers(path: "Path | str") -> bool:
    """Return True if another process/thread holds a write lock on *path*.

    Opens a short connection and attempts ``BEGIN IMMEDIATE``; if it
    raises ``SQLITE_BUSY`` within 500ms, somebody else is writing.
    Used at startup to surface the most common cause of corruption:
    concurrent writers.
    """
    try:
        conn = sqlite3.connect(str(path), timeout=0.5)
    except sqlite3.Error:
        return False
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("COMMIT")
            return False
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" in msg or "busy" in msg:
                return True
            return False
        except sqlite3.DatabaseError:
            # DB is malformed — can't determine lock state; return False so
            # the caller continues and the real error surfaces elsewhere.
            return False
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Safety pragmas
# ---------------------------------------------------------------------------
#
# Ordered so journal_mode is set first (it persists in the file header;
# everything else is per-connection). synchronous=NORMAL is safe under
# WAL per https://www.sqlite.org/pragma.html#pragma_synchronous and an
# order of magnitude faster than FULL. busy_timeout prevents SQLITE_BUSY
# bubbling up during concurrent writes. mmap_size typically gives a
# 2-5x speedup on vec0 scans because vec0 is a memory-read-heavy
# virtual table.

SAFETY_PRAGMAS: tuple[tuple[str, str], ...] = (
    ("journal_mode", "WAL"),
    ("synchronous", "NORMAL"),
    ("busy_timeout", "5000"),          # ms - caller waits on SQLITE_BUSY
    ("foreign_keys", "ON"),
    ("temp_store", "MEMORY"),
    ("mmap_size", "268435456"),        # 256 MB - lets vec0 scan mapped pages
    ("cache_size", "-65536"),          # negative means KB, so 64 MB page cache
    ("wal_autocheckpoint", "1000"),    # pages between automatic checkpoints
    ("journal_size_limit", "6144000"), # cap WAL growth at ~6 MB (PowerSync rec)
)


def apply_safety_pragmas(conn: Any) -> None:
    """Apply the NIMA safety pragma set to *conn*.

    Safe to call multiple times. Errors on individual pragmas are logged
    and skipped so one missing feature (e.g. mmap on an unusual
    filesystem) cannot prevent the connection from being usable.
    """
    for name, value in SAFETY_PRAGMAS:
        try:
            conn.execute(f"PRAGMA {name} = {value}")
        except Exception as exc:  # pragma: no cover - depends on runtime
            logger.warning(
                "db_health: failed to set PRAGMA %s=%s: %s",
                name, value, exc,
            )
