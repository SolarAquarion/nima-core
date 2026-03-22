#!/usr/bin/env python3
"""
nima_core.delta_scorer
======================
Nightly memory health scoring pass.

Responsibilities:
  1. Decay strength on all non-ghost memories (exponential decay per day)
  2. Bayesian fe_score update based on recall_count / recall_successes
  3. Ghost memories whose strength drops below GHOST_THRESHOLD
  4. Report scored / decayed / ghosted counts — or emit "no_signal" if nothing changed

Designed to run as a daily cron job:
    python3 -m nima_core.delta_scorer score

Env vars (all optional, sensible defaults):
  NIMA_HOME           — base NIMA directory (default: ~/.nima)
  NIMA_DB_BACKEND     — "ladybug" or "sqlite" (default: sqlite)
  DELTA_DECAY_RATE    — per-day exponential decay factor (default: 0.01)
  DELTA_GHOST_THRESH  — strength below which a node is ghosted (default: 0.05)
  DELTA_BATCH_SIZE    — nodes processed per batch (default: 500)
  DELTA_DRY_RUN       — "1" to report changes without writing (default: 0)
"""

import os
import sys
import time
import logging
import argparse
import sqlite3
from pathlib import Path
from typing import Tuple

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
from nima_core.config import (
    NIMA_HOME,
    NIMA_DB_PATH,
    NIMA_DB_BACKEND,
    NIMA_USE_LADYBUG,
    NIMA_LADYBUG_DB,
)
from nima_core.logging_config import get_logger

logger = get_logger("nima.delta_scorer")

DECAY_RATE     = float(os.environ.get("DELTA_DECAY_RATE",    "0.01"))
GHOST_THRESH   = float(os.environ.get("DELTA_GHOST_THRESH",  "0.05"))
BATCH_SIZE     = int(os.environ.get("DELTA_BATCH_SIZE",      "500"))
DRY_RUN        = os.environ.get("DELTA_DRY_RUN", "0").strip() == "1"

NOW_TS         = int(time.time() * 1000)   # milliseconds
ONE_DAY_MS     = 86_400_000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _days_since(last_accessed_ms: int) -> float:
    """Return fractional days since last_accessed_ms (0.0 if future)."""
    delta = NOW_TS - (last_accessed_ms or 0)
    return max(0.0, delta / ONE_DAY_MS)


def _decayed_strength(current: float, days: float) -> float:
    """Exponential decay: strength * exp(-decay_rate * days)."""
    import math
    return max(0.0, current * math.exp(-DECAY_RATE * days))


def _bayesian_fe(recall_total: int, recall_successes: int) -> float:
    """
    Bayesian estimate of free-energy score.
    Prior: Beta(1, 1) — uniform; posterior: Beta(1 + s, 1 + f)
    fe_score = mean of posterior = (1 + successes) / (2 + total)
    Range: [0, 1].  Higher = better recall performance.
    """
    s = max(0, recall_successes or 0)
    n = max(0, recall_total or 0)
    return (1.0 + s) / (2.0 + n)


# ---------------------------------------------------------------------------
# SQLite backend
# ---------------------------------------------------------------------------

def _score_sqlite(db_path: Path) -> Tuple[int, int, int]:
    """Run delta scoring on SQLite. Returns (scored, decayed, ghosted)."""
    if not db_path.exists():
        logger.warning("SQLite DB not found: %s", db_path)
        print("no_signal")
        sys.exit(0)

    scored = decayed = ghosted = 0
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        
        # Check which columns exist (handle schema drift)
        cursor = conn.execute("PRAGMA table_info(memory_nodes)")
        existing_cols = {row[1] for row in cursor.fetchall()}
        has_recall_cols = 'recall_total' in existing_cols and 'recall_successes' in existing_cols
        
        # Build query based on available columns
        if has_recall_cols:
            query = "SELECT id, strength, decay_rate, last_accessed, recall_total, recall_successes FROM memory_nodes WHERE is_ghost = 0"
        else:
            query = "SELECT id, strength, decay_rate, last_accessed FROM memory_nodes WHERE is_ghost = 0"
            logger.warning("recall_total/recall_successes columns missing — using defaults")
        
        cur = conn.execute(query)
        rows = cur.fetchall()
        if not rows:
            print("no_signal")
            sys.exit(0)

        updates = []
        ghost_ids = []

        for row in rows:
            nid = row[0]
            strength = row[1] or 1.0
            decay_r = row[2] or DECAY_RATE
            last_acc = row[3] or NOW_TS
            
            # Use recall columns if available, otherwise default to 0
            if has_recall_cols:
                recall_total = row[4] or 0
                recall_successes = row[5] or 0
            else:
                recall_total = 0
                recall_successes = 0
                
            days = _days_since(last_acc)
            new_str = _decayed_strength(strength, days) if days > 0 else strength
            new_fe = _bayesian_fe(recall_total, recall_successes)

            if new_str < GHOST_THRESH:
                ghost_ids.append(nid)
                ghosted += 1
            else:
                if abs(new_str - strength) > 0.0001 or True:  # always update fe_score
                    updates.append((new_str, new_fe, NOW_TS, nid))
                    if abs(new_str - strength) > 0.0001:
                        decayed += 1
                scored += 1

        if not DRY_RUN:
            if updates:
                conn.executemany(
                    "UPDATE memory_nodes SET strength=?, fe_score=?, last_accessed=? WHERE id=?",
                    updates
                )
            if ghost_ids:
                conn.executemany(
                    "UPDATE memory_nodes SET is_ghost=1, strength=0.0 WHERE id=?",
                    [(gid,) for gid in ghost_ids]
                )
            conn.commit()
    finally:
        conn.close()

    return scored, decayed, ghosted


# ---------------------------------------------------------------------------
# LadybugDB backend
# ---------------------------------------------------------------------------

def _score_ladybug(db_path: Path) -> Tuple[int, int, int]:
    """Run delta scoring on LadybugDB. Returns (scored, decayed, ghosted)."""
    try:
        import real_ladybug as lb
    except ImportError:
        logger.error("real_ladybug not installed — cannot score LadybugDB")
        sys.exit(1)

    if not db_path.exists():
        logger.warning("LadybugDB not found: %s", db_path)
        print("no_signal")
        sys.exit(0)

    db   = lb.Database(str(db_path))
    conn = lb.Connection(db)
    try:
        conn.execute("INSTALL vector")
    except Exception:
        pass
    try:
        conn.execute("LOAD VECTOR")
    except Exception as e:
        logger.warning("LOAD VECTOR failed: %s — embeddings unavailable", e)

    scored = decayed = ghosted = 0
    offset = 0

    while True:
        rows = conn.execute(
            f"MATCH (n:MemoryNode) WHERE n.is_ghost = false "
            f"RETURN n.id, n.strength, n.decay_rate, n.last_accessed, n.recall_count, n.fe_score "
            f"SKIP {offset} LIMIT {BATCH_SIZE}"
        )
        batch = []
        while rows.has_next():
            row = rows.get_next()
            if row is None:
                break
            batch.append(row)

        if not batch:
            break
        offset += len(batch)

        for (nid, strength, decay_rate, last_acc, recall_count, fe_score) in batch:
            strength   = strength   or 1.0
            decay_r    = decay_rate or DECAY_RATE
            last_acc   = last_acc   or NOW_TS
            recall_n   = recall_count or 0
            # We don't have recall_successes in LadybugDB schema — estimate from count
            # Assumption: 40% base success rate, scaled by how often memory is recalled
            recall_s   = int(recall_n * 0.4)
            days       = _days_since(last_acc)
            new_str    = _decayed_strength(strength, days) if days > 0 else strength
            new_fe     = _bayesian_fe(recall_n, recall_s)

            if new_str < GHOST_THRESH:
                if not DRY_RUN:
                    try:
                        conn.execute(
                            f"MATCH (n:MemoryNode) WHERE n.id = {nid} "
                            f"SET n.is_ghost = true, n.strength = 0.0"
                        )
                    except Exception as e:
                        logger.warning("Ghost update failed for id=%s: %s", nid, e)
                ghosted += 1
            else:
                if not DRY_RUN and (abs(new_str - strength) > 0.0001 or True):
                    try:
                        conn.execute(
                            f"MATCH (n:MemoryNode) WHERE n.id = {nid} "
                            f"SET n.strength = {new_str:.6f}, "
                            f"n.fe_score = {new_fe:.6f}, "
                            f"n.last_accessed = {NOW_TS}"
                        )
                    except Exception as e:
                        logger.warning("Score update failed for id=%s: %s", nid, e)
                if abs(new_str - strength) > 0.0001:
                    decayed += 1
                scored += 1

    return scored, decayed, ghosted


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def run_score() -> None:
    """Run the delta scoring pass and print a summary."""
    backend = NIMA_DB_BACKEND
    logger.info("Delta scorer starting — backend=%s, dry_run=%s", backend, DRY_RUN)

    if DRY_RUN:
        logger.info("[DRY RUN] No writes will be performed")

    if backend == "ladybug":
        db_path = NIMA_LADYBUG_DB
        scored, decayed, ghosted = _score_ladybug(db_path)
    else:
        db_path = NIMA_DB_PATH
        scored, decayed, ghosted = _score_sqlite(db_path)

    if scored == 0 and decayed == 0 and ghosted == 0:
        print("no_signal")
        sys.exit(0)

    # Output structured summary
    verb = "[DRY RUN] " if DRY_RUN else ""
    print(f"{verb}NIMA Delta Scorer — {backend.upper()} complete")
    print(f"  Nodes scored:  {scored}")
    print(f"  Strength decayed: {decayed}")
    print(f"  Ghosted (below threshold {GHOST_THRESH}): {ghosted}")
    print(f"  Decay rate: {DECAY_RATE}/day")
    logger.info("Delta scoring complete — scored=%d decayed=%d ghosted=%d", scored, decayed, ghosted)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="NIMA Delta Scorer — nightly memory strength decay + fe_score update"
    )
    subparsers = parser.add_subparsers(dest="command")

    score_p = subparsers.add_parser("score", help="Run the delta scoring pass")
    score_p.add_argument("--dry-run", action="store_true", help="Report without writing")
    score_p.add_argument(
        "--db", default=None,
        help="Path to SQLite DB (overrides NIMA_DB_PATH)"
    )
    score_p.add_argument(
        "--ladybug", default=None,
        help="Path to LadybugDB (overrides NIMA_LADYBUG_DB)"
    )

    args = parser.parse_args()

    if args.command == "score":
        global DRY_RUN, NIMA_DB_PATH, NIMA_LADYBUG_DB  # noqa: PLW0603
        if args.dry_run:
            DRY_RUN = True
        if args.db:
            NIMA_DB_PATH = Path(args.db)
        if args.ladybug:
            NIMA_LADYBUG_DB = Path(args.ladybug)
        run_score()
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
