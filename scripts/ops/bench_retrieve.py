#!/usr/bin/env python3
"""Benchmark retrieve() against the live DB.

Prints n / p50 / p95 / p99 / max / min end-to-end so operators can
verify the repair produced the expected speedup. Warms up once
before sampling. Does not mutate the DB.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

os.environ.setdefault("NIMA_ENRICHMENT_WORKER_ENABLED", "0")

from nima_core.cognition.rrf_retriever import RRFRetriever  # noqa: E402

QUERIES = [
    "what did we discuss about federation dedup last week",
    "nima memory retrieval pipeline",
    "hebbian edge scoring",
    "cortical filter lobe region",
    "who is david",
    "recent tool calls",
    "project status updates",
    "memory consolidation",
    "retrieval budget enforcement",
    "vector similarity search",
]


def main() -> int:
    r = RRFRetriever(parallel=True)
    r.prewarm()
    r.retrieve(QUERIES[0], namespaces={"lilu"}, top_k=7)  # warmup

    samples_ms: list[float] = []
    for q in QUERIES * 3:  # 30 calls total
        t0 = time.perf_counter()
        r.retrieve(q, namespaces={"lilu"}, top_k=7)
        samples_ms.append((time.perf_counter() - t0) * 1000)
    r.close()

    samples_ms.sort()

    def pct(p: float) -> float:
        return samples_ms[min(len(samples_ms) - 1, int(len(samples_ms) * p))]

    print(f"n={len(samples_ms)}")
    print(f"  p50 = {pct(0.50):7.1f} ms")
    print(f"  p95 = {pct(0.95):7.1f} ms")
    print(f"  p99 = {pct(0.99):7.1f} ms")
    print(f"  max = {max(samples_ms):7.1f} ms")
    print(f"  min = {min(samples_ms):7.1f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
