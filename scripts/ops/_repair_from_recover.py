#!/usr/bin/env python3
"""Load the sqlite3 .recover SQL dump into a fresh NIMA DB.

The default repair path failed because VACUUM INTO could not tolerate
the orphaned pages in the source. ``sqlite3 .recover`` already
produced a clean SQL dump at
``~/.nima/backups/nima.db.recovered.sql`` (33s, 1.29M lines, zero
stderr).

This script:
  1. Decodes the SQL dump as latin-1 (byte-safe, never raises on
     non-UTF-8 bytes in memory text).
  2. Strips ``CREATE VIRTUAL TABLE memories_vec`` and every
     ``INSERT INTO memories_vec*`` row — vec0 shadow tables cannot
     be loaded from text dumps, so we rebuild the index from
     ``memory_nodes.embedding`` afterwards.
  3. Executes the rest of the dump via ``executescript`` on a fresh
     sqlean+sqlite_vec connection at
     ``~/.nima/memory/nima.db.repaired``.
  4. Rebuilds ``memories_vec`` from ``memory_nodes.embedding``.
  5. Rebuilds FTS5 and runs ``PRAGMA quick_check``.
"""

from __future__ import annotations

import re
import subprocess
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


def _stream_clean_sql(src: Path, dst: Path) -> tuple[int, int]:
    """Copy *src* to *dst* line-by-line, stripping sqlite3 CLI dot-commands
    and every CREATE / INSERT referencing memories_vec.

    Returns (lines_in, lines_out).
    """
    lines_in = 0
    lines_out = 0
    skip_vec_block = False
    with src.open("rb") as fin, dst.open("wb") as fout:
        for raw_line in fin:
            lines_in += 1
            try:
                line = raw_line.decode("latin-1")
            except Exception:
                fout.write(raw_line)
                lines_out += 1
                continue

            stripped = line.lstrip()
            # sqlite3 CLI dot-commands are not valid SQL
            if stripped.startswith("."):
                continue
            # Skip memories_vec DDL/DML
            low = stripped.lower()
            if low.startswith("create virtual table") and "memories_vec" in low:
                skip_vec_block = True
            if skip_vec_block:
                if ";" in line:
                    skip_vec_block = False
                continue
            if low.startswith("insert into") and "memories_vec" in low:
                continue
            if (
                low.startswith("create table")
                and ("memories_vec_chunks" in low or "memories_vec_rowids" in low
                     or "memories_vec_vector" in low or "memories_vec_info" in low)
            ):
                # vec0 shadow tables — let sqlite_vec rebuild them
                skip_vec_block = True
                if ";" in line:
                    skip_vec_block = False
                continue

            fout.write(raw_line)
            lines_out += 1
    return lines_in, lines_out


def main() -> int:
    sql_path = Path.home() / ".nima/backups/nima.db.recovered.sql"
    cleaned = Path.home() / ".nima/backups/nima.db.recovered.cleaned.sql"
    dest = Path.home() / ".nima/memory/nima.db.repaired"

    if not sql_path.exists():
        print(
            f"ERROR: {sql_path} not found - run `sqlite3 backup .recover` first",
            file=sys.stderr,
        )
        return 1

    if dest.exists():
        dest.unlink()
    for ext in ("-wal", "-shm"):
        p = Path(str(dest) + ext)
        if p.exists():
            p.unlink()

    print(f"step 1: stream-clean {sql_path} ({sql_path.stat().st_size / 1e6:.1f} MB)",
          flush=True)
    t0 = time.perf_counter()
    n_in, n_out = _stream_clean_sql(sql_path, cleaned)
    print(
        f"  {n_in} lines in, {n_out} lines out, "
        f"{(time.perf_counter() - t0):.1f}s",
        flush=True,
    )

    print(f"step 2: load via sqlite3 CLI into {dest}", flush=True)
    t0 = time.perf_counter()
    with cleaned.open("rb") as fin:
        proc = subprocess.run(
            ["sqlite3", str(dest)],
            stdin=fin,
            capture_output=True,
        )
    print(f"  sqlite3 load {(time.perf_counter() - t0):.1f}s rc={proc.returncode}",
          flush=True)
    if proc.returncode != 0:
        err = proc.stderr.decode("latin-1", errors="replace")
        print(f"  stderr (first 500 chars): {err[:500]}", file=sys.stderr)
    else:
        err = proc.stderr.decode("latin-1", errors="replace")
        if err.strip():
            print(f"  stderr (non-fatal): {err[:500]}", flush=True)

    print("step 3: reopen with sqlean+sqlite_vec", flush=True)
    c = sqlean.connect(str(dest))
    if _HAS_VEC:
        c.enable_load_extension(True)
        sqlite_vec.load(c)
        c.enable_load_extension(False)

    print("checking integrity", flush=True)
    try:
        rows = c.execute("PRAGMA quick_check").fetchall()
        first = rows[0][0] if rows else "empty"
        print(f"  quick_check: {first} ({len(rows)} rows)", flush=True)
        if rows and first != "ok":
            for r in rows[:5]:
                print(f"    {r[0]}", flush=True)
    except Exception as exc:
        print(f"  quick_check raised: {exc}", flush=True)

    for t in (
        "memory_nodes",
        "memory_fts",
        "memory_edges",
        "hebbian_edges",
        "response_patterns",
        "admission_keys",
    ):
        try:
            n = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            print(f"  {t}: {n}", flush=True)
        except Exception as exc:
            print(f"  {t}: ERR {exc}", flush=True)

    print("rebuilding memories_vec from memory_nodes.embedding", flush=True)
    try:
        c.execute(
            "CREATE VIRTUAL TABLE memories_vec USING vec0("
            "memory_id INTEGER PRIMARY KEY, embedding float[768])"
        )
    except Exception as exc:
        print(f"  create vec0 failed: {exc}", flush=True)

    t0 = time.perf_counter()
    inserted = 0
    skipped = 0
    for row in c.execute(
        "SELECT id, embedding FROM memory_nodes WHERE embedding IS NOT NULL"
    ).fetchall():
        mid, blob = row
        if not blob:
            skipped += 1
            continue
        n = len(blob) // 4
        if n != 768:
            skipped += 1
            continue
        try:
            c.execute(
                "INSERT INTO memories_vec(memory_id, embedding) VALUES (?, ?)",
                (int(mid), blob),
            )
            inserted += 1
        except Exception:
            skipped += 1
    c.commit()
    print(
        f"  vec0 insert: {inserted} rows in {(time.perf_counter() - t0):.1f}s "
        f"({skipped} skipped)",
        flush=True,
    )

    try:
        t0 = time.perf_counter()
        c.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
        c.commit()
        print(f"  fts5 rebuild {(time.perf_counter() - t0):.1f}s", flush=True)
    except Exception as exc:
        print(f"  fts5 rebuild failed: {exc}", flush=True)

    try:
        rows = c.execute("PRAGMA quick_check").fetchall()
        first = rows[0][0] if rows else "empty"
        print(f"final quick_check: {first} ({len(rows)} rows)", flush=True)
    except Exception as exc:
        print(f"final quick_check raised: {exc}", flush=True)

    c.close()
    size = dest.stat().st_size
    print(
        f"\nOK: sidecar at {dest} ({size} bytes, {size / 1e6:.1f} MB)",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
