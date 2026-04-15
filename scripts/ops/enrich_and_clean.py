#!/usr/bin/env python3
"""Enrich + clean the NIMA unified DB.

Nine-phase maintenance script that closes the gaps surfaced by the
enrichment audit. All phases are idempotent and wrapped in a
``BEGIN/COMMIT`` transaction. ``--dry-run`` is the default; writes
require ``--execute``.

Phases:
    1. Delete orphaned ``memory_edges`` (source or target removed)
    2. Delete orphaned ``hebbian_edges`` (endpoint removed)
    3. Normalize ``entities.type`` casing (uppercase canonical)
    4. Merge case-duplicate entities, remap ``memory_entities`` +
       ``knowledge_relations``
    5. Rebuild ``memory_nodes.entities`` JSON cache
    6. Rebuild ``memory_nodes.relationships`` JSON cache
    7. Backfill ``affect_signal`` via detect_affect_from_text
    8. Backfill ``importance_hint`` default
    9. Backfill ``memory_type`` from ``cortex``

Invoke:
    python3 scripts/ops/enrich_and_clean.py                # dry-run
    python3 scripts/ops/enrich_and_clean.py --execute      # apply
    python3 scripts/ops/enrich_and_clean.py --phases 1,2,3 # subset

The live DB at ``~/.nima/memory/nima.db`` is the target. Run this
only while the API is stopped (use ``lsof ~/.nima/memory/nima.db``
to verify). A backup via ``scripts/ops/backup_nima_db.py`` first is
strongly recommended.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nima_core.cognition.emotion_detection import detect_affect_from_text  # noqa: E402
from nima_core.storage.db_health import with_writer_lock  # noqa: E402
from nima_core.storage.unified_db import get_unified_conn  # noqa: E402


_CANONICAL_TYPES = {
    "PERSON", "CONCEPT", "TECHNOLOGY", "TOOL", "PRODUCT", "PROJECT",
    "ORG", "ORGANIZATION", "EVENT", "LOCATION", "DATE", "URL",
    "EMAIL", "IP_ADDRESS", "AGENT",
}


def _canonical_type(raw: str) -> str:
    if not raw:
        return ""
    up = raw.strip().upper()
    if up == "ORGANIZATION":
        return "ORG"
    return up


def phase_1_orphan_memory_edges(conn: Any, dry: bool) -> Dict[str, int]:
    before = conn.execute("SELECT COUNT(*) FROM memory_edges").fetchone()[0]
    orphan_src = conn.execute(
        "SELECT COUNT(*) FROM memory_edges me "
        "LEFT JOIN memory_nodes mn ON mn.id = me.source_id "
        "WHERE mn.id IS NULL"
    ).fetchone()[0]
    orphan_tgt = conn.execute(
        "SELECT COUNT(*) FROM memory_edges me "
        "LEFT JOIN memory_nodes mn ON mn.id = me.target_id "
        "WHERE mn.id IS NULL"
    ).fetchone()[0]
    to_delete = conn.execute(
        "SELECT COUNT(DISTINCT me.id) FROM memory_edges me "
        "LEFT JOIN memory_nodes ns ON ns.id = me.source_id "
        "LEFT JOIN memory_nodes nt ON nt.id = me.target_id "
        "WHERE ns.id IS NULL OR nt.id IS NULL"
    ).fetchone()[0]
    if not dry:
        conn.execute(
            "DELETE FROM memory_edges "
            "WHERE source_id NOT IN (SELECT id FROM memory_nodes) "
            "   OR target_id NOT IN (SELECT id FROM memory_nodes)"
        )
    return {
        "before": before,
        "orphan_source": orphan_src,
        "orphan_target": orphan_tgt,
        "deleted": to_delete,
    }


def phase_2_orphan_hebbian_edges(conn: Any, dry: bool) -> Dict[str, int]:
    before = conn.execute("SELECT COUNT(*) FROM hebbian_edges").fetchone()[0]
    to_delete = conn.execute(
        "SELECT COUNT(*) FROM hebbian_edges he "
        "LEFT JOIN memory_nodes na ON na.id = he.node_a "
        "LEFT JOIN memory_nodes nb ON nb.id = he.node_b "
        "WHERE na.id IS NULL OR nb.id IS NULL"
    ).fetchone()[0]
    if not dry:
        conn.execute(
            "DELETE FROM hebbian_edges "
            "WHERE node_a NOT IN (SELECT id FROM memory_nodes) "
            "   OR node_b NOT IN (SELECT id FROM memory_nodes)"
        )
    return {"before": before, "deleted": to_delete}


def phase_3_normalize_entity_types(conn: Any, dry: bool) -> Dict[str, int]:
    rows = conn.execute("SELECT id, type FROM entities").fetchall()
    updates: List[Tuple[str, int]] = []
    for eid, t in rows:
        canon = _canonical_type(t or "")
        if canon != (t or ""):
            updates.append((canon, eid))
    if not dry and updates:
        conn.executemany("UPDATE entities SET type = ? WHERE id = ?", updates)
    return {"scanned": len(rows), "normalized": len(updates)}


def phase_4_merge_duplicate_entities(conn: Any, dry: bool) -> Dict[str, int]:
    rows = conn.execute("SELECT id, name, type FROM entities").fetchall()
    groups: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    for eid, name, t in rows:
        key = ((name or "").strip().lower(), _canonical_type(t or ""))
        groups[key].append(int(eid))
    remap: Dict[int, int] = {}
    dupe_ids: List[int] = []
    for key, ids in groups.items():
        if len(ids) < 2:
            continue
        canonical = min(ids)
        for dupe in ids:
            if dupe != canonical:
                remap[dupe] = canonical
                dupe_ids.append(dupe)
    if not dry and remap:
        for dupe, canonical in remap.items():
            conn.execute(
                "UPDATE OR IGNORE memory_entities "
                "SET entity_id = ? WHERE entity_id = ?",
                (canonical, dupe),
            )
            conn.execute(
                "DELETE FROM memory_entities WHERE entity_id = ?",
                (dupe,),
            )
            conn.execute(
                "UPDATE knowledge_relations "
                "SET source_entity_id = ? WHERE source_entity_id = ?",
                (canonical, dupe),
            )
            conn.execute(
                "UPDATE knowledge_relations "
                "SET target_entity_id = ? WHERE target_entity_id = ?",
                (canonical, dupe),
            )
            conn.execute("DELETE FROM entities WHERE id = ?", (dupe,))
    return {
        "groups_with_duplicates": sum(1 for v in groups.values() if len(v) > 1),
        "merged_away": len(dupe_ids),
    }


def phase_5_rebuild_entities_cache(conn: Any, dry: bool) -> Dict[str, int]:
    rows = conn.execute(
        "SELECT me.memory_id, e.name, e.type "
        "FROM memory_entities me "
        "JOIN entities e ON e.id = me.entity_id "
        "ORDER BY me.memory_id, e.name"
    ).fetchall()
    per_memory: Dict[int, List[Dict[str, str]]] = defaultdict(list)
    for mid, name, t in rows:
        per_memory[int(mid)].append({"name": name, "type": _canonical_type(t or "")})
    updates: List[Tuple[str, int]] = []
    for mid, items in per_memory.items():
        updates.append((json.dumps(items, ensure_ascii=False), mid))
    mids_with = set(per_memory.keys())
    all_mids_row = conn.execute(
        "SELECT id FROM memory_nodes WHERE entities IS NOT NULL AND entities != '[]'"
    ).fetchall()
    all_mids_with_cache = {int(r[0]) for r in all_mids_row}
    to_clear = sorted(all_mids_with_cache - mids_with)
    clear_updates = [("[]", mid) for mid in to_clear]
    if not dry:
        if updates:
            conn.executemany(
                "UPDATE memory_nodes SET entities = ? WHERE id = ?",
                updates,
            )
        if clear_updates:
            conn.executemany(
                "UPDATE memory_nodes SET entities = ? WHERE id = ?",
                clear_updates,
            )
    return {
        "memories_with_entities": len(per_memory),
        "memories_updated": len(updates),
        "memories_cleared": len(clear_updates),
    }


def phase_6_rebuild_relationships_cache(conn: Any, dry: bool) -> Dict[str, int]:
    rows = conn.execute(
        "SELECT kr.memory_id, s.name AS src, kr.relation, t.name AS tgt "
        "FROM knowledge_relations kr "
        "JOIN entities s ON s.id = kr.source_entity_id "
        "JOIN entities t ON t.id = kr.target_entity_id "
        "WHERE kr.memory_id IS NOT NULL "
        "ORDER BY kr.memory_id"
    ).fetchall()
    per_memory: Dict[int, List[Dict[str, str]]] = defaultdict(list)
    for mid, src, rel, tgt in rows:
        per_memory[int(mid)].append(
            {"source": src, "relation": rel, "target": tgt}
        )
    updates: List[Tuple[str, int]] = []
    for mid, items in per_memory.items():
        updates.append((json.dumps(items, ensure_ascii=False), mid))
    if not dry and updates:
        conn.executemany(
            "UPDATE memory_nodes SET relationships = ? WHERE id = ?",
            updates,
        )
    return {
        "memories_with_relationships": len(per_memory),
        "total_relationship_rows": len(rows),
    }


def phase_7_backfill_affect_signal(conn: Any, dry: bool) -> Dict[str, int]:
    rows = conn.execute(
        "SELECT id, text FROM memory_nodes "
        "WHERE (affect_signal IS NULL OR affect_signal = '') "
        "  AND text IS NOT NULL AND text != ''"
    ).fetchall()
    updates: List[Tuple[str, int]] = []
    for mid, text in rows:
        affects = detect_affect_from_text(text or "") or {}
        if not affects:
            updates.append(("{}", int(mid)))
            continue
        dominant, intensity = max(affects.items(), key=lambda kv: kv[1])
        payload = {
            "dominant": dominant,
            "intensity": float(intensity),
            "all": {k: float(v) for k, v in affects.items()},
        }
        updates.append((json.dumps(payload, ensure_ascii=False), int(mid)))
    if not dry and updates:
        conn.executemany(
            "UPDATE memory_nodes SET affect_signal = ? WHERE id = ?",
            updates,
        )
    return {"scanned": len(rows), "updated": len(updates)}


def phase_8_backfill_importance_hint(conn: Any, dry: bool) -> Dict[str, int]:
    to_update = conn.execute(
        "SELECT COUNT(*) FROM memory_nodes WHERE importance_hint IS NULL"
    ).fetchone()[0]
    if not dry:
        conn.execute(
            "UPDATE memory_nodes SET importance_hint = 0.5 WHERE importance_hint IS NULL"
        )
    return {"updated": to_update}


def phase_9_backfill_memory_type(conn: Any, dry: bool) -> Dict[str, int]:
    rows = conn.execute(
        "SELECT id, cortex FROM memory_nodes "
        "WHERE (memory_type IS NULL OR memory_type = '') "
        "  AND cortex IS NOT NULL AND cortex != ''"
    ).fetchall()
    mapping = {
        "facts": "fact",
        "events": "event",
        "discoveries": "discovery",
        "preferences": "preference",
        "advice": "advice",
    }
    updates: List[Tuple[str, int]] = []
    for mid, cortex in rows:
        mt = mapping.get((cortex or "").lower(), (cortex or "").lower().rstrip("s"))
        updates.append((mt, int(mid)))
    if not dry and updates:
        conn.executemany(
            "UPDATE memory_nodes SET memory_type = ? WHERE id = ?",
            updates,
        )
    return {"scanned": len(rows), "updated": len(updates)}


def phase_10_sync_kernels_to_nodes(conn: Any, dry: bool) -> Dict[str, int]:
    """Sync extracted fields from ``memory_kernels`` into ``memory_nodes``.

    The enrichment worker has historically written its output to
    ``memory_kernels`` (core_fact, topic, memory_type, entities_json,
    relations_json, importance_hint, affect_signal) but never mirrored
    those values back into the ``memory_nodes`` columns that
    retrieval consults. This phase copies them over, overwriting only
    where the destination is NULL/empty so no richer value is
    clobbered.
    """
    rows = conn.execute(
        """
        SELECT
            mk.memory_id,
            mk.core_fact,
            mk.topic,
            mk.memory_type,
            mk.entities_json,
            mk.relations_json,
            mk.importance_hint
        FROM memory_kernels mk
        WHERE mk.memory_id IS NOT NULL
        """
    ).fetchall()

    core_fact_updates: List[Tuple[str, int]] = []
    topic_updates: List[Tuple[str, int]] = []
    memtype_updates: List[Tuple[str, int]] = []
    entities_updates: List[Tuple[str, int]] = []
    rels_updates: List[Tuple[str, int]] = []
    importance_updates: List[Tuple[float, int]] = []

    for mid, core_fact, topic, mtype, entities_json, rels_json, importance in rows:
        mid = int(mid)
        if core_fact:
            core_fact_updates.append((core_fact, mid))
        if topic:
            topic_updates.append((topic, mid))
        if mtype:
            memtype_updates.append((mtype, mid))
        if entities_json:
            entities_updates.append((entities_json, mid))
        if rels_json and rels_json not in ("[]", "null"):
            rels_updates.append((rels_json, mid))
        if importance is not None:
            importance_updates.append((float(importance), mid))

    if not dry:
        if core_fact_updates:
            conn.executemany(
                "UPDATE memory_nodes SET core_fact = ? "
                "WHERE id = ? AND (core_fact IS NULL OR core_fact = '')",
                core_fact_updates,
            )
        if topic_updates:
            conn.executemany(
                "UPDATE memory_nodes SET topic = ? "
                "WHERE id = ? AND (topic IS NULL OR topic = '')",
                topic_updates,
            )
        if memtype_updates:
            conn.executemany(
                "UPDATE memory_nodes SET memory_type = ? "
                "WHERE id = ? AND (memory_type IS NULL OR memory_type = '')",
                memtype_updates,
            )
        if entities_updates:
            conn.executemany(
                "UPDATE memory_nodes SET entities = ? "
                "WHERE id = ? AND (entities IS NULL OR entities = '' OR entities = '[]')",
                entities_updates,
            )
        if rels_updates:
            conn.executemany(
                "UPDATE memory_nodes SET relationships = ? "
                "WHERE id = ? AND (relationships IS NULL OR relationships = '' OR relationships = '[]')",
                rels_updates,
            )
        # importance_hint already defaulted to 0.5 in phase 8; only
        # overwrite the default when the kernel has a concrete value
        # that is clearly non-default.
        if importance_updates:
            conn.executemany(
                "UPDATE memory_nodes SET importance_hint = ? "
                "WHERE id = ? AND (importance_hint IS NULL OR importance_hint = 0.5)",
                importance_updates,
            )
    return {
        "core_fact_sync": len(core_fact_updates),
        "topic_sync": len(topic_updates),
        "memory_type_sync": len(memtype_updates),
        "entities_sync": len(entities_updates),
        "relationships_sync": len(rels_updates),
        "importance_sync": len(importance_updates),
    }


_PHASES = [
    ("1", "orphan_memory_edges", phase_1_orphan_memory_edges),
    ("2", "orphan_hebbian_edges", phase_2_orphan_hebbian_edges),
    ("3", "normalize_entity_types", phase_3_normalize_entity_types),
    ("4", "merge_duplicate_entities", phase_4_merge_duplicate_entities),
    ("5", "rebuild_entities_cache", phase_5_rebuild_entities_cache),
    ("6", "rebuild_relationships_cache", phase_6_rebuild_relationships_cache),
    ("7", "backfill_affect_signal", phase_7_backfill_affect_signal),
    ("8", "backfill_importance_hint", phase_8_backfill_importance_hint),
    ("9", "backfill_memory_type", phase_9_backfill_memory_type),
    ("10", "sync_kernels_to_nodes", phase_10_sync_kernels_to_nodes),
    ("11", "derive_cortex_from_memory_type", None),  # filled below
    ("12", "relationships_via_cooccurrence", None),  # filled below
]


def phase_11_derive_cortex_from_memory_type(conn: Any, dry: bool) -> Dict[str, int]:
    """Populate ``memory_nodes.cortex`` from ``memory_type``.

    Cortex is the plural-form "class" label (facts / events /
    discoveries / preferences / advice); memory_type is the singular
    version now populated at 100%. Derive cortex from memory_type
    when cortex is null/empty, bounded to the canonical set so
    unexpected memory_type values do not leak into cortex.
    """
    mapping = {
        "fact": "facts",
        "event": "events",
        "discovery": "discoveries",
        "preference": "preferences",
        "advice": "advice",
        "episodic": "events",
        "semantic": "facts",
        # NIMA-specific memory_type values seen in the live DB
        "input": "events",          # user turns are event-like
        "output": "events",         # assistant turns are event-like
        "conversation": "events",
        "contemplation": "discoveries",  # reflective thoughts are discoveries
        "legacy_vsa": "facts",
        "case": "facts",
        "profile": "facts",
    }
    rows = conn.execute(
        "SELECT id, memory_type FROM memory_nodes "
        "WHERE (cortex IS NULL OR cortex = '') "
        "  AND memory_type IS NOT NULL AND memory_type != ''"
    ).fetchall()
    updates: List[Tuple[str, int]] = []
    unmapped: Dict[str, int] = defaultdict(int)
    for mid, mt in rows:
        k = (mt or "").strip().lower()
        cortex = mapping.get(k)
        if not cortex:
            unmapped[k] += 1
            continue
        updates.append((cortex, int(mid)))
    if not dry and updates:
        conn.executemany(
            "UPDATE memory_nodes SET cortex = ? WHERE id = ?",
            updates,
        )
    return {
        "scanned": len(rows),
        "updated": len(updates),
        "unmapped_kinds": len(unmapped),
    }


def phase_12_relationships_via_cooccurrence(conn: Any, dry: bool) -> Dict[str, int]:
    """Link ``knowledge_relations`` to memories via entity co-occurrence.

    A relation (source_entity, rel, target_entity) is attached to
    every memory whose ``memory_entities`` rows contain BOTH the
    source and the target. The result populates
    ``memory_nodes.relationships`` with a JSON array of
    ``{source, relation, target}`` records. This rescues the 1k+
    floating relations whose ``memory_id`` was never set by the NER
    extractor.
    """
    rows = conn.execute(
        """
        SELECT
            me_s.memory_id       AS memory_id,
            s.name               AS src_name,
            kr.relation          AS relation,
            t.name               AS tgt_name
        FROM knowledge_relations kr
        JOIN entities s           ON s.id = kr.source_entity_id
        JOIN entities t           ON t.id = kr.target_entity_id
        JOIN memory_entities me_s ON me_s.entity_id = kr.source_entity_id
        JOIN memory_entities me_t ON me_t.entity_id = kr.target_entity_id
                                 AND me_t.memory_id = me_s.memory_id
        """
    ).fetchall()
    per_memory: Dict[int, List[Dict[str, str]]] = defaultdict(list)
    seen: Dict[int, set] = defaultdict(set)
    for mid, src, rel, tgt in rows:
        key = (src, rel, tgt)
        if key in seen[int(mid)]:
            continue
        seen[int(mid)].add(key)
        per_memory[int(mid)].append(
            {"source": src, "relation": rel, "target": tgt}
        )
    updates: List[Tuple[str, int]] = []
    for mid, items in per_memory.items():
        updates.append((json.dumps(items, ensure_ascii=False), mid))
    if not dry and updates:
        # Overwrite '[]' / NULL, preserve non-empty pre-existing
        # relationships so we never clobber a richer value.
        conn.executemany(
            "UPDATE memory_nodes SET relationships = ? "
            "WHERE id = ? AND (relationships IS NULL OR relationships = '' OR relationships = '[]')",
            updates,
        )
    return {
        "scanned_cooccurrences": len(rows),
        "memories_with_relationships": len(per_memory),
        "total_relationship_items": sum(len(v) for v in per_memory.values()),
    }


# Wire phase 11 and 12 into the _PHASES list that was declared
# before the functions were defined.
_PHASES[-2] = ("11", "derive_cortex_from_memory_type", phase_11_derive_cortex_from_memory_type)
_PHASES[-1] = ("12", "relationships_via_cooccurrence", phase_12_relationships_via_cooccurrence)


def phase_13_rebuild_hebbian_from_memory_edges(conn: Any, dry: bool) -> Dict[str, int]:
    """Populate ``hebbian_edges`` from ``memory_edges.semantic_similarity``.

    The Hebbian co-activation graph was built from the first ~100
    memories during early development and then stopped updating — by
    the time the live DB had 30 k+ memories, only 130 hebbian edges
    existed, all between memory ids <120. The graph and hebbian RRF
    signals were effectively disabled.

    ``memory_edges`` already contains the structural co-activation
    data: ``semantic_similarity`` edges are vector-near-neighbour
    pairs the pipeline wrote on every memory store. Mirror each
    such edge into ``hebbian_edges`` as a co_activations=1 seed.
    The HebbianGraphUpdater will keep updating it going forward,
    but we no longer rely on that history being complete.

    Skip (node_a, node_b) pairs that already exist so we never
    downgrade a genuinely-learned weight.
    """
    before = conn.execute("SELECT COUNT(*) FROM hebbian_edges").fetchone()[0]
    # Only pull edges where both endpoints still exist in memory_nodes
    # (phase 1 has already deleted orphans but we re-check for safety).
    rows = conn.execute(
        """
        SELECT me.source_id, me.target_id, COALESCE(me.weight, 1.0)
        FROM memory_edges me
        WHERE me.relation = 'semantic_similarity'
          AND me.source_id IS NOT NULL
          AND me.target_id IS NOT NULL
          AND me.source_id != me.target_id
          AND me.source_id IN (SELECT id FROM memory_nodes)
          AND me.target_id IN (SELECT id FROM memory_nodes)
        """
    ).fetchall()
    # Existing pairs — normalize so (a,b) and (b,a) are the same edge.
    existing = set()
    for a, b in conn.execute("SELECT node_a, node_b FROM hebbian_edges").fetchall():
        existing.add((min(int(a), int(b)), max(int(a), int(b))))

    to_insert: List[Tuple[int, int, float, int, str]] = []
    seen_in_batch: set = set()
    import time as _t
    now = str(int(_t.time()))
    for src, tgt, w in rows:
        a, b = int(src), int(tgt)
        key = (min(a, b), max(a, b))
        if key in existing or key in seen_in_batch:
            continue
        seen_in_batch.add(key)
        to_insert.append((a, b, float(w), 1, now))

    if not dry and to_insert:
        conn.executemany(
            "INSERT INTO hebbian_edges (node_a, node_b, weight, co_activations, last_updated) "
            "VALUES (?, ?, ?, ?, ?)",
            to_insert,
        )
    after = (before + len(to_insert)) if not dry else before
    return {
        "before": before,
        "candidate_edges": len(rows),
        "already_present": len(rows) - len(to_insert) - (len(seen_in_batch) - len(to_insert)),
        "inserted": len(to_insert),
        "after": after,
    }


_PHASES.append(("13", "rebuild_hebbian_from_memory_edges", phase_13_rebuild_hebbian_from_memory_edges))


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--execute", action="store_true", help="apply changes (default: dry-run)")
    p.add_argument(
        "--phases",
        default="1,2,3,4,5,6,7,8,9,10,11,12,13",
        help="comma-separated phase numbers to run (default: all)",
    )
    args = p.parse_args(argv)

    dry = not args.execute
    want_phases = {x.strip() for x in args.phases.split(",") if x.strip()}

    print(f"mode: {'DRY RUN' if dry else 'EXECUTE'}")
    print(f"phases: {sorted(want_phases)}")
    print()

    conn = get_unified_conn()
    try:
        with with_writer_lock():
            conn.execute("BEGIN")
            for num, name, fn in _PHASES:
                if num not in want_phases:
                    continue
                t0 = time.perf_counter()
                try:
                    stats = fn(conn, dry)
                    dt = (time.perf_counter() - t0) * 1000.0
                    print(f"phase {num} {name}: {dt:.0f}ms")
                    for k, v in stats.items():
                        print(f"  {k}: {v}")
                except Exception as exc:
                    print(f"phase {num} {name}: FAILED: {exc}", file=sys.stderr)
                    conn.execute("ROLLBACK")
                    return 2
            if dry:
                conn.execute("ROLLBACK")
                print("\nDRY RUN - no changes committed. Pass --execute to apply.")
            else:
                conn.execute("COMMIT")
                print("\nOK: changes committed.")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
