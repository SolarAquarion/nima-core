#!/usr/bin/env python3
"""
Affective Core Backfill Migration Script
=========================================

Processes existing memories and adds affective tags based on text content.
This is a one-time migration to populate the affective tables for memories
created before the Next-Gen Affective Core was deployed.

Usage:
    # Dry run (preview what would be done)
    python scripts/migrate_affective_backfill.py --dry-run

    # Live run (actually update the database)
    python scripts/migrate_affective_backfill.py --live

    # Process only specific date range
    python scripts/migrate_affective_backfill.py --live --since 2024-01-01 --until 2024-12-31

    # Process in batches with progress
    python scripts/migrate_affective_backfill.py --live --batch-size 100

Author: NIMA Core Team
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Add parent to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from nima_core.cognition.emotion_detection import detect_affect_from_text
from nima_core.storage.unified_db import (
    get_unified_conn,
    store_memory_affective_tag,
    _db_path,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("affective_backfill")


def _affects_to_vector(affects: Dict[str, float]) -> List[float]:
    """Convert affect dict to 7D vector."""
    affects_order = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
    return [float(affects.get(affect, 0.0)) for affect in affects_order]


def _determine_valence(affects: Dict[str, float]) -> str:
    """Determine valence from affect vector."""
    positive = (
        affects.get("PLAY", 0) + affects.get("CARE", 0) + affects.get("SEEKING", 0)
    )
    negative = affects.get("RAGE", 0) + affects.get("FEAR", 0) + affects.get("PANIC", 0)

    if positive > negative * 1.5:
        return "positive"
    elif negative > positive * 1.5:
        return "negative"
    return "neutral"


def get_untagged_memories(
    conn: Any,
    since: Optional[str] = None,
    until: Optional[str] = None,
    limit: Optional[int] = None,
) -> List[Tuple[int, str, str]]:
    """Get memories that don't have affective tags yet.

    Returns:
        List of (memory_id, text, layer) tuples
    """
    query = """
        SELECT mn.id, mn.text, mn.layer
        FROM memory_nodes mn
        LEFT JOIN memory_affective_tags mat ON mn.id = mat.memory_id
        WHERE mat.memory_id IS NULL
        AND mn.text IS NOT NULL
        AND mn.text != ''
    """
    params = []

    if since:
        since_ts = int(datetime.fromisoformat(since).timestamp() * 1000)
        query += f" AND mn.timestamp >= ?"
        params.append(since_ts)

    if until:
        until_ts = int(datetime.fromisoformat(until).timestamp() * 1000)
        query += f" AND mn.timestamp <= ?"
        params.append(until_ts)

    query += " ORDER BY mn.timestamp DESC"

    if limit:
        query += f" LIMIT ?"
        params.append(limit)

    rows = conn.execute(query, params).fetchall()
    return [(r[0], r[1], r[2]) for r in rows]


def process_memory(
    conn: Any,
    memory_id: int,
    text: str,
    layer: str,
    dry_run: bool = True,
) -> Dict[str, Any]:
    """Process a single memory and add affective tag.

    Args:
        conn: Database connection
        memory_id: Memory ID
        text: Memory text content
        layer: Memory layer (input/output/semantic/etc)
        dry_run: If True, don't actually write to DB

    Returns:
        Dict with processing results
    """
    try:
        # Detect affect from text
        affects = detect_affect_from_text(text)
        affect_vector = _affects_to_vector(affects)
        valence = _determine_valence(affects)

        # Store tag (unless dry run)
        if not dry_run:
            store_memory_affective_tag(conn, memory_id, affect_vector, valence)

        # Determine dominant affect
        affects_order = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
        dominant_idx = affect_vector.index(max(affect_vector))
        dominant_affect = affects_order[dominant_idx]
        intensity = affect_vector[dominant_idx]

        return {
            "memory_id": memory_id,
            "success": True,
            "dominant_affect": dominant_affect,
            "intensity": round(intensity, 3),
            "valence": valence,
            "vector": [round(x, 3) for x in affect_vector],
            "text_preview": text[:50] + "..." if len(text) > 50 else text,
        }

    except Exception as exc:
        return {
            "memory_id": memory_id,
            "success": False,
            "error": str(exc),
            "text_preview": text[:50] + "..." if len(text) > 50 else text,
        }


def run_backfill(
    dry_run: bool = True,
    since: Optional[str] = None,
    until: Optional[str] = None,
    batch_size: int = 1000,
    verbose: bool = False,
) -> Dict[str, Any]:
    """Run the backfill migration.

    Args:
        dry_run: Preview changes without writing
        since: Only process memories since this date (ISO format)
        until: Only process memories until this date (ISO format)
        batch_size: Process in batches of this size
        verbose: Print detailed progress

    Returns:
        Statistics dict
    """
    logger.info("=" * 60)
    logger.info("Affective Core Backfill Migration")
    logger.info("=" * 60)
    logger.info(f"Mode: {'DRY RUN' if dry_run else 'LIVE'}")
    logger.info(f"Database: {_db_path()}")
    if since:
        logger.info(f"Since: {since}")
    if until:
        logger.info(f"Until: {until}")
    logger.info(f"Batch size: {batch_size}")
    logger.info("=" * 60)

    conn = get_unified_conn()
    stats = {
        "total_processed": 0,
        "successful": 0,
        "failed": 0,
        "affect_distribution": {},
        "valence_distribution": {"positive": 0, "negative": 0, "neutral": 0},
    }

    try:
        # Get untagged memories
        logger.info("Fetching untagged memories...")
        memories = get_untagged_memories(conn, since, until)
        total = len(memories)
        logger.info(f"Found {total} memories to process")

        if total == 0:
            logger.info("No memories to process. Exiting.")
            return stats

        # Process in batches
        for i in range(0, total, batch_size):
            batch = memories[i : i + batch_size]
            batch_num = i // batch_size + 1
            total_batches = (total + batch_size - 1) // batch_size

            logger.info(
                f"Processing batch {batch_num}/{total_batches} "
                f"({len(batch)} memories)..."
            )

            for memory_id, text, layer in batch:
                result = process_memory(conn, memory_id, text, layer, dry_run)
                stats["total_processed"] += 1

                if result["success"]:
                    stats["successful"] += 1
                    dominant = result["dominant_affect"]
                    stats["affect_distribution"][dominant] = (
                        stats["affect_distribution"].get(dominant, 0) + 1
                    )
                    stats["valence_distribution"][result["valence"]] += 1

                    if verbose:
                        logger.info(
                            f"  ✓ Memory {result['memory_id']}: "
                            f"{result['dominant_affect']} "
                            f"({result['valence']}, {result['intensity']:.2f})"
                        )
                else:
                    stats["failed"] += 1
                    logger.warning(
                        f"  ✗ Memory {result['memory_id']}: "
                        f"{result.get('error', 'Unknown error')}"
                    )

            # Commit batch if live
            if not dry_run:
                conn.commit()
                logger.info(f"  Committed batch {batch_num}")

        # Final commit
        if not dry_run:
            conn.commit()
            logger.info("Final commit complete")

    except KeyboardInterrupt:
        logger.info("\nInterrupted by user. Partial results committed.")
        if not dry_run:
            conn.commit()
    except Exception as exc:
        logger.error(f"Error during backfill: {exc}", exc_info=True)
        raise
    finally:
        conn.close()

    # Print summary
    logger.info("=" * 60)
    logger.info("BACKFILL SUMMARY")
    logger.info("=" * 60)
    logger.info(f"Total processed: {stats['total_processed']}")
    logger.info(f"Successful: {stats['successful']}")
    logger.info(f"Failed: {stats['failed']}")
    logger.info("")
    logger.info("Affect distribution:")
    for affect, count in sorted(
        stats["affect_distribution"].items(), key=lambda x: x[1], reverse=True
    ):
        pct = count / max(1, stats["successful"]) * 100
        logger.info(f"  {affect}: {count} ({pct:.1f}%)")
    logger.info("")
    logger.info("Valence distribution:")
    for valence, count in stats["valence_distribution"].items():
        pct = count / max(1, stats["successful"]) * 100
        logger.info(f"  {valence}: {count} ({pct:.1f}%)")

    return stats


def main():
    parser = argparse.ArgumentParser(
        description="Backfill affective tags for existing memories"
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Actually write changes to database (default is dry-run)",
    )
    parser.add_argument(
        "--since",
        type=str,
        help="Only process memories since this date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--until",
        type=str,
        help="Only process memories until this date (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1000,
        help="Process in batches of this size (default: 1000)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print detailed progress for each memory",
    )

    args = parser.parse_args()

    dry_run = not args.live

    try:
        stats = run_backfill(
            dry_run=dry_run,
            since=args.since,
            until=args.until,
            batch_size=args.batch_size,
            verbose=args.verbose,
        )

        if dry_run:
            logger.info("")
            logger.info("This was a DRY RUN. No changes were made.")
            logger.info("Run with --live to apply changes.")

        sys.exit(0 if stats["failed"] == 0 else 1)

    except Exception as exc:
        logger.error(f"Migration failed: {exc}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
