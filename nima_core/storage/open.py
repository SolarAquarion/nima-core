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
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, Optional, Tuple, Union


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


# ── writer_lock identity / liveness helpers ────────────────────────────
# We write a JSON blob into the lock file with PID, process start_time,
# host, and acquired_at. On contention we read it back, classify the
# holder (LIVE / DEAD / REUSED / UNKNOWN), and use that to decide whether
# to wait for a real writer or fast-rotate a stale lock.
#
# PID-reuse defense: on Linux/macOS/Windows we resolve the holder PID's
# process start_time via stdlib + a subprocess shim. If the recorded
# start_time and the live process's start_time disagree, the recorded
# PID has been reused — we treat that as STALE rather than blocking.

_HOLDER_LIVE = "live"
_HOLDER_DEAD = "dead"
_HOLDER_REUSED = "reused"
_HOLDER_UNKNOWN = "unknown"


def _process_start_time(pid: int) -> Optional[float]:
    """Best-effort process start time as epoch seconds for PID-reuse defense.

    Returns ``None`` when we cannot determine it (permission, missing
    process, unsupported platform). A ``None`` return falls back to
    PID-alive checks only — safe but slightly weaker.
    """
    if pid <= 0:
        return None
    try:
        if sys.platform.startswith("linux"):
            # /proc/<pid>/stat field 22 is start_time in clock-ticks since boot.
            # Convert via boot_time + ticks/SC_CLK_TCK. Procfs format is space-
            # separated except for field 2 ("comm") which is wrapped in parens
            # and may itself contain spaces — split after the trailing ')'.
            with open(f"/proc/{pid}/stat", "rb") as fh:
                raw = fh.read()
            rparen = raw.rfind(b")")
            if rparen < 0:
                return None
            tail = raw[rparen + 2:].split(b" ")
            # field 22 → tail index 22 - 3 = 19 (1-based fields 1..2 already
            # consumed by pid+comm before the split)
            if len(tail) < 20:
                return None
            start_ticks = int(tail[19])
            clk_tck = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
            with open("/proc/stat", "rb") as fh:
                for line in fh:
                    if line.startswith(b"btime "):
                        boot = float(line.split()[1])
                        return boot + (start_ticks / clk_tck)
            return None

        if sys.platform == "darwin":
            # macOS: ps -o lstart= -p <pid> emits a fixed-width local timestamp
            # like "Wed Apr 30 11:21:04 2026". Parse it; if parsing fails
            # we just skip the start-time check.
            res = subprocess.run(
                ["ps", "-o", "lstart=", "-p", str(pid)],
                capture_output=True, text=True, timeout=2.0, check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None
            import time as _time
            try:
                tm = _time.strptime(res.stdout.strip(), "%a %b %d %H:%M:%S %Y")
                return _time.mktime(tm)
            except ValueError:
                return None

        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                handle = ctypes.windll.kernel32.OpenProcess(  # type: ignore[attr-defined]
                    PROCESS_QUERY_LIMITED_INFORMATION, False, pid,
                )
                if not handle:
                    return None
                try:
                    creation = wintypes.FILETIME()
                    exit_ = wintypes.FILETIME()
                    kernel = wintypes.FILETIME()
                    user = wintypes.FILETIME()
                    ok = ctypes.windll.kernel32.GetProcessTimes(  # type: ignore[attr-defined]
                        handle,
                        ctypes.byref(creation),
                        ctypes.byref(exit_),
                        ctypes.byref(kernel),
                        ctypes.byref(user),
                    )
                    if not ok:
                        return None
                    # FILETIME is 100ns ticks since 1601-01-01 UTC.
                    ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                    return (ticks / 1e7) - 11644473600.0
                finally:
                    ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]
            except (OSError, AttributeError, ValueError):
                return None

    except (OSError, ValueError, subprocess.SubprocessError):
        return None

    return None


def _read_holder(path: Path) -> Optional[Dict[str, Any]]:
    """Read the lock file's holder identity.

    Backward compat: a bare integer (legacy format from earlier NIMA
    versions) is parsed into ``{"pid": N, "legacy": True}``. A holder
    dict missing ``start_time`` falls back to PID-alive-only liveness.
    Returns ``None`` for empty/missing/garbled files — caller treats
    that as "owner unknown, fast-rotate is OK".
    """
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    # Try JSON first; fall back to legacy bare-int format.
    try:
        parsed = _json.loads(raw)
        if isinstance(parsed, dict):
            pid = parsed.get("pid")
            # Reject booleans explicitly — `bool` is a subclass of `int`
            # in Python, so `{"pid": true}` would pass a naive
            # `isinstance(pid, int)` check and then coerce to PID 1.
            # That misclassifies corrupted JSON as "live PID 1" and
            # blocks fast recovery.
            if isinstance(pid, int) and not isinstance(pid, bool):
                return parsed
    except ValueError:
        pass
    try:
        legacy_pid = int(raw)
    except ValueError:
        return None
    return {"pid": legacy_pid, "legacy": True}


def _classify_holder(holder: Optional[Dict[str, Any]]) -> Tuple[str, Optional[int]]:
    """Classify the lock's recorded holder — drives the recovery decision.

    Returns ``(status, pid)`` where status is one of:
      * ``"live"``   — PID alive AND (start_time matches OR was unrecorded)
      * ``"dead"``   — PID is gone; the kernel should already have released
                       the flock unless an inherited fd is keeping it pinned
      * ``"reused"`` — PID alive but start_time disagrees with what we
                       recorded; the int has been recycled by the OS
      * ``"unknown"``— missing/garbled lock file; rotate-on-doubt is fine

    A ``None`` start_time on the holder side (legacy lock files, or
    platforms where we couldn't read it) demotes the check to PID-alive
    only — strictly weaker but never wrong-direction (we only fast-rotate
    when we KNOW the holder is gone).
    """
    if not holder:
        return _HOLDER_UNKNOWN, None
    pid = holder.get("pid")
    # bool is an int subclass — reject explicitly so a corrupted
    # ``{"pid": true}`` blob doesn't get treated as PID 1.
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return _HOLDER_UNKNOWN, None
    try:
        os.kill(pid, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    except (OSError, ValueError):
        # OSError: no permission to signal — process exists. Assume
        # live (conservative: we wait rather than fast-rotate).
        # ValueError: Windows raises this for some out-of-range PIDs;
        # treat the same as "exists, can't probe" rather than crashing
        # the contention loop.
        alive = True
    if not alive:
        return _HOLDER_DEAD, pid
    recorded = holder.get("start_time")
    if not isinstance(recorded, (int, float)):
        return _HOLDER_LIVE, pid
    actual = _process_start_time(pid)
    if actual is None:
        # We recorded a start_time but can't verify it now (permission
        # changed, /proc unavailable). Trust PID-alive — never the other
        # way around, since false-DEAD would be a correctness bug.
        return _HOLDER_LIVE, pid
    # 2-second tolerance for clock-tick rounding across reboots.
    if abs(actual - float(recorded)) > 2.0:
        return _HOLDER_REUSED, pid
    return _HOLDER_LIVE, pid


def _write_holder_identity(fd: int) -> None:
    """Persist our identity into the lock file for future contenders.

    Writes JSON with PID, start_time (as we observe it for ourselves),
    host, and acquired_at. Truncates first; the lock itself serializes
    us so a partial write cannot be observed by another holder.
    Failures are logged at DEBUG and ignored — diagnostics only,
    correctness rests on the flock.
    """
    try:
        ident: Dict[str, Any] = {
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "acquired_at": time.time(),
            "version": 1,
        }
        st = _process_start_time(os.getpid())
        if st is not None:
            ident["start_time"] = st
        payload = _json.dumps(ident).encode("utf-8")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, payload)
    except OSError as exc:
        logger.debug("writer_lock: could not record identity: %s", exc)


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
    can cap wait time cleanly and release on Ctrl-C. Lock file contents
    are a JSON identity blob (pid, start_time, host, acquired_at) so
    contenders can classify the holder as live / dead / reused before
    deciding to wait or fast-rotate. Legacy bare-int PID files are
    parsed for backward compatibility and treated as PID-alive-only.

    On POSIX (macOS + Linux): ``fcntl.flock(LOCK_EX | LOCK_NB)``.
    On Windows: ``msvcrt.locking(LK_NBLCK)`` on byte 0 of the lock
    file. Both backends release the lock automatically when the process
    exits, so a clean SIGKILL / task-kill never leaves a stale lock.
    The stale-lock case we DO recover from is fork-inherited fds: if a
    holder forked a child that didn't ``exec`` away (so FD_CLOEXEC
    didn't fire) and the parent died, the kernel keeps the flock alive
    via the inherited fd. Early-liveness probing classifies the holder
    as ``dead`` in <1s and rotates the lock file inode so the inherited
    fd is no longer blocking us.

    .. note::
       The rotation path has a small known race: if two contenders
       both observe a stale lock at the same instant, both can rotate
       and briefly hold "the" lock against different inodes (for the
       few ms before the second rotator's path overwrite is observed
       by future contenders). This race window is bounded — recovery
       happens at most once per acquire — and the highest-value caller
       (the API migration gate) runs idempotent SQL so the race is
       harmless there. Backfill scripts running concurrently with a
       crash recovery should be operator-staged, not run unattended.
    """
    path = lock_path or _writer_lock_path()

    def _open_lock_fd(p: Path) -> int:
        # O_CREAT so concurrent first-run doesn't race; O_RDWR so we can
        # write our identity for diagnostics. O_CLOEXEC at open time —
        # vs setting FD_CLOEXEC after open — closes the race window
        # where a fork() between open() and the fcntl() call could leak
        # the fd to a child and pin the lock past our death.
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        fd = os.open(str(p), flags, 0o644)
        # Belt-and-suspenders: if O_CLOEXEC isn't honored (older kernels,
        # macOS quirks), set FD_CLOEXEC explicitly. Best-effort on
        # Windows where the concept is OS-handle-specific.
        try:
            import fcntl as _fcntl_mod
            cur = _fcntl_mod.fcntl(fd, _fcntl_mod.F_GETFD)
            _fcntl_mod.fcntl(fd, _fcntl_mod.F_SETFD, cur | _fcntl_mod.FD_CLOEXEC)
        except (ImportError, OSError):
            pass
        return fd

    def _try_rotate(current_fd: int, holder_status: str, holder_pid: Optional[int]) -> int:
        """Verify the lock is still blocked, then rotate to a fresh inode.

        Returns the new fd (caller takes ownership). The verify step
        protects against the common false-positive where the holder's
        flock has actually been released by the kernel between our
        first contention probe and now — in that case rotation would
        be needless churn (and could race with another contender).
        """
        try:
            _flock_exclusive_nb(current_fd)
            # The lock just became free — caller will detect via the
            # outer loop's next iteration. Release immediately so the
            # caller's break-on-acquire path can take it cleanly.
            _flock_unlock(current_fd)
            return current_fd
        except OSError:
            pass  # still blocked — safe to rotate
        logger.warning(
            "writer_lock: rotating stale lock %s (holder=%s pid=%s)",
            path, holder_status, holder_pid,
        )
        try:
            os.close(current_fd)
        except OSError:
            pass
        try:
            path.unlink()
        except OSError:
            pass
        return _open_lock_fd(path)

    fd = _open_lock_fd(path)
    deadline = time.monotonic() + max(0.0, timeout)
    acquired = False
    stale_rotations = 0
    probed = False
    try:
        while True:
            try:
                _flock_exclusive_nb(fd)
                acquired = True
                break
            except OSError as _lock_exc:
                if not _is_lock_contention(_lock_exc):
                    raise

                # Early liveness probe — runs once on the first contention
                # event rather than waiting for the deadline. If the
                # holder is provably dead/reused we rotate immediately,
                # cutting recovery from `timeout` seconds (e.g. 30s for
                # the API startup gate) to a few hundred milliseconds.
                # If the holder is live, fall through to the polling
                # loop and wait normally.
                if not probed:
                    probed = True
                    holder = _read_holder(path)
                    probe_status, probe_pid = _classify_holder(holder)
                    # UNKNOWN is ambiguous: a live holder briefly shows
                    # an empty / partial file in the window between
                    # ``ftruncate`` and ``write`` inside
                    # ``_write_holder_identity``. Rotating during that
                    # window would unlink a legitimately-held inode and
                    # let a second writer in. Wait a short interval and
                    # re-probe — much longer than any reasonable
                    # identity-write completes in (microseconds), so a
                    # mid-write race resolves to LIVE on re-read while
                    # genuinely-corrupted lock files stay UNKNOWN and
                    # are then treated as effectively stale.
                    if probe_status == _HOLDER_UNKNOWN:
                        time.sleep(0.05)
                        holder = _read_holder(path)
                        probe_status, probe_pid = _classify_holder(holder)
                    if probe_status in (_HOLDER_DEAD, _HOLDER_REUSED, _HOLDER_UNKNOWN):
                        if stale_rotations < 1:
                            fd = _try_rotate(fd, probe_status, probe_pid)
                            stale_rotations += 1
                            continue

                if time.monotonic() >= deadline:
                    # Re-read holder at deadline rather than reusing the
                    # first-contention probe — over a 30s wait the lock
                    # may have been handed off, and a stale repr in the
                    # error message misleads ops triage.
                    holder = _read_holder(path)
                    cur_status, cur_pid = _classify_holder(holder)
                    held_for = "?"
                    if holder:
                        acquired_at = holder.get("acquired_at")
                        if isinstance(acquired_at, (int, float)):
                            held_for = f"{time.time() - float(acquired_at):.1f}s"
                    holder_repr = (
                        f"pid={cur_pid} status={cur_status}"
                        if cur_pid is not None else "unknown"
                    )
                    raise TimeoutError(
                        f"writer_lock: could not acquire {path} within "
                        f"{timeout:.1f}s (holder: {holder_repr}, age={held_for}). "
                        "Stop the other writer or raise the timeout."
                    ) from None
                time.sleep(0.2)

        _write_holder_identity(fd)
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
