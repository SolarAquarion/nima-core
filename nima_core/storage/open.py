"""Hardened entry point for every nima.db connection.

Single canonical path for opening NIMA's SQLite database. Wraps
:func:`nima_core.storage.unified_db.get_unified_conn` so every caller
automatically picks up:

  * ``SAFETY_PRAGMAS`` (WAL, synchronous=NORMAL, busy_timeout=5s,
    foreign_keys=ON, bounded mmap+cache, autocheckpoint, WAL size cap)
  * ``sqlite_vec`` extension loading when available
  * ``_CheckpointOnCloseConn`` wrapper — drains WAL + clears mmap on
    ``close()`` so the next stdlib reader never hits sqlite_vec
    shadow-table pages it cannot interpret.

Plus a :func:`writer_lock` context manager that gives backfill and ops
scripts a filesystem-level advisory lock against each other. The API
takes a shared (reader) lock elsewhere so a backfill waits rather than
races against live /memorize writes.

**Never** call :func:`sqlite3.connect` or :func:`sqlean.connect` directly
elsewhere in the repo — a CI guard in
``tests/storage/test_no_raw_sqlite_connect.py`` enforces this.

Typical usage
-------------

Reading (no lock)::

    from nima_core.storage import open_nima_db
    with open_nima_db(readonly=True) as conn:
        conn.execute("SELECT count(*) FROM memory_nodes").fetchone()

Writing a backfill (exclusive writer lock)::

    from nima_core.storage import open_nima_db, writer_lock
    with writer_lock():
        conn = open_nima_db()
        # ... batch writes ...
        conn.commit()
        conn.close()
"""

from __future__ import annotations

import json as _json
import logging
import os
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator, Optional, Union


def _json_changed_fields(old_attrs: Optional[str], new_attrs: Optional[str]) -> str:
    """Return a JSON array of field names that changed between two JSON blobs."""
    try:
        old = _json.loads(old_attrs) if old_attrs else {}
        new = _json.loads(new_attrs) if new_attrs else {}
    except (TypeError, ValueError):
        # json.loads raises JSONDecodeError (ValueError subclass) on invalid
        # JSON and TypeError on non-str/bytes input. Narrower than blind
        # Exception so genuine bugs still surface.
        return "[]"
    if not isinstance(old, dict):
        old = {}
    if not isinstance(new, dict):
        new = {}
    changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    return _json.dumps(changed)


# Platform-conditional file-locking helpers.
# On POSIX (macOS + Linux) we use fcntl.flock — the kernel releases it
# automatically on process death so SIGKILL cannot leave a stale lock.
# On Windows we use msvcrt.locking on byte 0 of the lock file, which has
# the same automatic-release guarantee when the process exits.
if sys.platform == "win32":
    import msvcrt as _msvcrt

    def _flock_exclusive_nb(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)

    def _flock_unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)

    def _is_lock_contention(exc: OSError) -> bool:
        import errno
        return exc.errno in (errno.EACCES, errno.EAGAIN)

else:
    import fcntl as _fcntl

    def _flock_exclusive_nb(fd: int) -> None:
        _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)

    def _flock_unlock(fd: int) -> None:
        _fcntl.flock(fd, _fcntl.LOCK_UN)

    def _is_lock_contention(exc: OSError) -> bool:
        return isinstance(exc, BlockingIOError)

logger = logging.getLogger(__name__)


def _writer_lock_path() -> Path:
    """Return the path to the writer advisory lock file.

    Honors ``NIMA_HOME`` (same as the rest of NIMA) and falls back to
    ``~/.nima``. Creates the parent directory if needed — operators
    should not have to mkdir by hand.
    """
    home = os.environ.get("NIMA_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".nima"
    locks_dir = base / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    return locks_dir / "writer.lock"


def open_nima_db(
    path: Optional[Union[str, Path]] = None,
    *,
    readonly: bool = False,
    extensions: bool = True,
    timeout: float = 30.0,
) -> Any:
    """Open a connection to nima.db with all safety pragmas applied.

    Parameters
    ----------
    path
        Explicit DB path. Omit to use ``NIMA_DB_PATH`` from config.
    readonly
        When True, opens via ``file:<path>?mode=ro`` with ``uri=True``.
        Readers never contend with the writer lock and cannot corrupt
        the database, so doctor/backup reads use this.
    extensions
        When True (default), loads ``sqlite_vec``. Readonly callers can
        disable this when they don't need vector search to save the
        extension-load cost.
    timeout
        Busy timeout in seconds, honored on BOTH paths. On the readonly
        path it's passed as the ``timeout`` kwarg to
        :func:`sqlite3.connect`; on the writable path we apply
        ``PRAGMA busy_timeout = <timeout * 1000>`` after
        :func:`get_unified_conn` so the caller-supplied value overrides
        the 5000 ms default from ``SAFETY_PRAGMAS``. Pass a longer
        timeout for batch writers that may contend with the API; a
        shorter one for probe paths that should fail fast.

    Returns
    -------
    sqlite3.Connection (wrapped)
        For non-readonly opens, the connection is wrapped in
        :class:`nima_core.storage.unified_db._CheckpointOnCloseConn`.

    Notes
    -----
    The readonly path is intentionally lightweight — no sqlite_vec
    loading, no schema-migration check, no checkpoint wrapper. It
    exists so doctor/backup/scripts can observe the DB without
    triggering the writer-side bookkeeping that runs in
    ``get_unified_conn``.
    """
    from nima_core.storage.db_health import apply_safety_pragmas
    from nima_core.storage.unified_db import get_unified_conn

    if readonly:
        # Resolve path the same way get_unified_conn does so readers and
        # writers always see the same file.
        if path is None:
            from nima_core.config import NIMA_DB_PATH
            path = NIMA_DB_PATH
        uri = f"file:{os.fspath(path)}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=timeout)
        # Pragmas on a readonly conn are partially no-ops (SQLite refuses
        # to change durability on RO handles) but busy_timeout and
        # foreign_keys still apply — safe to call either way.
        apply_safety_pragmas(conn)
        return conn

    _ = extensions  # reserved for future use — unified_db always loads
    conn = get_unified_conn(path)
    # get_unified_conn applies SAFETY_PRAGMAS which hardcodes
    # busy_timeout=5000ms. Overriding here means the caller-supplied
    # `timeout` kwarg is actually honored — without this, callers
    # passing timeout=10.0 or timeout=30.0 for backfills silently got
    # 5s regardless, masking real contention bugs.
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
    except Exception:
        # Non-fatal: leave whatever SAFETY_PRAGMAS set. Any backend
        # that rejects PRAGMA mid-connection would also have rejected
        # apply_safety_pragmas and we would never reach here anyway.
        pass
    # Register NIMA custom SQL functions on every writable connection so
    # backfill scripts and the API server both have them without each
    # caller needing to call create_function() manually.
    try:
        conn.create_function("json_changed_fields", 2, _json_changed_fields)
    except sqlite3.Error as exc:
        logger.warning("open_nima_db: failed to register json_changed_fields: %s", exc)
    return conn


@contextmanager
def writer_lock(
    timeout: float = 60.0,
    *,
    lock_path: Optional[Path] = None,
) -> Generator[Path, None, None]:
    """Acquire a cross-process exclusive advisory lock for batch writers.

    This is the **cross-process** lock — ``fcntl.flock`` on a file in
    ``$NIMA_HOME/locks/``. It serializes batch-writer processes
    (backfill scripts, ops tools) against each other so two backfills
    cannot run simultaneously on the same DB.

    Distinct from :func:`nima_core.storage.db_health.with_writer_lock`,
    which is the in-process thread mutex used inside the API to
    serialize writer threads within a single Python process. Both
    exist — threads need ``with_writer_lock``, subprocesses need
    ``writer_lock``.

    Parameters
    ----------
    timeout
        Seconds to wait for the lock before raising ``TimeoutError``.
        Default 60s. Pass ``0`` to fail immediately if the lock is held.
    lock_path
        Override the lock file location. Defaults to
        ``$NIMA_HOME/locks/writer.lock``.

    Raises
    ------
    TimeoutError
        When another writer holds the lock for longer than *timeout*.

    Notes
    -----
    Uses a non-blocking exclusive file lock in a polling loop so we
    can cap wait time cleanly and release on Ctrl-C. Lock file
    contents are the PID of the current holder — purely informational.
    The lock itself mediates mutual exclusion.

    On POSIX (macOS + Linux): ``fcntl.flock(LOCK_EX | LOCK_NB)``.
    On Windows: ``msvcrt.locking(LK_NBLCK)`` on byte 0 of the lock
    file. Both backends release the lock automatically when the process
    exits, so SIGKILL / task-kill cannot leave a stale lock.
    """
    path = lock_path or _writer_lock_path()

    def _open_lock_fd(p: Path) -> int:
        # O_CREAT so concurrent first-run doesn't race; O_RDWR so we can
        # write our PID for diagnostics. Never truncate — holders of the
        # lock must see a stable file.
        fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
        # FD_CLOEXEC: prevent child processes (subprocess.Popen, fork) from
        # inheriting this fd. An inherited flock fd keeps the lock alive
        # after the parent dies, which is the root cause of stale locks.
        try:
            import fcntl as _fcntl_mod
            flags = _fcntl_mod.fcntl(fd, _fcntl_mod.F_GETFD)
            _fcntl_mod.fcntl(fd, _fcntl_mod.F_SETFD, flags | _fcntl_mod.FD_CLOEXEC)
        except (ImportError, OSError):
            pass  # Windows / fallback — best-effort
        return fd

    def _read_holder_pid(p: Path) -> Optional[int]:
        try:
            raw = p.read_text(encoding="utf-8").strip()
            return int(raw) if raw else None
        except (OSError, ValueError):
            return None

    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True  # no permission to signal = process exists

    fd = _open_lock_fd(path)
    deadline = time.monotonic() + max(0.0, timeout)
    acquired = False
    stale_rotated = False
    try:
        while True:
            try:
                _flock_exclusive_nb(fd)
                acquired = True
                break
            except OSError as _lock_exc:
                if not _is_lock_contention(_lock_exc):
                    raise
                if time.monotonic() >= deadline:
                    holder_pid = _read_holder_pid(path)
                    holder = str(holder_pid) if holder_pid else "unknown"
                    # Auto-recover: if the holder PID is dead, the flock
                    # may be stuck on an inherited fd (fork-inherited
                    # file descriptions keep flocks alive after the
                    # parent exits). Rotate the lock file so we get a
                    # fresh inode — inherited fds still point to the old
                    # inode and cannot block us on the new one.
                    if holder_pid and not _pid_alive(holder_pid) and not stale_rotated:
                        # NOTE: there is a brief window during stale-lock rotation where
                        # two processes could both acquire the lock; bounded to <5s by
                        # the retry loop (deadline reset below); acceptable under normal
                        # operation.
                        logger.warning(
                            "writer_lock: stale lock from dead PID %d — rotating %s",
                            holder_pid, path,
                        )
                        # Wire Issue 17: verify flock is actually gone before
                        # rotating — try non-blocking acquire on the current fd.
                        # If EWOULDBLOCK, the lock is still live (fork-inherited fd
                        # from a sibling we can't see); don't rotate in that case.
                        try:
                            _flock_exclusive_nb(fd)
                            # We got the lock — nothing is actually blocking us;
                            # the prior holder simply exited. No rotation needed.
                            acquired = True
                            break
                        except OSError:
                            pass  # lock still held — safe to rotate
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                        try:
                            path.unlink()
                        except OSError:
                            pass
                        fd = _open_lock_fd(path)
                        stale_rotated = True
                        deadline = time.monotonic() + 5.0  # short retry window
                        continue
                    raise TimeoutError(
                        f"writer_lock: could not acquire {path} within "
                        f"{timeout:.0f}s (held by pid {holder}). "
                        "Stop the other writer or raise the timeout."
                    ) from None
                time.sleep(0.2)

        # Record our PID so doctor/other observers can report who
        # holds the lock. Non-atomic write is fine — the lock itself
        # serializes us.
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, str(os.getpid()).encode("ascii"))
        except OSError as exc:
            logger.debug("writer_lock: could not record pid in %s: %s", path, exc)

        yield path
    finally:
        if acquired:
            try:
                _flock_unlock(fd)
            except OSError as exc:
                logger.warning("writer_lock: LOCK_UN failed on %s: %s", path, exc)
        try:
            os.close(fd)
        except OSError:
            pass


def fetch_as_dicts(
    conn: Any,
    query: str,
    params: tuple = (),
) -> list:
    """Execute *query* and return rows as plain dicts keyed by column name.

    Works with both stdlib sqlite3 and sqlean connections — avoids setting
    ``conn.row_factory`` globally, which would break positional row access
    in unified_db helpers called on the same connection.
    """
    cur = conn.execute(query, params)
    col_names = [d[0] for d in cur.description]
    rows = cur.fetchall()
    if len(rows) == 0:
        return []
    if len(col_names) != len(rows[0]):
        raise ValueError(
            f"fetch_as_dicts: column count mismatch "
            f"({len(col_names)} names vs {len(rows[0])} values)"
        )
    return [dict(zip(col_names, r)) for r in rows]


__all__ = ["open_nima_db", "writer_lock", "fetch_as_dicts"]
