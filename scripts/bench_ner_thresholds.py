#!/usr/bin/env python3
"""
Benchmark NER confidence thresholds and entity caps.

Tests several (min_confidence, max_entities) combinations on a random
sample of memories and reports speed vs entity yield.

Usage:
    python scripts/bench_ner_thresholds.py --samples 20
"""

import argparse
import sys
import time
from pathlib import Path
from statistics import mean, median

nima_core_path = Path(__file__).parent.parent
if nima_core_path.exists():
    sys.path.insert(0, str(nima_core_path))

from nima_core.config import NIMA_DB_PATH, NIMA_LLM_MODEL
from nima_core.cognition.ner_extractor import NERExtractor
from nima_core.cognition.ontology import NIMA_ONTOLOGY
from nima_core.storage import open_nima_db, fetch_as_dicts


CONFIGS = [
    # (min_confidence, max_entities, label)
    (0.0, 999, "baseline (no filter)"),
    (0.5, 15,  "loose  (conf≥0.5, cap=15)"),
    (0.7, 10,  "medium (conf≥0.7, cap=10)  ← default"),
    (0.8, 7,   "strict (conf≥0.8, cap=7)"),
    (0.9, 5,   "tight  (conf≥0.9, cap=5)"),
]


def sample_memories(n: int) -> list[dict]:
    conn = open_nima_db(NIMA_DB_PATH, readonly=True)
    rows = fetch_as_dicts(
        conn,
        """SELECT id, text FROM memory_nodes
           WHERE is_ghost = 0 AND text IS NOT NULL AND LENGTH(text) > 50
           ORDER BY RANDOM() LIMIT ?""",
        (n,),
    )
    conn.close()
    return rows


def run_config(rows: list[dict], min_conf: float, max_ent: int) -> dict:
    extractor = NERExtractor(max_entities=max_ent, min_confidence=min_conf)
    latencies, entity_counts, relation_counts = [], [], []

    for row in rows:
        t0 = time.perf_counter()
        result = extractor.extract(row["text"], NIMA_ONTOLOGY)
        latencies.append((time.perf_counter() - t0) * 1000)
        entity_counts.append(len(result.get("entities", [])))
        relation_counts.append(len(result.get("relations", [])))

    return {
        "avg_latency_ms": mean(latencies),
        "median_latency_ms": median(latencies),
        "avg_entities": mean(entity_counts),
        "avg_relations": mean(relation_counts),
        "total_entities": sum(entity_counts),
        "total_relations": sum(relation_counts),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", "-n", type=int, default=20)
    args = parser.parse_args()

    print(f"\nNER threshold benchmark — {args.samples} random memories, model={NIMA_LLM_MODEL}\n")
    rows = sample_memories(args.samples)
    if not rows:
        print("No memories found.")
        return

    print(f"{'Config':<35} {'Avg ms':>8} {'Med ms':>8} {'AvgEnt':>7} {'AvgRel':>7} {'TotalEnt':>9} {'TotalRel':>9}")
    print("-" * 90)

    for min_conf, max_ent, label in CONFIGS:
        stats = run_config(rows, min_conf, max_ent)
        print(
            f"{label:<35} "
            f"{stats['avg_latency_ms']:>8.0f} "
            f"{stats['median_latency_ms']:>8.0f} "
            f"{stats['avg_entities']:>7.1f} "
            f"{stats['avg_relations']:>7.1f} "
            f"{stats['total_entities']:>9} "
            f"{stats['total_relations']:>9}"
        )

    print()


if __name__ == "__main__":
    main()
