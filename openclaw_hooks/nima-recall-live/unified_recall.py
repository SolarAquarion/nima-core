#!/usr/bin/env python3
"""
Unified Recall - RRF-based memory retrieval for OpenClaw hooks.
===============================================================

Uses RRFRetriever with all 4 signals (vector, keyword, graph, hebbian)
to provide unified recall from the NIMA SQLite database.

Falls back gracefully when sqlite_vec or embeddings are unavailable
(keyword + graph signals only).

Output format matches what index.js expects from ladybug_recall.py.

Usage:
    python3 unified_recall.py "what did David say about autonomy"
    python3 unified_recall.py "NIMA architecture" --top 5 --json

Author: NIMA v4.0 Phase 2
"""

import json
import os
import sqlite3
import sys
import time
from typing import Dict, List, Optional

# Ensure nima-core is importable
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_THIS_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nima_core.config import NIMA_DB_PATH


def _load_memory_text(db_path: str, memory_ids: List[int]) -> Dict[int, Dict]:
    """Load memory node data for the given IDs from the unified DB."""
    if not memory_ids:
        return {}

    lookup: Dict[int, Dict] = {}
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        placeholders = ",".join("?" for _ in memory_ids)
        rows = conn.execute(
            f"""
            SELECT id, text, summary, who, layer, timestamp
            FROM memory_nodes
            WHERE id IN ({placeholders})
            """,
            memory_ids,
        ).fetchall()

        for row in rows:
            lookup[row["id"]] = {
                "id": row["id"],
                "text": row["text"] or "",
                "summary": row["summary"] or "",
                "who": row["who"] or "unknown",
                "layer": row["layer"] or "unknown",
                "timestamp": row["timestamp"] or 0,
            }
    except Exception as exc:
        print(f"[unified_recall] DB lookup failed: {exc}", file=sys.stderr)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    return lookup


def unified_recall(
    query: str,
    top_k: int = 7,
    who: Optional[str] = None,
    verbose: bool = False,
) -> List[Dict]:
    """
    Run RRF retrieval and return results in the format index.js expects.

    Falls back to keyword+graph only when vector/embedding signals are unavailable.

    Returns:
        List of dicts with keys: turn_id, timestamp, who, layer, summary, text, score
    """
    start = time.time()
    db_path = str(NIMA_DB_PATH)

    if not os.path.exists(db_path):
        if verbose:
            print(f"[unified_recall] DB not found: {db_path}", file=sys.stderr)
        return []

    # Determine which methods are available
    available_methods = ["keyword", "graph", "hebbian"]

    try:
        from nima_core.embeddings import embed  # noqa: F401

        available_methods.insert(0, "vector")
    except Exception:
        if verbose:
            print(
                "[unified_recall] Embeddings unavailable, using keyword+graph only",
                file=sys.stderr,
            )

    try:
        from nima_core.cognition.rrf_retriever import RRFRetriever

        retriever = RRFRetriever(
            graph_db=NIMA_DB_PATH,
            fts_db=NIMA_DB_PATH,
        )
        fused = retriever.retrieve(query, top_k=top_k * 2, methods=available_methods)
    except Exception as exc:
        if verbose:
            print(f"[unified_recall] RRF retrieval failed: {exc}", file=sys.stderr)
        return []

    if not fused:
        return []

    # Load memory texts for the fused IDs
    memory_ids = [mid for mid, _ in fused]
    memory_data = _load_memory_text(db_path, memory_ids)

    results = []
    for mid, score in fused:
        mem = memory_data.get(mid)
        if not mem:
            continue

        # Apply who filter if specified
        if who and mem.get("who") != who:
            continue

        text = mem.get("text") or mem.get("summary") or ""
        summary = mem.get("summary") or text

        results.append(
            {
                "turn_id": f"nima:{mid}",
                "timestamp": mem.get("timestamp", 0),
                "who": mem.get("who", "unknown"),
                "layer": mem.get("layer", "unknown"),
                "summary": summary[:200],
                "text": text[:500],
                "score": round(score, 4),
                "time_ms": round((time.time() - start) * 1000, 1),
            }
        )

        if len(results) >= top_k:
            break

    if verbose:
        elapsed = (time.time() - start) * 1000
        print(
            f"[unified_recall] Found {len(results)} results in {elapsed:.1f}ms "
            f"(methods: {', '.join(available_methods)})",
            file=sys.stderr,
        )

    return results


def get_precog_prep_context() -> Optional[str]:
    """Retrieve cached precognitive preparation context (AC-10).

    Calls ``get_prep_context()`` from ``precog_actions`` and returns the
    compact string for injection into the recall output, or *None*.
    """
    try:
        from nima_core.cognition.precog_actions import get_prep_context

        return get_prep_context()
    except Exception:
        return None


def get_response_modulation() -> Optional[str]:
    """Generate response-style guidance from current affect state (AC-11).

    Instantiates a ``GenericResponseModulator`` backed by the singleton
    ``DynamicAffectSystem`` and returns ``format_for_prompt()`` text, or
    *None* on any failure.
    """
    try:
        from nima_core.cognition.dynamic_affect import get_affect_system
        from nima_core.cognition.response_modulator_v2 import GenericResponseModulator

        affect = get_affect_system()
        modulator = GenericResponseModulator(affect)
        guidance = modulator.format_for_prompt()
        return guidance if guidance else None
    except Exception:
        return None


def main():
    import argparse

    parser = argparse.ArgumentParser(description="NIMA Unified Recall (RRF)")
    parser.add_argument("query", nargs="?", default="memory", help="Search query")
    parser.add_argument("--top", type=int, default=7, help="Top results")
    parser.add_argument("--who", type=str, help="Filter by who")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    args = parser.parse_args()

    results = unified_recall(
        args.query, top_k=args.top, who=args.who, verbose=args.verbose
    )

    # Enrich with precognitive prep and response modulation (AC-10, AC-11)
    prep_context = get_precog_prep_context()
    response_guidance = get_response_modulation()

    if args.json:
        payload = {
            "results": results,
            "prep_context": prep_context,
            "response_guidance": response_guidance,
        }
        print(json.dumps(payload, indent=2))
    else:
        if prep_context:
            print(f"\n--- PRECOGNITIVE PREP ---\n{prep_context}")
        if response_guidance:
            print(f"\n--- RESPONSE GUIDANCE ---\n{response_guidance}")
        print(f"\nQuery: '{args.query}'")
        print(f"Found {len(results)} results\n")
        for i, r in enumerate(results):
            print(f"{i+1}. [{r.get('who', '?')}] {r.get('summary', '')[:100]}...")
            print(f"   Score: {r.get('score', 0):.4f}\n")


if __name__ == "__main__":
    main()
