#!/usr/bin/env python3
"""Repair the NIMA unified DB via VACUUM INTO + FTS5 rebuild.

Modes:
    --dry-run (default): report what would be done, don't write.
    --execute: write the repaired copy to <NIMA_DB_PATH>.repaired.
               Does NOT swap the files — the operator is responsible
               for the atomic swap after review.

Output on --execute:
    Opens the source, runs VACUUM INTO to the .repaired path (which
    rebuilds every B-tree page, reclaims orphaned pages, and produces
    a fresh file), applies apply_safety_pragmas to the copy, issues
    INSERT INTO memory_fts(memory_fts) VALUES('rebuild') to rebuild
    the FTS5 shadow tables, runs PRAGMA integrity_check on the copy,
    and prints per-table row count deltas.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nima_core.storage import open_nima_db

from nima_core.storage.db_health import apply_safety_pragmas, run_integrity_check  # noqa: E402

_TABLES_TO_DIFF = (
    "memory_nodes",
    "memories_vec",
    "memory_fts",
    "hebbian_edges",
    "memory_edges",
    "response_patterns",
    "admission_keys",
)


def _count(conn: sqlite3.Connection, table: str):
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.Error:
        return None


def _counts(conn: sqlite3.Connection) -> dict:
    return {t: _count(conn, t) for t in _TABLES_TO_DIFF}


def _diff(before: dict, after: dict) -> Iterable[str]:
    for t in _TABLES_TO_DIFF:
        b, a = before.get(t), after.get(t)
        marker = "" if b == a else "  !!"
        yield f"  {t:22s}  before={b}  after={a}{marker}"


def main(argv: list | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", default=True)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args(argv)
    if args.execute:
        args.dry_run = False

    src = Path(os.environ.get("NIMA_DB_PATH") or "~/.nima/memory/nima.db").expanduser()
    if not src.exists():
        print(f"ERROR: {src} does not exist", file=sys.stderr)
        return 2

    print(f"source: {src}  ({src.stat().st_size} bytes)")

    src_conn = open_nima_db(src, readonly=True)
    try:
        before = _counts(src_conn)
        ok_before, details_before = run_integrity_check(src_conn)
    finally:
        src_conn.close()
    print(f"source integrity: ok={ok_before} details={details_before[:200]!r}")
    print("source counts:")
    for t, c in before.items():
        print(f"  {t:22s}  {c}")

    if args.dry_run:
        print("\nDRY RUN - no repaired copy written. Pass --execute to repair.")
        return 0

    repaired = Path(str(src) + ".repaired")
    if repaired.exists():
        print(f"WARNING: {repaired} already exists; removing")
        repaired.unlink()

    t0 = time.perf_counter()
    src_conn = open_nima_db(src, readonly=True)
    try:
        apply_safety_pragmas(src_conn)
        src_conn.execute("VACUUM INTO ?", (str(repaired),))
    finally:
        src_conn.close()
    print(
        f"VACUUM INTO: {(time.perf_counter() - t0):.1f}s -> "
        f"{repaired} ({repaired.stat().st_size} bytes)"
    )

    dst_conn = open_nima_db(str(repaired))
    try:
        apply_safety_pragmas(dst_conn)
        try:
            t0 = time.perf_counter()
            dst_conn.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
            dst_conn.commit()
            print(f"FTS5 rebuild: {(time.perf_counter() - t0):.1f}s")
        except sqlite3.Error as exc:
            print(f"FTS5 rebuild failed (table may not exist): {exc}")
        ok_after, details_after = run_integrity_check(dst_conn)
        after = _counts(dst_conn)
    finally:
        dst_conn.close()
    print(f"repaired integrity: ok={ok_after} details={details_after[:200]!r}")
    print("row count deltas:")
    for line in _diff(before, after):
        print(line)

    if not ok_after:
        print(
            "\nFAIL: repaired copy does not pass integrity_check; "
            "do NOT swap",
            file=sys.stderr,
        )
        return 5

    print(f"\nOK: repaired copy at {repaired}")
    print("Next (manual):")
    print(f"  mv {src} {src}.bad.$(date +%Y%m%d%H%M%S)")
    print(f"  mv {repaired} {src}")
    print("  restart the API and verify with bench_retrieve.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
