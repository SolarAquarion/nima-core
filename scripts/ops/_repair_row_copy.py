#!/usr/bin/env python3
"""Row-level copy repair: SELECT from the backup, INSERT into a fresh DB.

Bypasses SQL text dumps entirely. Opens the backup via sqlean +
sqlite_vec, creates a fresh destination using the project's own
``get_unified_conn`` (full schema), and row-copies every known table.
Per-row try/except so one corrupt row in one table cannot wreck the
whole repair.

Reads:
    ~/.nima/backups/nima.db.backup.20260414-185553

Writes:
    ~/.nima/memory/nima.db.repaired

Live DB at ~/.nima/memory/nima.db is NOT touched.
"""

from __future__ import annotations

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


TABLES_TO_COPY = (
    "memory_nodes",
    "memory_edges",
    "memory_turns",
    "bayes_scores",
    "hebbian_edges",
    "embedding_cache",
    "nima_dream_runs",
    "nima_insights",
    "nima_patterns",
    "nima_pruner_runs",
    "nima_lucid_moments",
    "profiles",
    "tool_call_memories",
    "dream_vectors",
    "somni_consolidation_runs",
    "dream_memories",
    "entities",
    "edges",
    "entity_versions",
    "memory_entities",
    "knowledge_relations",
    "memory_kernels",
    "memory_affective_tags",
    "entity_affective_profiles",
    "response_patterns",
    "admission_keys",
)


def _open_with_ext(path: Path):
    c = sqlean.connect(str(path))
    if _HAS_VEC:
        c.enable_load_extension(True)
        sqlite_vec.load(c)
        c.enable_load_extension(False)
    return c


def _column_names(conn, table):
    try:
        cur = conn.execute(f"PRAGMA table_info({table})")
        return [row[1] for row in cur.fetchall()]
    except Exception:
        return None


def _copy_table(src, dst, table):
    src_cols = _column_names(src, table)
    dst_cols = _column_names(dst, table)
    if not src_cols or not dst_cols:
        return 0, 0
    common = [c for c in src_cols if c in dst_cols]
    if not common:
        return 0, 0

    col_list = ", ".join(common)
    placeholders = ", ".join("?" * len(common))
    insert_sql = (
        f"INSERT OR IGNORE INTO {table}({col_list}) VALUES ({placeholders})"
    )
    select_sql = f"SELECT {col_list} FROM {table}"

    inserted = 0
    skipped = 0
    try:
        cur = src.execute(select_sql)
    except Exception as exc:
        print(f"  {table}: select failed: {exc}", flush=True)
        return 0, 0

    while True:
        try:
            row = cur.fetchone()
        except Exception:
            skipped += 1
            continue
        if row is None:
            break
        try:
            dst.execute(insert_sql, row)
            inserted += 1
        except Exception:
            skipped += 1
    dst.commit()
    return inserted, skipped


def main() -> int:
    backup = Path.home() / ".nima/backups/nima.db.backup.20260414-185553"
    dest = Path.home() / ".nima/memory/nima.db.repaired"

    if not backup.exists():
        print(f"ERROR: backup not found at {backup}", file=sys.stderr)
        return 1

    if dest.exists():
        dest.unlink()
    for ext in ("-wal", "-shm"):
        p = Path(str(dest) + ext)
        if p.exists():
            p.unlink()

    print("step 1: build fresh dest via get_unified_conn", flush=True)
    t0 = time.perf_counter()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from nima_core.storage import unified_db  # noqa: E402
    unified_db.reset_schema_init_cache()
    _dst_init = unified_db.get_unified_conn(dest)
    _dst_init.close()
    print(
        f"  {(time.perf_counter() - t0):.1f}s -> {dest.stat().st_size} bytes",
        flush=True,
    )

    print("step 2: open backup + dest", flush=True)
    src = _open_with_ext(backup)
    dst = _open_with_ext(dest)
    dst.execute("PRAGMA foreign_keys = OFF")

    print("step 3: row-copy every known table", flush=True)
    total_in = 0
    total_skip = 0
    for table in TABLES_TO_COPY:
        t0 = time.perf_counter()
        ins, skip = _copy_table(src, dst, table)
        total_in += ins
        total_skip += skip
        print(
            f"  {table:28s}  in={ins:6d}  skip={skip:4d}  "
            f"{(time.perf_counter() - t0):.1f}s",
            flush=True,
        )

    print("step 4: rebuild memories_vec from memory_nodes.embedding", flush=True)
    try:
        dst.execute("DROP TABLE IF EXISTS memories_vec")
    except Exception as exc:
        print(f"  drop memories_vec failed: {exc}", flush=True)
    try:
        dst.execute(
            "CREATE VIRTUAL TABLE memories_vec USING vec0("
            "memory_id INTEGER PRIMARY KEY, embedding float[768])"
        )
    except Exception as exc:
        print(f"  create vec0 failed: {exc}", flush=True)

    t0 = time.perf_counter()
    vec_in = 0
    vec_skip = 0
    for row in dst.execute(
        "SELECT id, embedding FROM memory_nodes WHERE embedding IS NOT NULL"
    ).fetchall():
        mid, blob = row
        if not blob or len(blob) // 4 != 768:
            vec_skip += 1
            continue
        try:
            dst.execute(
                "INSERT INTO memories_vec(memory_id, embedding) VALUES (?, ?)",
                (int(mid), blob),
            )
            vec_in += 1
        except Exception:
            vec_skip += 1
    dst.commit()
    print(
        f"  memories_vec  in={vec_in}  skip={vec_skip}  "
        f"{(time.perf_counter() - t0):.1f}s",
        flush=True,
    )

    print("step 5: rebuild memory_fts", flush=True)
    try:
        t0 = time.perf_counter()
        dst.execute("INSERT INTO memory_fts(memory_fts) VALUES('rebuild')")
        dst.commit()
        print(f"  fts5 rebuild {(time.perf_counter() - t0):.1f}s", flush=True)
    except Exception as exc:
        print(f"  fts5 rebuild failed: {exc}", flush=True)

    print("step 6: final quick_check", flush=True)
    try:
        rows = dst.execute("PRAGMA quick_check").fetchall()
        first = rows[0][0] if rows else "empty"
        print(f"  {first} ({len(rows)} rows)", flush=True)
        if rows and first != "ok":
            for r in rows[:5]:
                print(f"    {r[0]}", flush=True)
    except Exception as exc:
        print(f"  raised: {exc}", flush=True)

    for t in (
        "memory_nodes",
        "memory_fts",
        "memory_edges",
        "hebbian_edges",
        "memories_vec",
    ):
        try:
            n = dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            print(f"  {t}: {n}", flush=True)
        except Exception as exc:
            print(f"  {t}: ERR {exc}", flush=True)

    src.close()
    dst.close()
    size = dest.stat().st_size
    print(
        f"\nOK: sidecar at {dest} ({size} bytes, {size / 1e6:.1f} MB) "
        f"total_in={total_in} total_skip={total_skip}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
