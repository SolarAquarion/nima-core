#!/usr/bin/env python3
"""
Quick Recall — Uses unified_recall (RRF: vector + keyword + graph + hebbian).

Usage:
    python3 quick_recall.py "what did David say about autonomy"
    python3 quick_recall.py "NIMA architecture" --top 5
    python3 quick_recall.py "Melissa" --compact

Uses:
    - RRFRetriever with all 4 signals via unified_recall
    - NIMA unified SQLite (memory_nodes + memory_fts)
"""

import sys
import os
import time

# NOTE: This sys.path manipulation is intentional for the OpenClaw hook runtime.
# quick_recall.py is invoked as a standalone script by OpenClaw's hook runner
# (not as part of an installed package), so the nima-recall-live directory must
# be on sys.path for sibling imports (e.g. unified_recall) to resolve.
# To eliminate this, install nima-core in editable mode (`pip install -e .`)
# in the active virtual environment, then remove this block.
sys.path.insert(
    0,
    os.path.expanduser(
        "~/.openclaw/workspace/nima-core/openclaw_hooks/nima-recall-live"
    ),
)


def quick_recall(query: str, top_k: int = 3, compact: bool = False):
    """Run unified_recall with RRF multi-signal search."""
    start = time.time()

    try:
        from unified_recall import unified_recall as _recall

        memories = _recall(query, top_k=top_k)
        elapsed = time.time() - start

        if not memories:
            print(f"NIMA: No relevant memories ({elapsed:.1f}s)")
            return

        print(f"NIMA ({elapsed:.1f}s):")

        if compact:
            for mem in memories[:top_k]:
                content = mem.get("text", mem.get("summary", ""))
                text = content[:200] + "..." if len(content) > 200 else content
                print(f"  * {text}")
        else:
            print(f"\n**Query:** {query}")
            print(f"**Results:** {len(memories)} found\n")
            for i, mem in enumerate(memories[:top_k], 1):
                content = mem.get("text", mem.get("summary", ""))
                text = content[:300] + "..." if len(content) > 300 else content
                print(f"{i}. {text}\n")

    except Exception as e:
        print(f"NIMA Error: {e}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Quick NIMA recall with embeddings")
    parser.add_argument("query", help="What to search for")
    parser.add_argument(
        "--top", type=int, default=3, help="Number of results (default: 3)"
    )
    parser.add_argument("--compact", action="store_true", help="Compact output format")

    args = parser.parse_args()
    quick_recall(args.query, top_k=args.top, compact=args.compact)
