#!/usr/bin/env python3
"""One-shot: repair the NIMA DB by removing corrupt peripheral tables.

The default ``VACUUM INTO`` path in ``repair_nima_db.py`` failed
because the on-disk corruption lives in two peripheral tables
(``nima_suppressed_memories`` auto-index and ``ner_extraction_log``).
Removing them on a working copy of the backup and then vacuuming
produces a clean sidecar.

Reads:
    ~/.nima/backups/nima.db.backup.20260414-185553   (source of truth)

Writes:
    ~/.nima/backups/nima.db.working                   (disposable)
    ~/.nima/memory/nima.db.repaired                   (sidecar; live DB untouched)

The live DB at ~/.nima/memory/nima.db is not modified by this script.
"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import sqlean
import sqlean.extensions as _sqlean_ext

_sqlean_ext.enable_all()

try:
    import sqlite_vec
    _HAS_VEC = True
except ImportError:
    _HAS_VEC = False


def _remove(path: Path) -> None:
    if path.exists():
        path.unlink()
    for ext in ("-wal", "-shm"):
        p = Path(str(path) + ext)
        if p.exists():
            p.unlink()


def main() -> int:
    backup = Path.home() / ".nima/backups/nima.db.backup.20260414-185553"
    working = Path.home() / ".nima/backups/nima.db.working"
    repaired = Path.home() / ".nima/memory/nima.db.repaired"

    if not backup.exists():
        print(f"ERROR: backup not found at {backup}", file=sys.stderr)
        return 1

    _remove(working)
    _remove(repaired)

    print("step 1: copy backup -> working", flush=True)
    t0 = time.perf_counter()
    shutil.copy2(backup, working)
    print(f"  {(time.perf_counter() - t0):.1f}s", flush=True)

    c = sqlean.connect(str(working))
    if _HAS_VEC:
        c.enable_load_extension(True)
        sqlite_vec.load(c)
        c.enable_load_extension(False)

    print("step 2: remove corrupt peripheral tables", flush=True)
    for tbl in ("nima_suppressed_memories", "ner_extraction_log"):
        try:
            t0 = time.perf_counter()
            c.execute(f"DROP TABLE IF EXISTS {tbl}")
            c.commit()
            ms = (time.perf_counter() - t0) * 1000
            print(f"  removed {tbl}: {ms:.0f}ms", flush=True)
        except Exception as exc:
            print(f"  remove {tbl} failed: {exc}", flush=True)

    print("step 3: quick_check on working", flush=True)
    try:
        rows = c.execute("PRAGMA quick_check").fetchall()
        first = rows[0][0] if rows else "empty"
        print(f"  integrity first-row: {first} ({len(rows)} rows)", flush=True)
        if rows and first != "ok":
            for r in rows[:5]:
                print(f"    {r[0]}", flush=True)
    except Exception as exc:
        print(f"  integrity raised: {exc}", flush=True)

    print("step 4: rebuild sidecar via VACUUM INTO", flush=True)
    try:
        t0 = time.perf_counter()
        c.execute("VACUUM INTO ?", (str(repaired),))
        dt = time.perf_counter() - t0
        size = repaired.stat().st_size if repaired.exists() else 0
        print(f"  {dt:.1f}s -> {size} bytes", flush=True)
    except Exception as exc:
        print(f"  vacuum failed: {exc}", flush=True)
        c.close()
        return 2

    c.close()
    print("\nOK: sidecar at", repaired)
    return 0


if __name__ == "__main__":
    sys.exit(main())
