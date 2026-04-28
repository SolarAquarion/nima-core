#!/usr/bin/env python3
"""
NIMA Brain-Spatial Backfill Script
====================================
Backfills lobe, region, and cortex columns on existing memory_nodes.

Phase A (deterministic, no LLM):
  - lobe   from workspace_path
  - cortex from memory_type

Phase B (optional, LLM-based):
  - region from text via LLM (uses unified NIMA_LLM_* config)

Usage:
    python3 scripts/backfill_spatial.py [--db PATH] [--dry-run] [--phase-b] [--batch-size N]

Options:
    --db PATH         Path to SQLite DB (default: $NIMA_DB_PATH or ~/.nima/memory/nima.db)
    --dry-run         Show counts without modifying the DB
    --phase-b         Also run LLM-based region extraction (slower, costs tokens)
    --batch-size N    Commit every N nodes in phase B (default: 20)
    --verbose         Print details per row
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time

# ── Resolve nima_core on path ─────────────────────────────────────────────────
_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPTS_DIR, ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nima_core.cognition.memory_kernel_extractor import classify_lobe, classify_cortex  # noqa: E402
from nima_core.storage import open_nima_db  # noqa: E402

DEFAULT_DB = os.path.expanduser(
    os.environ.get("NIMA_DB_PATH", "~/.nima/memory/nima.db")
)


def phase_a(conn: sqlite3.Connection, dry_run: bool, verbose: bool) -> dict:
    """Deterministic backfill: lobe from workspace_path, cortex from memory_type."""
    stats = {"lobe_updated": 0, "cortex_updated": 0, "skipped": 0}

    rows = conn.execute(
        "SELECT id, workspace_path, who, memory_type, lobe, cortex FROM memory_nodes WHERE lobe IS NULL OR cortex IS NULL"
    ).fetchall()

    for row_id, workspace_path, who, memory_type, existing_lobe, existing_cortex in rows:
        updates = {}

        if not workspace_path:
            workspace_path = None
        if not who:
            who = None

        # Derive lobe only if NULL
        if existing_lobe is None:
            lobe = classify_lobe(workspace_path, who)
            if lobe != "general" or not workspace_path:
                updates["lobe"] = lobe

        # Derive cortex only if NULL
        if existing_cortex is None and memory_type:
            cortex = classify_cortex(memory_type)
            if cortex != "events" or memory_type != "episodic":
                updates["cortex"] = cortex

        if not updates:
            stats["skipped"] += 1
            continue

        if dry_run:
            if verbose:
                print(f"  [dry-run] id={row_id}: would set {updates}")
            for k in updates:
                stats[f"{k}_updated"] += 1
            continue

        set_clause = ", ".join(f"{k} = ?" for k in updates)  # sourcery skip: avoid-sql-string-concat
        sql = "UPDATE memory_nodes SET " + set_clause + " WHERE id = ?"  # sourcery skip: avoid-sql-string-concat
        conn.execute(sql, (*updates.values(), row_id))
        for k in updates:
            stats[f"{k}_updated"] += 1

    if not dry_run:
        conn.commit()

    return stats


def _extract_region(text: str) -> str:
    """Extract semantic region from text using configured LLM."""
    from nima_core.llm_client import llm_complete
    
    text_preview = text[:500].replace('"', "'") if text else ""
    prompt = f"""Given this memory text, classify it into ONE of these regions:
- coding (software development, programming, scripts, debugging)
- family (personal relationships, home, children, wife Melissa, conversations)
- health (medical, fitness, wellness, sleep, anxiety)
- finance (money, trading, investments, budget, crypto)
- work (business, projects, professional tasks)
- learning (research, studying, new skills, reading)
- admin (system maintenance, configuration, setup)
- general (if none of the above fit)

Text: {text_preview}

Region (single word from the list above):"""

    result = llm_complete(prompt, max_tokens=20, timeout=120)
    if result:
        # Strip markdown and clean
        clean = result.strip().lower().replace('*', '').replace('_', '')
        region = clean.split()[0] if clean else "general"
        # Normalize
        valid_regions = {"coding", "family", "health", "finance", "work", "learning", "admin", "general"}
        if region in valid_regions:
            return region
    return "general"


def phase_b(conn: sqlite3.Connection, dry_run: bool, batch_size: int, verbose: bool) -> dict:
    """LLM-based region extraction for memories with no region set."""
    stats = {"region_updated": 0, "region_failed": 0}

    rows = conn.execute(
        "SELECT id, text FROM memory_nodes WHERE region IS NULL AND text IS NOT NULL AND text != '' "
        "ORDER BY timestamp DESC"
    ).fetchall()

    if not rows:
        print("  Phase B: no memories need region extraction.")
        return stats

    print(f"  Phase B: {len(rows)} memories need region extraction")
    print(f"  Using LLM: {os.environ.get('NIMA_LLM_MODEL', 'default')} at {os.environ.get('NIMA_LLM_BASE_URL', 'default')}")

    for i, (row_id, text) in enumerate(rows):
        if dry_run:
            print(f"  [dry-run] Would extract region for memory {row_id}")
            stats["region_updated"] += 1
            continue

        try:
            region = _extract_region(text)
            conn.execute(
                "UPDATE memory_nodes SET region = ? WHERE id = ?",
                (region, row_id),
            )
            stats["region_updated"] += 1
            if verbose:
                preview = text[:50].replace('\n', ' ') if text else ''
                print(f"    id={row_id}: region={region} | {preview}...")
        except Exception as exc:
            if verbose:
                print(f"    id={row_id}: failed ({exc})")
            stats["region_failed"] += 1
        
        # Commit every batch_size
        if (i + 1) % batch_size == 0:
            conn.commit()
            print(f"  ... processed {i + 1}/{len(rows)}")
    
    conn.commit()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill brain-spatial columns on memory_nodes")
    parser.add_argument("--db", default=DEFAULT_DB, help="Path to NIMA SQLite DB")
    parser.add_argument("--dry-run", action="store_true", help="Preview without modifying")
    parser.add_argument("--phase-b", action="store_true", help="Also run LLM-based region extraction")
    parser.add_argument("--batch-size", type=int, default=20, help="Batch size for phase B")
    parser.add_argument("--verbose", action="store_true", help="Print details per row")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"Error: DB not found at {args.db}")
        sys.exit(1)

    conn = open_nima_db(args.db, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")

    # Ensure columns exist
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(memory_nodes)")}
    for col, col_type in [("lobe", "TEXT"), ("region", "TEXT"), ("cortex", "TEXT")]:
        if col not in existing_cols:
            sql = "ALTER TABLE memory_nodes ADD COLUMN " + col + " " + col_type  # sourcery skip: avoid-sql-string-concat
            conn.execute(sql)  # sourcery skip: avoid-sql-string-concat
            print(f"  Added column: {col}")

    total = conn.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
    need_lobe = conn.execute("SELECT COUNT(*) FROM memory_nodes WHERE lobe IS NULL").fetchone()[0]
    need_cortex = conn.execute("SELECT COUNT(*) FROM memory_nodes WHERE cortex IS NULL AND memory_type IS NOT NULL").fetchone()[0]
    need_region = conn.execute("SELECT COUNT(*) FROM memory_nodes WHERE region IS NULL").fetchone()[0]

    print("NIMA Brain-Spatial Backfill")
    print(f"  DB: {args.db}")
    print(f"  Total memories: {total}")
    print(f"  Need lobe:   {need_lobe}")
    print(f"  Need cortex: {need_cortex}")
    print(f"  Need region: {need_region}")
    print()

    # Phase A: deterministic
    print("Phase A: Deterministic backfill (lobe + cortex)...")
    start = time.time()
    stats_a = phase_a(conn, args.dry_run, args.verbose)
    elapsed = time.time() - start
    print(f"  Done in {elapsed:.1f}s: lobe={stats_a['lobe_updated']}, cortex={stats_a['cortex_updated']}, skipped={stats_a['skipped']}")
    print()

    # Phase B: LLM-based (optional)
    if args.phase_b:
        print("Phase B: LLM-based region extraction...")
        start = time.time()
        stats_b = phase_b(conn, args.dry_run, args.batch_size, args.verbose)
        elapsed = time.time() - start
        print(f"  Done in {elapsed:.1f}s: updated={stats_b['region_updated']}, failed={stats_b['region_failed']}")
    else:
        print("Phase B: Skipped (use --phase-b to enable LLM region extraction)")

    print()
    print("Done.")


if __name__ == "__main__":
    main()
