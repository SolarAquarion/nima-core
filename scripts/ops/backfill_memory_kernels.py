#!/usr/bin/env python3
"""Backfill memory_kernels for existing memory_nodes that have extraction_status='pending'.

The MemCellExtractor only runs on newly ingested memories, leaving older rows
unprocessed. This script queries pending rows and runs extraction in batches.

Usage:
    python scripts/ops/backfill_memory_kernels.py
    python scripts/ops/backfill_memory_kernels.py --limit 500 --batch-size 20
    python scripts/ops/backfill_memory_kernels.py --dry-run
    python scripts/ops/backfill_memory_kernels.py --layers input,output --limit 50
    python scripts/ops/backfill_memory_kernels.py --db-path /custom/path/nima.db
"""
from __future__ import annotations

import argparse
import logging
import sys
from typing import List, Tuple

from nima_core.cognition.memory_kernel_extractor import MemCellExtractor
from nima_core.config import NIMA_DB_PATH
from nima_core.storage import open_nima_db

logger = logging.getLogger(__name__)

DEFAULT_LAYERS = "input,output,contemplation"
PROGRESS_INTERVAL = 10


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        metavar="N",
        help="Max number of memory_nodes to process per run (default: 100)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be processed without writing anything",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=10,
        metavar="N",
        help="Number of rows to process before each progress report (default: 10)",
    )
    parser.add_argument(
        "--layers",
        default=DEFAULT_LAYERS,
        help=f"Comma-separated list of layers to include (default: {DEFAULT_LAYERS!r})",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Override DB path (default: NIMA_DB_PATH from config)",
    )
    return parser.parse_args()


def fetch_pending_rows(
    db_path: str,
    layers: List[str],
    limit: int,
) -> List[Tuple[int, str]]:
    """Return (id, text) tuples for pending, non-ghost rows in the given layers."""
    placeholders = ",".join("?" * len(layers))
    query = (
        f"SELECT id, text FROM memory_nodes "
        f"WHERE extraction_status = 'pending' "
        f"  AND layer IN ({placeholders}) "
        f"  AND is_ghost = 0 "
        f"  AND text IS NOT NULL AND text != '' "
        f"ORDER BY timestamp DESC "
        f"LIMIT ?"
    )
    conn = open_nima_db(db_path, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        rows = conn.execute(query, (*layers, limit)).fetchall()
    finally:
        conn.close()
    return [(row[0], row[1]) for row in rows]


def run_backfill(args: argparse.Namespace) -> int:
    """Main backfill logic. Returns exit code (0=success, 1=partial/error)."""
    db_path = args.db_path or str(NIMA_DB_PATH)
    layers = [layer.strip() for layer in args.layers.split(",") if layer.strip()]

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    logger.info(
        "Backfill starting — db=%s  limit=%d  batch_size=%d  layers=%s  dry_run=%s",
        db_path,
        args.limit,
        args.batch_size,
        layers,
        args.dry_run,
    )

    # Fetch candidates
    try:
        rows = fetch_pending_rows(db_path, layers, args.limit)
    except Exception as exc:
        logger.error("Failed to query memory_nodes: %s", exc)
        return 1

    total = len(rows)
    if total == 0:
        print("No pending memory_nodes found — nothing to do.")
        return 0

    print(f"Found {total} pending memory_node(s) to process.")

    if args.dry_run:
        print("[DRY RUN] Would process:")
        for memory_id, text in rows:
            preview = text[:80].replace("\n", " ")
            print(f"  id={memory_id}  text={preview!r}")
        return 0

    # Initialise extractor once — resolves LLM config and db_path from config
    extractor = MemCellExtractor(db_path=db_path)

    success_count = 0
    fail_count = 0

    for idx, (memory_id, text) in enumerate(rows, start=1):
        try:
            cell = extractor.extract_sync(text)
            persisted = extractor.persist_to_db(memory_id, cell)
            if persisted:
                success_count += 1
                logger.debug(
                    "  [%d/%d] id=%d  method=%s  core_fact=%r",
                    idx,
                    total,
                    memory_id,
                    cell.extraction_method,
                    cell.core_fact[:60],
                )
            else:
                logger.warning("  [%d/%d] id=%d  persist_to_db returned False", idx, total, memory_id)
                fail_count += 1
        except Exception as exc:
            logger.warning("  [%d/%d] id=%d  SKIPPED — %s", idx, total, memory_id, exc)
            fail_count += 1

        # Progress report every batch_size rows
        if idx % args.batch_size == 0:
            print(
                f"  Progress: {idx}/{total} processed — "
                f"{success_count} ok, {fail_count} failed"
            )

    # Final summary
    print(
        f"\nBackfill complete: {total} candidates, "
        f"{success_count} enriched, {fail_count} failed."
    )

    return 0 if fail_count == 0 else 1


def main() -> int:
    args = parse_args()
    return run_backfill(args)


if __name__ == "__main__":
    sys.exit(main())
