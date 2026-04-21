#!/usr/bin/env python3
"""
Entity deduplication / merge pass for NIMA.

Clusters entities by canonical name (LOWER(TRIM(name))), elects one
winner per cluster using a type-priority + occurrence-count heuristic,
then migrates all foreign-key references to the winner and deletes the
losers.

Tables updated:
  memory_entities  — entity_id
  edges            — source_id, target_id
  entity_versions  — entity_id
  entity_affective_profiles — entity_id
  entities         — occurrence_count merged into winner, losers deleted

Idempotent: safe to re-run; clusters with only one member are skipped.

Usage:
    python scripts/merge_entities.py [--dry-run] [--verbose]
"""

import argparse
import logging
import sys
import time
from pathlib import Path

nima_core_path = Path(__file__).parent.parent
if nima_core_path.exists():
    sys.path.insert(0, str(nima_core_path))

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.open import open_nima_db
from nima_core.storage.open import writer_lock

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("nima.merge_entities")

# Type priority: higher = preferred canonical type when merging
_TYPE_PRIORITY = {
    # Well-typed, specific
    "Person": 100, "PERSON": 90,
    "Agent": 95, "AGENT": 85,
    "Project": 80, "PROJECT": 70,
    "Technology": 75, "TECHNOLOGY": 65,
    "Organization": 70, "ORG": 60,
    "Concept": 50, "CONCEPT": 40,
    "Event": 45,
    "Location": 40,
    # Generic fallbacks — lowest priority
    "Entity": 10,
}


def _type_priority(t: str) -> int:
    return _TYPE_PRIORITY.get(t, 20)


def _elect_winner(rows: list[tuple]) -> tuple:
    """Return the winning (id, name, type, occurrence_count) row.

    Election:
      1. Highest type priority
      2. Highest occurrence_count (tiebreaker)
      3. Lowest id (stable tiebreaker)
    """
    return max(
        rows,
        key=lambda r: (_type_priority(r[2]), r[3], -r[0]),
    )


def find_clusters(conn) -> list[list[tuple]]:
    """Return clusters of duplicate entity rows, each as a list of (id, name, type, occ)."""
    rows = conn.execute(
        "SELECT id, name, type, occurrence_count FROM entities ORDER BY LOWER(TRIM(name)), id"
    ).fetchall()

    clusters = []
    i = 0
    while i < len(rows):
        canonical = rows[i][1].strip().lower()
        j = i + 1
        while j < len(rows) and rows[j][1].strip().lower() == canonical:
            j += 1
        group = rows[i:j]
        if len(group) > 1:
            clusters.append(group)
        i = j

    return clusters


def merge_cluster(conn, cluster: list[tuple], dry_run: bool, verbose: bool) -> dict:
    """Merge all losers into the winner. Returns stats dict."""
    winner = _elect_winner(cluster)
    losers = [r for r in cluster if r[0] != winner[0]]
    loser_ids = [r[0] for r in losers]

    if verbose:
        logger.info(
            "  Merge %r: winner=%d(%s/%s) | losers=%s",
            winner[1], winner[0], winner[2], winner[3],
            [(r[0], r[2], r[3]) for r in losers],
        )

    if dry_run:
        return {"winner": winner[0], "merged": len(losers), "tables_updated": 0}

    total_occ = sum(r[3] for r in cluster)
    tables_updated = 0

    # Update winner's occurrence count
    conn.execute(
        "UPDATE entities SET occurrence_count = ? WHERE id = ?",
        (total_occ, winner[0]),
    )

    for lid in loser_ids:
        # memory_entities
        # The unique constraint is (memory_id, entity_id) — insert-or-ignore
        # new winner links, then delete old ones.
        conn.execute(
            """INSERT OR IGNORE INTO memory_entities (memory_id, entity_id, role)
               SELECT memory_id, ?, role FROM memory_entities WHERE entity_id = ?""",
            (winner[0], lid),
        )
        conn.execute("DELETE FROM memory_entities WHERE entity_id = ?", (lid,))
        tables_updated += 1

        # edges — source: drop any loser edge that would duplicate a winner edge
        conn.execute("""
            DELETE FROM edges WHERE source_id = ?
              AND (target_id, relationship) IN (
                  SELECT target_id, relationship FROM edges WHERE source_id = ?
              )
        """, (lid, winner[0]))
        conn.execute("UPDATE edges SET source_id = ? WHERE source_id = ?", (winner[0], lid))

        # edges — target: same treatment
        conn.execute("""
            DELETE FROM edges WHERE target_id = ?
              AND (source_id, relationship) IN (
                  SELECT source_id, relationship FROM edges WHERE target_id = ?
              )
        """, (lid, winner[0]))
        conn.execute("UPDATE edges SET target_id = ? WHERE target_id = ?", (winner[0], lid))
        tables_updated += 1

        # entity_versions
        try:
            conn.execute(
                "UPDATE entity_versions SET entity_id = ? WHERE entity_id = ?",
                (winner[0], lid),
            )
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e):
                raise

        # entity_affective_profiles
        try:
            conn.execute(
                """INSERT OR IGNORE INTO entity_affective_profiles (entity_id, valence, arousal, dominance, updated_at)
                   SELECT ?, valence, arousal, dominance, updated_at
                   FROM entity_affective_profiles WHERE entity_id = ?""",
                (winner[0], lid),
            )
            conn.execute(
                "DELETE FROM entity_affective_profiles WHERE entity_id = ?", (lid,)
            )
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e):
                raise

        # Delete the loser entity
        conn.execute("DELETE FROM entities WHERE id = ?", (lid,))

    # Deduplicate edges that now have the same (source_id, target_id, relationship)
    # Keep the one with the highest weight (and lowest id as tiebreaker).
    conn.execute("""
        DELETE FROM edges
        WHERE id NOT IN (
            SELECT id FROM (
                SELECT id, ROW_NUMBER() OVER (PARTITION BY source_id, target_id, relationship ORDER BY weight DESC, id ASC) AS rn
                FROM edges
            )
            WHERE rn = 1
        )
    """)

    return {"winner": winner[0], "merged": len(losers), "tables_updated": tables_updated}


def main():
    parser = argparse.ArgumentParser(description="NIMA entity deduplication / merge")
    parser.add_argument("--dry-run", action="store_true", help="Report without writing")
    parser.add_argument("--verbose", "-v", action="store_true", help="Log each cluster")
    args = parser.parse_args()

    conn = open_nima_db(NIMA_DB_PATH)

    logger.info("Finding duplicate entity clusters...")
    t0 = time.perf_counter()
    clusters = find_clusters(conn)
    logger.info(
        "Found %d clusters covering %d extra rows",
        len(clusters), sum(len(c) - 1 for c in clusters),
    )

    if not clusters:
        logger.info("Nothing to merge.")
        conn.close()
        return

    stats = {"clusters": 0, "merged": 0, "errors": 0}

    if args.dry_run:
        logger.info("DRY RUN — no changes will be written")
        for cluster in clusters:
            winner = _elect_winner(cluster)
            losers = [r for r in cluster if r[0] != winner[0]]
            if args.verbose:
                logger.info(
                    "  Would merge %r: winner=%d(%s) absorbs %s",
                    winner[1], winner[0], winner[2],
                    [(r[0], r[2]) for r in losers],
                )
            stats["clusters"] += 1
            stats["merged"] += len(losers)
        logger.info("Dry run complete: %d clusters, %d rows would be merged", stats["clusters"], stats["merged"])
        conn.close()
        return

    logger.info("Merging under writer lock...")
    with writer_lock():
        # (yields lock path; we don't use it here)
        conn.execute("BEGIN TRANSACTION")
        try:
            for cluster in clusters:
                try:
                    r = merge_cluster(conn, cluster, dry_run=False, verbose=args.verbose)
                    stats["clusters"] += 1
                    stats["merged"] += r["merged"]
                except Exception as e:
                    logger.error("  Cluster %r failed: %s", cluster[0][1], e)
                    stats["errors"] += 1
            conn.commit()
        except Exception as e:
            logger.error("Batch failed, rolling back: %s", e)
            conn.rollback()
            conn.close()
            return

    elapsed = time.perf_counter() - t0

    # Post-merge stats
    remaining = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    mem_links = conn.execute("SELECT COUNT(*) FROM memory_entities").fetchone()[0]

    logger.info("=" * 60)
    logger.info("MERGE COMPLETE in %.1fs", elapsed)
    logger.info("  Clusters merged: %d", stats["clusters"])
    logger.info("  Entities removed: %d", stats["merged"])
    logger.info("  Errors: %d", stats["errors"])
    logger.info("  Entities remaining: %d", remaining)
    logger.info("  Edges remaining: %d", edge_count)
    logger.info("  Memory-entity links: %d", mem_links)
    logger.info("=" * 60)

    conn.close()


if __name__ == "__main__":
    main()
