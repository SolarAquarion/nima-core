#!/usr/bin/env python3
"""
Entity Synthesis — structured "what does NIMA know about X?"

Queries the entity graph + linked memories and returns a structured
profile: who/what the entity is, relationships to other entities,
and a curated set of memory excerpts that mention it.

Usage:
    python scripts/entity_synthesis.py "david dorta"
    python scripts/entity_synthesis.py "nima" --top 10
    python scripts/entity_synthesis.py "hmf" --json
"""

import argparse
import json
import sys
from pathlib import Path

nima_core_path = Path(__file__).parent.parent
if nima_core_path.exists():
    sys.path.insert(0, str(nima_core_path))

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.open import open_nima_db


def synthesize(name: str, top_memories: int = 8) -> dict:
    """Return a structured entity profile dict."""
    conn = open_nima_db(NIMA_DB_PATH, readonly=True)
    canonical = name.strip().lower()

    # Find the entity (exact then fuzzy)
    row = conn.execute(
        "SELECT id, name, type, occurrence_count, first_seen, last_seen, attributes "
        "FROM entities WHERE LOWER(TRIM(name)) = ? ORDER BY occurrence_count DESC LIMIT 1",
        (canonical,),
    ).fetchone()
    if not row:
        row = conn.execute(
            "SELECT id, name, type, occurrence_count, first_seen, last_seen, attributes "
            "FROM entities WHERE LOWER(name) LIKE ? ORDER BY occurrence_count DESC LIMIT 1",
            (f"%{canonical}%",),
        ).fetchone()
    if not row:
        conn.close()
        return {"error": f"Entity {name!r} not found in graph"}

    eid, ename, etype, occ, first_seen, last_seen, attributes = row

    # Memory count + layers
    mem_stats = conn.execute("""
        SELECT mn.layer, COUNT(*) as cnt
        FROM memory_entities me
        JOIN memory_nodes mn ON mn.id = me.memory_id
        WHERE me.entity_id = ? AND mn.is_ghost = 0
        GROUP BY mn.layer ORDER BY cnt DESC
    """, (eid,)).fetchall()

    total_memories = sum(r[1] for r in mem_stats)

    # Outgoing relationships
    out_rels = conn.execute("""
        SELECT e2.name, e2.type, ed.relationship, ed.weight, ed.fact
        FROM edges ed
        JOIN entities e2 ON e2.id = ed.target_id
        WHERE ed.source_id = ?
        ORDER BY ed.weight DESC LIMIT 15
    """, (eid,)).fetchall()

    # Incoming relationships
    in_rels = conn.execute("""
        SELECT e1.name, e1.type, ed.relationship, ed.weight, ed.fact
        FROM edges ed
        JOIN entities e1 ON e1.id = ed.source_id
        WHERE ed.target_id = ?
        ORDER BY ed.weight DESC LIMIT 10
    """, (eid,)).fetchall()

    # Co-mentioned entities (via shared memory links)
    # Wire Issue 18: filter ghost memories from co-mention count
    co_entities = conn.execute("""
        SELECT e2.name, e2.type, COUNT(*) as shared_memories
        FROM memory_entities me1
        JOIN memory_entities me2 ON me2.memory_id = me1.memory_id AND me2.entity_id != me1.entity_id
        JOIN memory_nodes mn ON mn.id = me2.memory_id
        JOIN entities e2 ON e2.id = me2.entity_id
        WHERE me1.entity_id = ? AND mn.is_ghost = 0
        GROUP BY e2.id ORDER BY shared_memories DESC LIMIT 10
    """, (eid,)).fetchall()

    # Representative memory excerpts (most recent, non-ghost, meaningful length)
    memories = conn.execute("""
        SELECT mn.id, mn.layer, mn.timestamp, mn.text, mn.who
        FROM memory_entities me
        JOIN memory_nodes mn ON mn.id = me.memory_id
        WHERE me.entity_id = ? AND mn.is_ghost = 0
          AND LENGTH(mn.text) > 50
        ORDER BY mn.timestamp DESC
        LIMIT ?
    """, (eid, top_memories)).fetchall()

    conn.close()

    # Format attributes
    try:
        attrs = json.loads(attributes) if attributes else {}
    except Exception:
        attrs = {}

    return {
        "entity": {
            "id": eid,
            "name": ename,
            "type": etype,
            "occurrences": occ,
            "attributes": attrs,
            "first_seen": first_seen,
            "last_seen": last_seen,
        },
        "memory_coverage": {
            "total": total_memories,
            "by_layer": {r[0]: r[1] for r in mem_stats},
        },
        "relationships": {
            "outgoing": [
                {
                    "target": r[0], "target_type": r[1],
                    "relation": r[2], "weight": r[3],
                    "fact": r[4] or "",
                }
                for r in out_rels
            ],
            "incoming": [
                {
                    "source": r[0], "source_type": r[1],
                    "relation": r[2], "weight": r[3],
                    "fact": r[4] or "",
                }
                for r in in_rels
            ],
        },
        "co_mentioned_with": [
            {"entity": r[0], "type": r[1], "shared_memories": r[2]}
            for r in co_entities
        ],
        "memory_excerpts": [
            {
                "id": m[0], "layer": m[1], "timestamp": m[2],
                "who": m[4], "text": m[3][:400],
            }
            for m in memories
        ],
    }


def _print_profile(profile: dict):
    if "error" in profile:
        print(f"Error: {profile['error']}")
        return

    e = profile["entity"]
    cov = profile["memory_coverage"]
    rels = profile["relationships"]

    print(f"\n{'═'*65}")
    print(f"  {e['name'].upper()}  ({e['type']})")
    print(f"{'═'*65}")
    print(f"  Occurrences: {e['occurrences']}  |  Memories: {cov['total']}")
    print(f"  Memory layers: {', '.join(f'{k}:{v}' for k,v in sorted(cov['by_layer'].items(), key=lambda x: -x[1]))}")

    if rels["outgoing"]:
        print(f"\n  → Outgoing relationships ({len(rels['outgoing'])}):")
        for r in rels["outgoing"]:
            fact = f" — {r['fact'][:70]!r}" if r["fact"] else ""
            print(f"      [{r['relation']:25s}] → {r['target']} ({r['target_type']})  w={r['weight']:.2f}{fact}")

    if rels["incoming"]:
        print(f"\n  ← Incoming relationships ({len(rels['incoming'])}):")
        for r in rels["incoming"]:
            fact = f" — {r['fact'][:60]!r}" if r["fact"] else ""
            print(f"      {r['source']} ({r['source_type']}) [{r['relation']:20s}] w={r['weight']:.2f}{fact}")

    if profile["co_mentioned_with"]:
        print(f"\n  ~ Co-mentioned with:")
        for c in profile["co_mentioned_with"][:8]:
            print(f"      {c['entity']:25s} ({c['type']:12s}) in {c['shared_memories']} memories")

    if profile["memory_excerpts"]:
        print(f"\n  ◈ Recent memory excerpts ({len(profile['memory_excerpts'])}):")
        for m in profile["memory_excerpts"][:5]:
            from datetime import datetime
            try:
                ts = datetime.fromtimestamp(m["timestamp"] / 1000).strftime("%Y-%m-%d")
            except Exception:
                ts = str(m["timestamp"])
            text = m["text"][:200].replace("\n", " ")
            print(f"\n    [{ts}] [{m['layer']}] {m['who']}")
            print(f"    {text!r}")

    print()


def main():
    parser = argparse.ArgumentParser(description="NIMA entity synthesis")
    parser.add_argument("entity", help="Entity name to look up")
    parser.add_argument("--top", type=int, default=8, help="Number of memory excerpts (default 8)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Output raw JSON")
    args = parser.parse_args()

    profile = synthesize(args.entity, top_memories=args.top)

    if args.as_json:
        print(json.dumps(profile, indent=2, default=str))
    else:
        _print_profile(profile)


if __name__ == "__main__":
    main()
