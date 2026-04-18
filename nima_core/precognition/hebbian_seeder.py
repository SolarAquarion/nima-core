"""Hebbian edge seeder — derives edges from memory-node entity co-occurrence.

Seeds `hebbian_edges` (node_a, node_b are memory_nodes.id) from pairs of memory
nodes that share >= min_shared entities. This allows HebbianSpreader to activate
once COUNT(hebbian_edges) crosses its 100-edge readiness gate.

Designed to complement (not replace) phase_13_rebuild_hebbian_from_memory_edges
in scripts/ops/enrich_and_clean.py. Gated in engine.py to only run when COUNT < 100.
"""

from __future__ import annotations

import logging
import time
from typing import Dict

logger = logging.getLogger(__name__)


def seed_hebbian_from_entity_cooccurrence(
    conn,
    min_shared: int = 1,
    max_pairs: int = 20000,
) -> Dict[str, int]:
    """Seed hebbian_edges from memory-node entity co-occurrence.

    Two memory nodes that share >= min_shared entities become a Hebbian edge.
    node_a/node_b are memory_nodes.id (not entity ids) — matches the canonical
    schema at nima_core/storage/unified_db.py:465-473 and the join used by
    HebbianSpreader.predict() at hebbian_spreader.py:99.

    Idempotent: existing edges are skipped. Never downgrades learned weights.
    Uses executemany for batch insert to avoid per-row execute overhead on
    large DBs (up to 20k pairs).

    Returns:
        Dict with keys: before, candidate_pairs, inserted, after
    """
    before = conn.execute("SELECT COUNT(*) FROM hebbian_edges").fetchone()[0]

    rows = conn.execute(
        """
        SELECT me1.memory_id AS a, me2.memory_id AS b, COUNT(*) AS shared
        FROM memory_entities me1
        JOIN memory_entities me2
            ON me1.entity_id = me2.entity_id
           AND me1.memory_id < me2.memory_id
        JOIN memory_nodes mn1
            ON mn1.id = me1.memory_id AND mn1.is_ghost = 0
        JOIN memory_nodes mn2
            ON mn2.id = me2.memory_id AND mn2.is_ghost = 0
        GROUP BY me1.memory_id, me2.memory_id
        HAVING shared >= ?
        ORDER BY shared DESC
        LIMIT ?
        """,
        (min_shared, max_pairs),
    ).fetchall()

    existing = {
        (min(r[0], r[1]), max(r[0], r[1]))
        for r in conn.execute("SELECT node_a, node_b FROM hebbian_edges").fetchall()
    }
    now = str(int(time.time()))

    to_insert = []
    for a, b, shared in rows:
        key = (min(a, b), max(a, b))
        if key in existing:
            continue
        weight = min(0.5, 0.1 * shared)  # cap so learned weights can overtake
        to_insert.append((key[0], key[1], weight, shared, now))

    if to_insert:
        from nima_core.storage.db_health import with_writer_lock, db_path_of
        with with_writer_lock(db_path=db_path_of(conn)):
            conn.executemany(
                "INSERT OR IGNORE INTO hebbian_edges (node_a, node_b, weight, co_activations, last_updated) "
                "VALUES (?, ?, ?, ?, ?)",
                to_insert,
            )
            # Safe to commit inside the lock; engine.py passes conn for
            # reads only to all other components (feedback writes go
            # through PrecognitionStorage._conn, miners are read-only).
            conn.commit()

    after = conn.execute("SELECT COUNT(*) FROM hebbian_edges").fetchone()[0]
    logger.info(
        "hebbian_seeder: before=%d candidates=%d inserted=%d after=%d",
        before,
        len(rows),
        len(to_insert),
        after,
    )
    return {
        "before": before,
        "candidate_pairs": len(rows),
        "inserted": len(to_insert),
        "after": after,
    }
