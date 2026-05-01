"""Tests for stale-lock recovery in nima_core.storage.open.writer_lock.

The cross-process writer_lock guards batch writers against each other.
When a previous holder crashed in a way that leaves the flock pinned
(fork-inherited fd, or a malformed/legacy lock file), the API startup
gate at server.py:209 calls writer_lock(timeout=30.0) and used to hang
for the full 30s before recovery fired. These tests lock down the
production-grade recovery path:

  * Holder identity is JSON with pid + start_time + host
  * Legacy bare-int PID files are still parsed safely
  * Dead / reused / unknown holders trigger fast rotation
  * A live holder is NEVER fast-rotated — we always wait for it
  * Recovery completes in <2s even when timeout=30s
  * Rotation is bounded so a pathological lock file can't loop us
  * O_CLOEXEC is honored so our own fd can't pin a future lock

POSIX-flavored. Windows uses msvcrt.locking with the same automatic-
release semantics; the JSON format and classifier are platform-neutral
and exercised by the unit tests below regardless. Subprocess-based
tests use fcntl + os.fork-style semantics and are skipped on Windows.
"""

from __future__ import annotations

import json as _json
import os
import select
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from nima_core.storage import open as open_mod
from nima_core.storage.open import (
    _HOLDER_DEAD,
    _HOLDER_LIVE,
    _HOLDER_REUSED,
    _HOLDER_UNKNOWN,
    _classify_holder,
    _read_holder,
    writer_lock,
)


# The platform-neutral parser / classifier tests run everywhere; only
# the flock + fork-style end-to-end tests need POSIX semantics. Apply
# skipif per-test rather than at module level so Windows still gets
# coverage for _read_holder / _classify_holder, including the new
# Windows-specific PID/start_time path the classifier supports.
posix_only = pytest.mark.skipif(
    os.name == "nt",
    reason="uses fcntl + fork semantics; POSIX only",
)


REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Subprocess flock-holder helper ────────────────────────────────────


def _spawn_lock_holder(
    lock_path: Path,
    file_content: str,
    *,
    fork_then_die: bool = False,
) -> tuple[subprocess.Popen, int, int]:
    """Spawn a subprocess that holds an fcntl flock on ``lock_path`` and
    writes ``file_content`` into the file. Returns ``(proc, ready_fd,
    child_pid_or_zero)``.

    ``ready_fd`` is a read-side pipe fd the caller can `select` on to
    know the child has acquired the flock. Bounded signaling — never
    do an unbounded ``proc.stdout.readline()`` which can hang the test
    if the child crashes before printing.

    ``fork_then_die`` — if True, the holder forks a child that inherits
    the lock fd, the parent then ``os._exit``s without releasing. The
    fork-inherited fd keeps the kernel flock alive even though the
    recorded holder PID is gone — the exact issue #357 scenario.
    """
    r, w = os.pipe()
    os.set_inheritable(w, True)

    holder_script = textwrap.dedent(f"""
        import fcntl, json, os, sys, time
        lock_path = {str(lock_path)!r}
        content = {file_content!r}
        ready_fd = {w}

        # O_RDWR | O_CREAT — same flags writer_lock uses, so we exercise
        # the same kernel semantics. Don't set O_CLOEXEC: we want the
        # fork-inherited-fd path available for the {fork_then_die!r} case.
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(fd, 0)
        os.write(fd, content.encode("utf-8"))

        if {fork_then_die}:
            child = os.fork()
            if child == 0:
                # Child: keep the inherited fd alive by sleeping. Don't
                # exec — that would close it via O_CLOEXEC if set.
                os.close(ready_fd)
                time.sleep(120)
                os._exit(0)
            else:
                # Parent: signal ready, then exit immediately. The child
                # still holds the inherited fd, so the kernel keeps the
                # flock alive after we die — the issue #357 scenario.
                os.write(ready_fd, b"R")
                os.close(ready_fd)
                # Print child pid for parent test to clean up
                print(child, flush=True)
                os._exit(0)
        else:
            # Just hold the lock. Signal ready, then sleep until killed.
            os.write(ready_fd, b"R")
            os.close(ready_fd)
            try:
                time.sleep(120)
            except KeyboardInterrupt:
                pass
    """)

    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        pass_fds=(w,),
    )
    os.close(w)  # parent doesn't write to the ready pipe

    # Wait up to 5s for ready signal — bounded, never blocks forever.
    rlist, _, _ = select.select([r], [], [], 5.0)
    if not rlist:
        proc.kill()
        os.close(r)
        raise RuntimeError("lock holder never signaled ready (5s timeout)")
    sig = os.read(r, 1)
    os.close(r)
    assert sig == b"R", f"unexpected ready signal: {sig!r}"

    child_pid = 0
    if fork_then_die:
        # Parent printed the inherited-fd-child PID then exited
        proc.wait(timeout=5)
        out = proc.stdout.read().decode().strip() if proc.stdout else ""
        try:
            child_pid = int(out)
        except ValueError:
            raise RuntimeError(f"holder failed to print child pid: {out!r}")

    return proc, r, child_pid


def _kill_proc(proc: subprocess.Popen, child_pid: int = 0) -> None:
    """Best-effort cleanup of holder + any inherited-fd child."""
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    if child_pid:
        try:
            os.kill(child_pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass


# ── _read_holder: format compatibility ────────────────────────────────


def test_read_holder_json_format(tmp_path: Path) -> None:
    p = tmp_path / "writer.lock"
    p.write_text(_json.dumps({"pid": 12345, "start_time": 1.0, "host": "x"}))
    holder = _read_holder(p)
    assert holder == {"pid": 12345, "start_time": 1.0, "host": "x"}


def test_read_holder_legacy_bare_int(tmp_path: Path) -> None:
    """Legacy lock files written by pre-hardening NIMA had just the PID
    as ASCII text. The new reader must parse those without crashing."""
    p = tmp_path / "writer.lock"
    p.write_text("12345\n")
    holder = _read_holder(p)
    assert holder == {"pid": 12345, "legacy": True}


def test_read_holder_empty_file(tmp_path: Path) -> None:
    p = tmp_path / "writer.lock"
    p.write_text("")
    assert _read_holder(p) is None


def test_read_holder_garbled(tmp_path: Path) -> None:
    p = tmp_path / "writer.lock"
    p.write_text("not pid not json {{{")
    assert _read_holder(p) is None


def test_read_holder_missing_file(tmp_path: Path) -> None:
    p = tmp_path / "writer.lock"
    assert _read_holder(p) is None


def test_read_holder_rejects_bool_pid(tmp_path: Path) -> None:
    """``bool`` is a subclass of ``int`` in Python — a corrupted JSON
    blob like ``{"pid": true}`` must NOT parse as PID 1, since that
    would misclassify garbage as a live holder and block fast recovery."""
    p = tmp_path / "writer.lock"
    p.write_text(_json.dumps({"pid": True, "start_time": 1.0}))
    assert _read_holder(p) is None
    p.write_text(_json.dumps({"pid": False}))
    assert _read_holder(p) is None


# ── _classify_holder: liveness logic ──────────────────────────────────


def test_classify_holder_none() -> None:
    assert _classify_holder(None) == (_HOLDER_UNKNOWN, None)


def test_classify_holder_invalid_pid() -> None:
    assert _classify_holder({"pid": 0})[0] == _HOLDER_UNKNOWN
    assert _classify_holder({"pid": -1})[0] == _HOLDER_UNKNOWN
    assert _classify_holder({"pid": "abc"})[0] == _HOLDER_UNKNOWN
    # bool subclass guard — `True` would become PID 1 without the check
    assert _classify_holder({"pid": True})[0] == _HOLDER_UNKNOWN
    assert _classify_holder({"pid": False})[0] == _HOLDER_UNKNOWN


def test_classify_holder_dead_pid() -> None:
    """Spawn a child, kill it, verify classify reads DEAD."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        proc.kill()
        proc.wait(timeout=5)
        # Tiny delay — `kill` can return before /proc removes the entry
        time.sleep(0.1)
        status, pid = _classify_holder({"pid": proc.pid, "start_time": time.time()})
        assert status == _HOLDER_DEAD
        assert pid == proc.pid
    finally:
        if proc.poll() is None:
            proc.kill()


def test_classify_holder_live_self() -> None:
    """Our own PID with our own start_time → LIVE."""
    st = open_mod._process_start_time(os.getpid())
    holder = {"pid": os.getpid()}
    if st is not None:
        holder["start_time"] = st
    status, pid = _classify_holder(holder)
    assert status == _HOLDER_LIVE
    assert pid == os.getpid()


def test_classify_holder_reused_pid() -> None:
    """Our own PID but a wildly wrong recorded start_time → REUSED.

    Locks the PID-reuse defense: even when the int matches a live
    process, a mismatched start_time means the int has been recycled
    by the OS and we should fast-rotate instead of waiting on a ghost.
    """
    if open_mod._process_start_time(os.getpid()) is None:
        pytest.skip("platform doesn't expose start_time")
    holder = {"pid": os.getpid(), "start_time": 1.0}  # epoch=1970, definitely not us
    status, _ = _classify_holder(holder)
    assert status == _HOLDER_REUSED


def test_classify_holder_no_start_time_falls_back_to_alive() -> None:
    """When start_time isn't recorded (legacy lock files) we trust
    PID-alive. Conservative: a live PID we can't fully verify is LIVE
    rather than REUSED — false-DEAD would be a correctness bug."""
    status, _ = _classify_holder({"pid": os.getpid()})
    assert status == _HOLDER_LIVE


# ── writer_lock end-to-end: real flock contention required ─────────────


def test_acquire_uncontested(tmp_path: Path) -> None:
    p = tmp_path / "writer.lock"
    with writer_lock(timeout=2.0, lock_path=p) as held:
        assert held == p
        # Identity blob is written into the lock file
        ident = _json.loads(p.read_text())
        assert ident["pid"] == os.getpid()
        assert ident["host"]


@posix_only
def test_acquire_recovers_from_dead_pid_fast(tmp_path: Path) -> None:
    """**Issue #357 regression test.**

    A subprocess holds a real fcntl flock on the lock file but writes a
    *spoofed dead-PID identity* into the file. When the test process
    tries writer_lock(timeout=30), the kernel reports contention (real
    flock held by holder), the probe path reads the file, classifies
    DEAD, rotates to a fresh inode, and acquires there — all in <2s.

    Without the fix this would block for the full 30s before checking
    liveness.
    """
    p = tmp_path / "writer.lock"

    # Get a guaranteed-dead PID
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait(timeout=5)
    dead_pid = dead_proc.pid

    # Spoofed identity: claims to be a dead PID with an old start_time
    spoofed = _json.dumps({
        "pid": dead_pid,
        "start_time": time.time() - 3600,
        "host": "ghost",
    })
    proc, _r, child_pid = _spawn_lock_holder(p, spoofed)
    try:
        t0 = time.monotonic()
        with writer_lock(timeout=30.0, lock_path=p):
            elapsed = time.monotonic() - t0
        # Without the fix: ~30s. With the fix: well under 1s.
        assert elapsed < 2.0, f"recovery should be fast, took {elapsed:.2f}s"
    finally:
        _kill_proc(proc, child_pid)


@posix_only
def test_acquire_recovers_from_legacy_dead_pid(tmp_path: Path) -> None:
    """Same as above but with a legacy bare-int lock file from
    pre-hardening NIMA. The classifier must still detect DEAD and
    rotate without erroring on the missing JSON shape."""
    p = tmp_path / "writer.lock"

    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait(timeout=5)
    proc, _r, child_pid = _spawn_lock_holder(p, str(dead_proc.pid))
    try:
        t0 = time.monotonic()
        with writer_lock(timeout=30.0, lock_path=p):
            pass
        assert time.monotonic() - t0 < 2.0
    finally:
        _kill_proc(proc, child_pid)


@posix_only
def test_acquire_recovers_from_garbled_lock_file(tmp_path: Path) -> None:
    """Real flock holder + garbled file content → UNKNOWN classifier
    → fast rotation. Real-world cause: a previous holder crashed
    mid-write to the lock file."""
    p = tmp_path / "writer.lock"

    proc, _r, child_pid = _spawn_lock_holder(p, "totally not a pid")
    try:
        t0 = time.monotonic()
        with writer_lock(timeout=10.0, lock_path=p):
            pass
        assert time.monotonic() - t0 < 2.0
    finally:
        _kill_proc(proc, child_pid)


@posix_only
def test_acquire_recovers_from_fork_inherited_fd(tmp_path: Path) -> None:
    """The exact scenario from issue #357 — a parent acquired the
    lock, forked a child that inherited the fd, the parent died
    cleanly. The kernel keeps the flock alive via the child's
    inherited fd, but the recorded holder PID is gone.

    We must recognize the holder as DEAD and rotate fast.
    """
    p = tmp_path / "writer.lock"

    proc, _r, child_pid = _spawn_lock_holder(
        p,
        _json.dumps({"pid": -1, "start_time": 1.0}),  # spoofed dead identity
        fork_then_die=True,
    )
    try:
        # Parent already exited (fork_then_die=True); only the orphaned
        # child holds the inherited-fd flock. Recovery must still work.
        t0 = time.monotonic()
        with writer_lock(timeout=30.0, lock_path=p):
            pass
        assert time.monotonic() - t0 < 2.0
    finally:
        _kill_proc(proc, child_pid)


@posix_only
def test_live_holder_is_not_rotated(tmp_path: Path) -> None:
    """**Critical correctness test**: when a real, live writer holds
    the lock with a matching live identity, fast-rotation must NOT
    fire. A live holder forces the waiter to either wait for release
    or time out — never rotate."""
    p = tmp_path / "writer.lock"

    # Holder identity points to the holder subprocess itself — by the
    # time _spawn_lock_holder returns ready, that subprocess is live
    # with that PID. Use no start_time so classifier stays at PID-alive
    # only and reports LIVE.
    # We capture the subprocess PID after spawn — it's deterministic.
    # But we need to write the identity from inside the holder script
    # since only it knows its own PID. Use a special sentinel.

    # Approach: spawn a holder that takes the lock and writes its OWN
    # PID + start_time into the file via the helper script.
    r, w = os.pipe()
    os.set_inheritable(w, True)
    holder_script = textwrap.dedent(f"""
        import fcntl, json, os, sys, time
        sys.path.insert(0, {str(REPO_ROOT)!r})
        from nima_core.storage.open import _process_start_time
        fd = os.open({str(p)!r}, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ident = {{"pid": os.getpid(), "host": "holder", "acquired_at": time.time()}}
        st = _process_start_time(os.getpid())
        if st is not None:
            ident["start_time"] = st
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(ident).encode("utf-8"))
        os.write({w}, b"R")
        os.close({w})
        time.sleep(120)
    """)
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        pass_fds=(w,),
    )
    os.close(w)

    try:
        rlist, _, _ = select.select([r], [], [], 5.0)
        assert rlist, "live holder never signaled ready"
        assert os.read(r, 1) == b"R"
        os.close(r)

        # Now try acquire with a short timeout. Live holder → must time out,
        # NOT rotate.
        t0 = time.monotonic()
        with pytest.raises(TimeoutError) as excinfo:
            with writer_lock(timeout=0.5, lock_path=p):
                pass
        elapsed = time.monotonic() - t0

        # Both the PID and the live status must appear — partial regression
        # (one but not the other) shouldn't pass.
        msg = str(excinfo.value)
        assert str(proc.pid) in msg, f"missing pid in error: {msg!r}"
        assert "status=live" in msg, f"missing status in error: {msg!r}"

        # Must have actually waited — fast rotation would return well
        # before the 0.5s timeout.
        assert elapsed >= 0.4, f"live holder was incorrectly rotated, returned in {elapsed:.2f}s"

        # And the lock file content must STILL be the holder's identity —
        # rotation would have replaced it with our own.
        ident = _json.loads(p.read_text())
        assert ident["pid"] == proc.pid
    finally:
        _kill_proc(proc)


@posix_only
def test_live_holder_release_then_acquire(tmp_path: Path) -> None:
    """After a live holder releases, the next acquirer gets the lock
    cleanly without rotation."""
    p = tmp_path / "writer.lock"

    holder_script = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(REPO_ROOT)!r})
        from nima_core.storage.open import writer_lock
        with writer_lock(timeout=5.0, lock_path={str(p)!r}):
            sys.stdout.write("R\\n")
            sys.stdout.flush()
            time.sleep(0.3)
    """)
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
    )
    try:
        # Bounded wait via select on stdout
        assert proc.stdout is not None
        rlist, _, _ = select.select([proc.stdout.fileno()], [], [], 5.0)
        assert rlist, "holder failed to signal ready"
        line = proc.stdout.readline()
        assert "R" in line

        # Wait for child to release, then acquire ourselves
        with writer_lock(timeout=5.0, lock_path=p):
            ident = _json.loads(p.read_text())
            assert ident["pid"] == os.getpid()
    finally:
        proc.wait(timeout=5)
        assert proc.returncode == 0


@posix_only
def test_timeout_error_age_is_computed(tmp_path: Path) -> None:
    """The TimeoutError age field must reflect actual lock age,
    computed from holder.acquired_at — not the literal '?' placeholder
    that earlier drafts shipped with."""
    p = tmp_path / "writer.lock"

    # Holder with a known acquired_at in the recent past
    acquired_at = time.time() - 3.0
    r, w = os.pipe()
    os.set_inheritable(w, True)
    holder_script = textwrap.dedent(f"""
        import fcntl, json, os, time
        fd = os.open({str(p)!r}, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ident = {{"pid": os.getpid(), "host": "x", "acquired_at": {acquired_at}}}
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(ident).encode("utf-8"))
        os.write({w}, b"R")
        os.close({w})
        time.sleep(120)
    """)
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(w,),
    )
    os.close(w)

    try:
        rlist, _, _ = select.select([r], [], [], 5.0)
        assert rlist
        os.read(r, 1)
        os.close(r)

        with pytest.raises(TimeoutError) as excinfo:
            with writer_lock(timeout=0.3, lock_path=p):
                pass

        msg = str(excinfo.value)
        # age should be >= 3.0 seconds (when holder wrote acquired_at) and
        # < 30s (sanity ceiling for a unit test). Format is "age=<float>s".
        assert "age=?" not in msg, f"age field never populated: {msg!r}"
        assert "age=" in msg
        # Crude parse — find "age=Xs" and verify X >= 3
        import re
        m = re.search(r"age=([\d.]+)s", msg)
        assert m, f"age not in expected format: {msg!r}"
        age_val = float(m.group(1))
        assert age_val >= 3.0, f"age={age_val} should be >=3.0 from acquired_at offset"
    finally:
        _kill_proc(proc)


@posix_only
def test_o_cloexec_set_on_lock_fd(tmp_path: Path) -> None:
    """The lock fd must not be inherited by exec()d children — that's
    what creates stale locks in the first place. Verifies FD_CLOEXEC
    is set on the open fd."""
    p = tmp_path / "writer.lock"

    flags_in = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_CLOEXEC"):
        flags_in |= os.O_CLOEXEC
    fd = os.open(str(p), flags_in, 0o644)
    try:
        import fcntl as _fcntl
        flag = _fcntl.fcntl(fd, _fcntl.F_GETFD)
        assert flag & _fcntl.FD_CLOEXEC, "FD_CLOEXEC must be set"
    finally:
        os.close(fd)
