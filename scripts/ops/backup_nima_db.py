#!/usr/bin/env python3
"""Snapshot the NIMA unified DB via SQLite's online backup API.

Uses ``sqlite3.Connection.backup()`` so the snapshot is transactionally
consistent even while writers are active — the backup API copies pages
under SQLite's own locking and includes any committed-but-unflushed WAL
content. A pre-checkpoint is run so the WAL stays compact.

The destination is fsynced and verified by reopening it and running
``PRAGMA integrity_check`` before the script exits non-zero on failure.

Env:
    NIMA_DB_PATH     default ~/.nima/memory/nima.db
    NIMA_BACKUP_DIR  default ~/.nima/backups

Exit codes:
    0  backup verified
    2  source missing
    3  backup() failed
    4  integrity_check on snapshot failed
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import time
from pathlib import Path


def _env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name) or default).expanduser()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    src = _env_path("NIMA_DB_PATH", "~/.nima/memory/nima.db")
    backup_dir = _env_path("NIMA_BACKUP_DIR", "~/.nima/backups")
    backup_dir.mkdir(parents=True, exist_ok=True)

    if not src.exists():
        print(f"ERROR: {src} does not exist", file=sys.stderr)
        return 2

    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = backup_dir / f"nima.db.backup.{stamp}"

    # Use SQLite's online backup API. Unlike a filesystem copy, this
    # acquires SQLite's own page lock per chunk and produces a consistent
    # snapshot even while other connections are mid-write.
    #
    # Pre-run a FULL checkpoint so every committed WAL frame is folded
    # into the main DB file before backup() starts. PASSIVE (the prior
    # behavior) commits what it can but does not wait for active
    # writers — the snapshot could silently omit the latest committed
    # frames if a writer held the page lock during the passive sweep.
    # FULL blocks new writers and waits for active ones to finish,
    # giving us a strict "everything committed before this point lands
    # in the backup" guarantee.
    from nima_core.storage import open_nima_db
    src_conn = open_nima_db(src)
    try:
        try:
            src_conn.execute("PRAGMA wal_checkpoint(FULL)")
        except sqlite3.DatabaseError as exc:
            # Non-fatal: the backup itself is what matters. Log and
            # continue — backup() still produces a consistent copy.
            print(f"WARN: pre-backup checkpoint(FULL) failed: {exc}", file=sys.stderr)
        # Destination must match the source's connection type — sqlean's
        # backup() rejects a stdlib sqlite3 destination (TypeError:
        # "backup() argument 1 must be sqlean.dbapi2.Connection, not
        # sqlite3.Connection"). Routing the destination through
        # open_nima_db keeps both ends on the same connection flavor and
        # inherits SAFETY_PRAGMAS for the freshly created file.
        dst_conn = open_nima_db(dst)
        try:
            # sqlean.backup() does a strict C-level isinstance check for
            # sqlean.Connection and rejects our _CheckpointOnCloseConn
            # wrapper. Unwrap both ends to the raw sqlean handles for
            # the single call. We still call close() on the wrappers
            # below so the mmap-cleanup + journal-drain path runs.
            # Coupling: reads _CheckpointOnCloseConn's private `_conn`
            # slot defined in nima_core/storage/unified_db.py. A future
            # refactor of that wrapper MUST preserve `_conn` or update
            # this unwrap — otherwise sqlean.backup()'s C-level
            # isinstance check will silently reject the wrapped handle.
            def _unwrap(c):
                raw = getattr(c, "_conn", None)
                return raw if raw is not None else c
            try:
                _unwrap(src_conn).backup(_unwrap(dst_conn))
            except sqlite3.Error as exc:
                print(f"ERROR: backup() failed: {exc}", file=sys.stderr)
                return 3
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    # fsync the snapshot so the bytes are durable before we verify.
    fd = os.open(str(dst), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

    # Integrity-check the snapshot itself. Catches the rare case where
    # backup() returned ok but the destination filesystem corrupted the
    # write (very rare, but cheap to verify and the whole point of a
    # backup script is to leave a known-good artifact).
    verify_conn = sqlite3.connect(str(dst))
    try:
        rows = verify_conn.execute("PRAGMA integrity_check").fetchall()
    finally:
        verify_conn.close()
    if not rows or rows[0][0] != "ok" or len(rows) != 1:
        joined = "; ".join(str(r[0]) for r in rows[:5]) if rows else "<no rows>"
        print(
            f"ERROR: integrity_check on snapshot failed: {joined}",
            file=sys.stderr,
        )
        return 4

    dst_hash = _sha256(dst)
    print(
        f"OK: backed up {src} -> {dst} "
        f"({dst.stat().st_size} bytes, sha256={dst_hash[:12]})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
