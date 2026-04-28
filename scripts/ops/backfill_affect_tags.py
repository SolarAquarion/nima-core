#!/usr/bin/env python3
"""Backfill memory_affective_tags for historical memory_nodes that were never tagged.

The _detect_and_tag_affect function in the API only fires for memories written
through the running server. Older memories have no affect tag, making them
invisible to affect-guided retrieval. This script fills the gap by calling
POST /affect/detect on the running NIMA API for each untagged memory.

Usage:
    python scripts/ops/backfill_affect_tags.py
    python scripts/ops/backfill_affect_tags.py --dry-run
    python scripts/ops/backfill_affect_tags.py --limit 500 --batch-size 5 --concurrency 5
    python scripts/ops/backfill_affect_tags.py --api-url http://127.0.0.1:8766
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import List, NamedTuple, Optional, Tuple

# Ensure project root is on path so nima_core imports work
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from contextlib import closing  # noqa: E402
from nima_core.storage.open import open_nima_db  # noqa: E402

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_API_URL = "http://127.0.0.1:8766"
DEFAULT_CONCURRENCY = 3
DEFAULT_BATCH_SIZE = 50
TEXT_TRUNCATE = 500
TARGET_LAYERS = ("input", "output", "agent")

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("backfill_affect")


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

class MemoryRow(NamedTuple):
    id: int
    text: str


class TagResult(NamedTuple):
    memory_id: int
    affect: List[float]
    dominant: str
    valence: str
    elapsed_ms: float
    error: Optional[str]


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def get_db_path() -> str:
    """Resolve DB path via nima_core config, falling back to default."""
    try:
        from nima_core.config import NIMA_DB_PATH
        return NIMA_DB_PATH
    except Exception:
        import os
        return os.path.expanduser("~/.nima/memory/nima.db")


def fetch_untagged(db_path: str, limit: int) -> List[MemoryRow]:
    """Return memory_nodes that have no entry in memory_affective_tags."""
    layers_placeholder = ",".join("?" * len(TARGET_LAYERS))
    query = f"""
        SELECT m.id, m.text
        FROM memory_nodes m
        WHERE m.text IS NOT NULL
          AND m.text != ''
          AND m.layer IN ({layers_placeholder})
          AND NOT EXISTS (
              SELECT 1 FROM memory_affective_tags t
              WHERE t.memory_id = m.id
          )
        ORDER BY m.id
        LIMIT ?
    """
    with closing(open_nima_db(db_path)) as conn:
        rows = conn.execute(query, (*TARGET_LAYERS, limit)).fetchall()
    return [MemoryRow(id=r[0], text=r[1]) for r in rows]


def count_untagged(db_path: str) -> int:
    """Count total untagged memories (ignoring --limit)."""
    layers_placeholder = ",".join("?" * len(TARGET_LAYERS))
    query = f"""
        SELECT COUNT(*)
        FROM memory_nodes m
        WHERE m.text IS NOT NULL
          AND m.text != ''
          AND m.layer IN ({layers_placeholder})
          AND NOT EXISTS (
              SELECT 1 FROM memory_affective_tags t
              WHERE t.memory_id = m.id
          )
    """
    with closing(open_nima_db(db_path)) as conn:
        return conn.execute(query, TARGET_LAYERS).fetchone()[0]


def write_tag(db_path: str, result: TagResult) -> None:
    """Write a single affect tag directly to memory_affective_tags.

    Note: the live schema uses 'created_at' with a datetime('now') default,
    not 'captured_at'. We write directly rather than calling
    store_memory_affective_tag to avoid that column mismatch.
    """
    affects = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
    vector = result.affect
    dominant_idx = int(max(range(len(vector)), key=lambda i: vector[i]))
    dominant_affect = affects[dominant_idx] if dominant_idx < len(affects) else result.dominant
    intensity = float(vector[dominant_idx]) if vector else 0.0

    with closing(open_nima_db(db_path)) as conn:
        conn.execute(
            """INSERT OR REPLACE INTO memory_affective_tags
               (memory_id, affect_vector, dominant_affect, intensity, valence)
               VALUES (?, ?, ?, ?, ?)""",
            (
                result.memory_id,
                json.dumps(vector),
                dominant_affect,
                intensity,
                result.valence,
            ),
        )
        conn.commit()


# ---------------------------------------------------------------------------
# HTTP helper
# ---------------------------------------------------------------------------

def call_affect_detect(api_url: str, text: str, timeout: float = 30.0) -> Tuple[dict, float]:
    """POST /affect/detect and return (response_dict, elapsed_ms).

    Raises urllib.error.URLError or ValueError on failure.
    """
    url = f"{api_url.rstrip('/')}/affect/detect"
    payload = json.dumps({"text": text[:TEXT_TRUNCATE]}).encode()
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    data = json.loads(body)
    if "affect" not in data:
        raise ValueError(f"Unexpected response: {data!r}")
    return data, elapsed_ms


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------

def worker(
    work_queue: "queue.Queue[Optional[MemoryRow]]",
    result_queue: "queue.Queue[TagResult]",
    api_url: str,
) -> None:
    """Thread worker: pull from work_queue, call API, push TagResult."""
    while True:
        item = work_queue.get()
        if item is None:
            work_queue.task_done()
            break
        row = item
        try:
            data, elapsed_ms = call_affect_detect(api_url, row.text)
            result_queue.put(TagResult(
                memory_id=row.id,
                affect=data["affect"],
                dominant=data.get("dominant", ""),
                valence=data.get("valence", "neutral"),
                elapsed_ms=elapsed_ms,
                error=None,
            ))
        except Exception as exc:
            result_queue.put(TagResult(
                memory_id=row.id,
                affect=[],
                dominant="",
                valence="neutral",
                elapsed_ms=0.0,
                error=str(exc),
            ))
        finally:
            work_queue.task_done()


# ---------------------------------------------------------------------------
# Progress display
# ---------------------------------------------------------------------------

def format_eta(seconds: float) -> str:
    """Format seconds as 'Xh Ym Zs'."""
    if seconds < 0 or seconds != seconds:  # nan/inf guard
        return "?"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {sec}s"
    return f"{sec}s"


def print_progress(done: int, total: int, elapsed_ms_list: List[float]) -> None:
    if not total:
        return
    pct = done / total * 100
    avg_ms = sum(elapsed_ms_list) / len(elapsed_ms_list) if elapsed_ms_list else 0.0
    remaining = total - done
    eta_s = (remaining * avg_ms / 1000.0) if avg_ms > 0 else 0.0
    print(
        f"[{done}/{total}] {pct:.1f}% — avg {avg_ms:.0f}ms/item — ETA {format_eta(eta_s)}",
        flush=True,
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def positive_int(value: str) -> int:
    """argparse type that requires a strictly positive integer."""
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not an integer")
    if n <= 0:
        raise argparse.ArgumentTypeError(f"{value!r} must be > 0")
    return n


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--api-url",
        default=DEFAULT_API_URL,
        help=f"NIMA API base URL (default: {DEFAULT_API_URL})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count untagged memories and exit without writing anything",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Process at most N memories (default: all untagged)",
    )
    parser.add_argument(
        "--batch-size",
        type=positive_int,
        default=DEFAULT_BATCH_SIZE,
        metavar="N",
        help=f"Print progress every N items (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--concurrency",
        type=positive_int,
        default=DEFAULT_CONCURRENCY,
        metavar="N",
        help=f"Concurrent API requests (default: {DEFAULT_CONCURRENCY})",
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Override DB path (default: NIMA_DB_PATH from config)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    db_path = args.db_path or get_db_path()
    total_untagged = count_untagged(db_path)

    if args.dry_run:
        limit = args.limit or total_untagged
        to_process = min(total_untagged, limit)
        print(f"Dry run — untagged memories in scope: {total_untagged:,}")
        print(f"Would process: {to_process:,} (--limit {limit})")
        return 0

    limit = args.limit if args.limit is not None else total_untagged
    if limit == 0:
        print("Nothing to do — 0 untagged memories.")
        return 0

    rows = fetch_untagged(db_path, limit)
    total = len(rows)

    if total == 0:
        print("Nothing to do — no untagged memories found.")
        return 0

    print(f"Starting backfill: {total:,} memories to tag (concurrency={args.concurrency})")

    work_q: "queue.Queue[Optional[MemoryRow]]" = queue.Queue()
    result_q: "queue.Queue[TagResult]" = queue.Queue()

    # Enqueue all work
    for row in rows:
        work_q.put(row)
    # Poison pills for workers
    for _ in range(args.concurrency):
        work_q.put(None)

    # Start worker threads
    threads = []
    for _ in range(args.concurrency):
        t = threading.Thread(
            target=worker,
            args=(work_q, result_q, args.api_url),
            daemon=True,
        )
        t.start()
        threads.append(t)

    done = 0
    skipped = 0
    errors = 0
    elapsed_ms_list: List[float] = []
    batch_start = time.monotonic()

    while done + skipped + errors < total:
        try:
            result = result_q.get(timeout=60.0)
        except queue.Empty:
            print("WARNING: No response in 60s — workers may be stalled.", flush=True)
            continue

        if result.error:
            errors += 1
            logger.warning("memory_id=%d skipped: %s", result.memory_id, result.error)
        else:
            try:
                write_tag(db_path, result)
                done += 1
                elapsed_ms_list.append(result.elapsed_ms)
            except Exception as exc:
                errors += 1
                logger.warning("memory_id=%d write failed: %s", result.memory_id, exc)

        processed = done + skipped + errors
        if processed % args.batch_size == 0 or processed == total:
            print_progress(processed, total, elapsed_ms_list)

    # Wait for threads to finish cleanly
    for t in threads:
        t.join(timeout=5.0)

    total_time_s = time.monotonic() - batch_start
    print()
    print("=" * 50)
    print(f"Backfill complete in {format_eta(total_time_s)}")
    print(f"  Tagged:  {done:,}")
    print(f"  Skipped: {skipped:,}")
    print(f"  Errors:  {errors:,}")
    print(f"  Total:   {total:,}")
    print("=" * 50)

    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
