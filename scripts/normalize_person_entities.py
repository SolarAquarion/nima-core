#!/usr/bin/env python3
"""Person Entity Normalization — merges near-duplicate Person entities.

Phase 1 (auto): Groups Person entities whose names are identical after
stripping spaces/underscores/hyphens and lowercasing.
  e.g. "david dorta", "daviddorta", "david_dorta" → all merge into the
  winner (highest mention_count).

Phase 2 (report): Identifies prefix/substring candidates for manual review.
  e.g. "david" ⊂ "david dorta" — reported but NOT auto-merged.

Phase 3 (optional --purge-noise): Removes generic/pronoun Person entities
  (you, me, i, he, she, user, people, family, …) that add noise to the graph.

Usage:
    python scripts/normalize_person_entities.py --dry-run
    python scripts/normalize_person_entities.py
    python scripts/normalize_person_entities.py --purge-noise
    python scripts/normalize_person_entities.py --db /path/to/memory_graph.db
"""
from __future__ import annotations

import argparse
import logging
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("nima.normalize_persons")

try:
    from nima_core.config import NIMA_DB_PATH as _NIMA_DB_PATH
    DEFAULT_DB = str(_NIMA_DB_PATH)
except Exception:
    DEFAULT_DB = str(Path.home() / ".nima" / "nima.db")

# Generic tokens that are not real person names
NOISE_NAMES: Set[str] = {
    "you", "me", "i", "he", "she", "they", "we", "it",
    "user", "users", "person", "people", "someone", "anyone",
    "kids", "kid", "children", "child", "family", "families",
    "friend", "friends", "reviewer", "reviewers",
    "code reviewer", "code reviewers",
    "client", "clients", "customer", "customers",
    "manager", "managers", "developer", "developers",
    "team", "teams", "admin", "admins",
}


def _normalize(name: str) -> str:
    """Canonical form matching GraphRepository._normalize_entity_name:
    lowercase, replace underscores/hyphens between word chars with spaces,
    collapse whitespace. Preserves spaces so normalized names round-trip
    correctly through the write-time canonicalization path."""
    n = name.lower().strip()
    n = re.sub(r"(?<=[a-z0-9])[_\-](?=[a-z0-9])", " ", n)
    return re.sub(r"\s+", " ", n).strip()


def _load_persons(conn: sqlite3.Connection) -> List[Dict]:
    rows = conn.execute(
        "SELECT id, name, mention_count FROM entities WHERE type='Person' ORDER BY mention_count DESC"
    ).fetchall()
    return [{"id": r[0], "name": r[1], "mention_count": r[2] or 0} for r in rows]


def _build_merge_clusters(persons: List[Dict]) -> List[Tuple[Dict, List[Dict]]]:
    """Phase 1: group by normalized name → (winner, [losers])."""
    buckets: Dict[str, List[Dict]] = defaultdict(list)
    for p in persons:
        buckets[_normalize(p["name"])].append(p)

    clusters = []
    for norm_key, group in buckets.items():
        if len(group) < 2 or not norm_key:
            continue
        # Winner = highest mention_count (already sorted desc)
        winner = max(group, key=lambda x: x["mention_count"])
        losers = [p for p in group if p["id"] != winner["id"]]
        clusters.append((winner, losers))

    return clusters


def _find_prefix_candidates(persons: List[Dict]) -> List[Tuple[Dict, Dict]]:
    """Phase 2: find pairs where one name is a prefix of another (not already merged)."""
    by_norm: Dict[str, Dict] = {_normalize(p["name"]): p for p in persons}
    candidates = []
    norms = sorted(by_norm.keys(), key=len)

    for i, short in enumerate(norms):
        if not short:
            continue
        for long in norms[i + 1:]:
            if long.startswith(short) and long != short:
                candidates.append((by_norm[short], by_norm[long]))

    return candidates


def _merge_cluster(
    conn: sqlite3.Connection,
    winner: Dict,
    losers: List[Dict],
    dry_run: bool,
) -> int:
    """Remap all FK references from losers → winner, then delete losers."""
    loser_ids = [loser["id"] for loser in losers]
    if not loser_ids:
        return 0

    placeholders = ",".join("?" * len(loser_ids))

    if dry_run:
        return len(loser_ids)

    # Remap edges.source_id
    for lid in loser_ids:
        conn.execute(
            "UPDATE OR IGNORE edges SET source_id=? WHERE source_id=?",
            (winner["id"], lid),
        )
        conn.execute("DELETE FROM edges WHERE source_id=?", (lid,))

    # Remap edges.target_id
    for lid in loser_ids:
        conn.execute(
            "UPDATE OR IGNORE edges SET target_id=? WHERE target_id=?",
            (winner["id"], lid),
        )
        conn.execute("DELETE FROM edges WHERE target_id=?", (lid,))

    conn.execute("DELETE FROM edges WHERE source_id = target_id")

    # Remap memory_entities — PK is (memory_id, entity_id, role); only delete
    # loser rows that would conflict: i.e., winner already has the same
    # (memory_id, role) pair. Rows with a different role are safe to remap.
    conn.execute(
        f"""
        DELETE FROM memory_entities
        WHERE entity_id IN ({placeholders})
          AND EXISTS (
              SELECT 1 FROM memory_entities me2
              WHERE me2.entity_id = ?
                AND me2.memory_id = memory_entities.memory_id
                AND COALESCE(me2.role, '') = COALESCE(memory_entities.role, '')
          )
        """,
        loser_ids + [winner["id"]],
    )
    for lid in loser_ids:
        conn.execute(
            "UPDATE memory_entities SET entity_id=? WHERE entity_id=?",
            (winner["id"], lid),
        )

    # Merge mention_count onto winner
    total_extra = sum(loser["mention_count"] for loser in losers)
    conn.execute(
        "UPDATE entities SET mention_count = mention_count + ? WHERE id = ?",
        (total_extra, winner["id"]),
    )

    # Delete losers
    conn.execute(f"DELETE FROM entities WHERE id IN ({placeholders})", loser_ids)

    return len(loser_ids)


def _purge_noise(
    conn: sqlite3.Connection,
    persons: List[Dict],
    dry_run: bool,
) -> int:
    """Delete Person entities whose names are generic noise tokens."""
    to_delete = [
        p for p in persons
        if p["name"].lower().strip() in NOISE_NAMES
    ]
    if not to_delete:
        return 0

    logger.info("Noise entities to purge (%d):", len(to_delete))
    for p in to_delete:
        logger.info("  id=%-6d %-30s x%d", p["id"], p["name"], p["mention_count"])

    if dry_run:
        return len(to_delete)

    for p in to_delete:
        ids = [p["id"]]
        conn.execute("DELETE FROM edges WHERE source_id=?", ids)
        conn.execute("DELETE FROM edges WHERE target_id=?", ids)
        conn.execute("DELETE FROM memory_entities WHERE entity_id=?", ids)
        conn.execute("DELETE FROM entities WHERE id=?", ids)

    return len(to_delete)


def run(db_path: str, dry_run: bool, purge_noise: bool) -> None:
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.execute("PRAGMA foreign_keys = ON")
    total_merged = 0

    try:
        persons = _load_persons(conn)
        logger.info("Loaded %d Person entities from %s", len(persons), db_path)

        # Phase 1: auto-merge exact normalization matches
        clusters = _build_merge_clusters(persons)
        logger.info("\n=== PHASE 1: AUTO-MERGE (normalization) — %d clusters ===", len(clusters))
        for winner, losers in clusters:
            loser_names = [loser["name"] for loser in losers]
            logger.info(
                "  MERGE \"%s\" (x%d) ← %s",
                winner["name"], winner["mention_count"],
                " + ".join(f'"{n}"' for n in loser_names),
            )
            merged = _merge_cluster(conn, winner, losers, dry_run)
            total_merged += merged

        if not dry_run:
            conn.commit()
        logger.info("Phase 1: %d loser entities %s", total_merged, "[DRY RUN]" if dry_run else "merged")

        # Phase 2: report prefix candidates (no auto-merge)
        current_persons = _load_persons(conn) if not dry_run else persons
        candidates = _find_prefix_candidates(current_persons)
        if candidates:
            logger.info("\n=== PHASE 2: PREFIX CANDIDATES (manual review) ===")
            for short, long in candidates[:20]:
                logger.info(
                    "  \"%s\" (x%d)  may be same as  \"%s\" (x%d)",
                    short["name"], short["mention_count"],
                    long["name"], long["mention_count"],
                )
            if len(candidates) > 20:
                logger.info("  ... and %d more", len(candidates) - 20)
        else:
            logger.info("\nPhase 2: no prefix candidates found")

        # Phase 3 (optional): purge noise
        if purge_noise:
            current_persons = _load_persons(conn) if not dry_run else persons
            logger.info("\n=== PHASE 3: NOISE PURGE ===")
            purged = _purge_noise(conn, current_persons, dry_run)
            if not dry_run and purged:
                conn.commit()
            logger.info("Phase 3: %d noise entities %s", purged, "[DRY RUN]" if dry_run else "purged")

    finally:
        conn.close()

    logger.info(
        "\nDone%s — merged=%d",
        " [DRY RUN]" if dry_run else "",
        total_merged,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Normalize near-duplicate Person entities")
    parser.add_argument("--db", default=DEFAULT_DB, help="Path to memory_graph.db")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing")
    parser.add_argument(
        "--purge-noise", action="store_true",
        help="Also delete generic/pronoun Person entities (you, me, i, user, …)",
    )
    args = parser.parse_args()
    run(db_path=args.db, dry_run=args.dry_run, purge_noise=args.purge_noise)


if __name__ == "__main__":
    main()
