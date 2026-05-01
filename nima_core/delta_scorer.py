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
  DELTA_DECAY_RATE    — per-day exponential decay factor (default: 0.01)
  DELTA_GHOST_THRESH  — strength below which a node is ghosted (default: 0.05)
  DELTA_BATCH_SIZE    — nodes processed per batch (default: 500)
  DELTA_DRY_RUN       — "1" to report changes without writing (default: 0)
"""

import sys
import time
import argparse
from pathlib import Path
from typing import Optional, Tuple
from nima_core.storage import open_nima_db

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
from nima_core.config import (
    NIMA_DB_PATH,
    DELTA_DECAY_RATE,
    DELTA_GHOST_THRESH,
    DELTA_BATCH_SIZE,
    DELTA_DRY_RUN,
)
from nima_core.logging_config import get_logger

logger = get_logger("nima.delta_scorer")

DECAY_RATE     = DELTA_DECAY_RATE
GHOST_THRESH   = DELTA_GHOST_THRESH
BATCH_SIZE     = DELTA_BATCH_SIZE
DRY_RUN        = DELTA_DRY_RUN

NOW_TS         = int(time.time() * 1000)   # milliseconds
ONE_DAY_MS     = 86_400_000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _days_since(last_accessed_ms: int) -> float:
    """Return fractional days since last_accessed_ms (0.0 if future)."""
    delta = NOW_TS - (last_accessed_ms or 0)
    return max(0.0, delta / ONE_DAY_MS)


def _decayed_strength(current: float, days: float, uncertainty: float = 0.5) -> float:
    """Exponential decay modulated by uncertainty.

    Certain memories (low uncertainty) decay up to 50% slower.
    certainty_factor ranges from 0.5 (fully certain) to 1.0 (fully uncertain).
    """
    import math
    certainty_factor = 1.0 - (0.5 * (1.0 - uncertainty))  # range: 0.5 to 1.0
    effective_decay = DECAY_RATE * certainty_factor
    return max(0.0, current * math.exp(-effective_decay * days))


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
    conn = open_nima_db(db_path, timeout=10.0, readonly=bool(DRY_RUN))
    try:
        # Check which columns exist (handle schema drift)
        cursor = conn.execute("PRAGMA table_info(memory_nodes)")
        existing_cols = {row[1] for row in cursor.fetchall()}
        has_recall_cols = 'recall_total' in existing_cols and 'recall_successes' in existing_cols
        has_uncertainty = 'uncertainty' in existing_cols

        # Build query based on available columns
        base_cols = "id, strength, decay_rate, last_accessed"
        if has_recall_cols:
            base_cols += ", recall_total, recall_successes"
        else:
            logger.warning("recall_total/recall_successes columns missing — using defaults")
        if has_uncertainty:
            base_cols += ", uncertainty"
        query = f"SELECT {base_cols} FROM memory_nodes WHERE is_ghost = 0"
        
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
            last_acc = row[3] or NOW_TS

            # Use recall columns if available, otherwise default to 0
            col_idx = 4
            if has_recall_cols:
                recall_total = row[col_idx] or 0
                recall_successes = row[col_idx + 1] or 0
                col_idx += 2
            else:
                recall_total = 0
                recall_successes = 0

            # Use uncertainty if available, otherwise default to 0.5
            if has_uncertainty:
                unc = float(row[col_idx]) if row[col_idx] is not None else 0.5
            else:
                unc = 0.5

            days = _days_since(last_acc)
            new_str = _decayed_strength(strength, days, uncertainty=unc) if days > 0 else strength
            new_fe = _bayesian_fe(recall_total, recall_successes)

            if new_str < GHOST_THRESH:
                ghost_ids.append(nid)
                ghosted += 1
            else:
                if True:  # always update fe_score
                    updates.append((new_str, new_fe, nid))
                    if abs(new_str - strength) > 0.0001:
                        decayed += 1
                scored += 1

        if not DRY_RUN:
            # Stream the batch UPDATEs through ``batch_writer`` so the
            # writer mutex is released between chunks. A 35k-row UPDATE
            # held in a single transaction triggers the long-hold
            # warning at db_health.py:407 and starves concurrent
            # ``/memorize`` calls. Per-chunk hold time is bounded by
            # ``DEFAULT_BATCH_CHUNK_SIZE`` (~200ms), giving realtime
            # writers fairness windows.
            #
            # Trade-off — bounded double-decay on partial failure:
            # decay is path-dependent (``new = old * exp(-rate*days)``
            # reads the current ``strength`` column). If this run
            # crashes mid-batch, committed chunks have new strength;
            # next nightly run computes from those decayed values and
            # decays them again. Effect is bounded — a small fraction
            # of nodes get over-decayed by one extra cron interval's
            # worth, and the next normal run catches up to steady-
            # state. Acceptable for a nightly maintenance pass; not
            # acceptable for sites where partial failure would zero
            # out a signal (see uncertainty_scorer for that case).
            # Honor the DELTA_BATCH_SIZE config knob — it's been
            # advertised in this module's docstring since the original
            # delta_scorer landed (default 500) but never actually
            # plumbed through to anything until now.
            from nima_core.storage.db_health import batch_writer
            db_path_str = str(db_path)
            for chunk in batch_writer(
                conn, updates, db_path=db_path_str, chunk_size=BATCH_SIZE,
            ):
                conn.executemany(
                    "UPDATE memory_nodes SET strength=?, fe_score=? WHERE id=?",
                    chunk,
                )
            ghost_rows = [(gid,) for gid in ghost_ids]
            for chunk in batch_writer(
                conn, ghost_rows, db_path=db_path_str, chunk_size=BATCH_SIZE,
            ):
                conn.executemany(
                    "UPDATE memory_nodes SET is_ghost=1, strength=0.0 WHERE id=?",
                    chunk,
                )
    finally:
        conn.close()

    return scored, decayed, ghosted


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def run_score(db_path: Optional[Path] = None) -> None:
    """Run the delta scoring pass and print a summary."""
    logger.info("Delta scorer starting — dry_run=%s", DRY_RUN)

    if DRY_RUN:
        logger.info("[DRY RUN] No writes will be performed")

    if db_path is None:
        db_path = NIMA_DB_PATH
    scored, decayed, ghosted = _score_sqlite(db_path)

    if scored == 0 and decayed == 0 and ghosted == 0:
        print("no_signal")
        sys.exit(0)

    # Output structured summary
    verb = "[DRY RUN] " if DRY_RUN else ""
    print(f"{verb}NIMA Delta Scorer — SQLITE complete")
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

    args = parser.parse_args()

    if args.command == "score":
        global DRY_RUN  # noqa: PLW0603
        if args.dry_run:
            DRY_RUN = True
        db_path = Path(args.db) if args.db else None
        run_score(db_path=db_path)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
