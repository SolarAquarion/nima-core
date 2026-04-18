#!/usr/bin/env python3
"""
Full NER Backfill - Process all memories overnight.

Usage:
    NIMA_LLM_MODEL=qwen3-coder:480b-cloud python full_ner_backfill.py [--batch-size N] [--offset N]
"""

import argparse
import logging
import sys
import time
from pathlib import Path

# Add nima-core to path
nima_core_path = Path(__file__).parent.parent
if nima_core_path.exists():
    sys.path.insert(0, str(nima_core_path))

from nima_core.config import (
    NIMA_DB_PATH,
    NIMA_LLM_MODEL,
)

def ensure_log_dir():
    log_dir = Path.home() / ".nima" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


# Create log directory before FileHandler is constructed
ensure_log_dir()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(Path.home() / ".nima" / "logs" / "ner_backfill.log"),
    ],
)
logger = logging.getLogger("nima.full_ner_backfill")


def get_total_memories() -> int:
    from nima_core.storage import open_nima_db
    conn = open_nima_db(NIMA_DB_PATH, readonly=True)
    count = conn.execute(
        """SELECT COUNT(*) FROM memory_nodes
           WHERE is_ghost = 0 AND text IS NOT NULL AND LENGTH(text) > 20
             AND (ner_status IS NULL OR ner_status = 'pending')"""
    ).fetchone()[0]
    conn.close()
    return count


def run_backfill_batch(batch_size: int = 100, last_id: int = 0) -> tuple:
    """Run NER backfill on a batch of memories using cursor-based pagination.

    Returns (stats dict, last_seen_id). Pass last_seen_id as last_id on the
    next call. Returns last_id unchanged when no eligible rows remain.
    """
    import hashlib
    from nima_core.cognition.ner_extractor import NERExtractor
    from nima_core.cognition.ontology import NIMA_ONTOLOGY
    from nima_core.storage import open_nima_db
    from nima_core.storage.unified_db import (
        upsert_entity, upsert_edge, link_memory_to_entity,
        log_extraction, mark_enriched,
    )

    stats = {
        "processed": 0,
        "entities_found": 0,
        "relations_found": 0,
        "failed": 0,
    }

    extractor = NERExtractor()
    conn = open_nima_db(NIMA_DB_PATH)
    # sqlite3.Row is bound to stdlib's C connection type and breaks on sqlean
    # connections. Use a dict factory that works with both backends.
    conn.row_factory = lambda cur, row: {col[0]: row[i] for i, col in enumerate(cur.description)}

    rows = conn.execute(
        """
        SELECT id, text, who, timestamp
        FROM memory_nodes
        WHERE id > ?
          AND is_ghost = 0 AND text IS NOT NULL AND LENGTH(text) > 20
          AND (ner_status IS NULL OR ner_status = 'pending')
        ORDER BY id ASC
        LIMIT ?
        """,
        (last_id, batch_size),
    ).fetchall()

    if not rows:
        conn.close()
        return stats, last_id

    logger.info(f"Processing batch of {len(rows)} memories (after id: {last_id})...")
    last_seen_id = last_id

    for i, row in enumerate(rows):
        memory_id = row["id"]
        text = row["text"]
        last_seen_id = memory_id

        try:
            start = time.perf_counter()
            result = extractor.extract(text, NIMA_ONTOLOGY)
            latency_ms = int((time.perf_counter() - start) * 1000)

            entities = result.get("entities", [])
            relations = result.get("relations", [])

            # Persist extracted graph data
            text_hash = hashlib.md5(text.encode()).hexdigest()
            entity_id_map: dict = {}
            with conn:
                for ent in entities:
                    ename = ent.get("name", "")
                    etype = ent.get("type", "Entity")
                    if not ename:
                        continue
                    eid, _ = upsert_entity(conn, ename, etype)
                    entity_id_map[ename.lower()] = eid
                    link_memory_to_entity(conn, memory_id, eid, role="subject")

                for rel in relations:
                    src = rel.get("source", "").lower()
                    tgt = rel.get("target", "").lower()
                    rtype = rel.get("type", "RELATED_TO")
                    src_id = entity_id_map.get(src)
                    tgt_id = entity_id_map.get(tgt)
                    if src_id and tgt_id:
                        upsert_edge(conn, src_id, tgt_id, rtype)

                log_extraction(
                    conn, memory_id, text_hash,
                    entities_found=len(entities),
                    relations_found=len(relations),
                    model_used=NIMA_LLM_MODEL or "unknown",
                    latency_ms=latency_ms,
                    status="success",
                )
                conn.execute(
                    "UPDATE memory_nodes SET ner_status = 'success' WHERE id = ?",
                    (memory_id,),
                )
                mark_enriched(conn, memory_id)

            stats["processed"] += 1
            stats["entities_found"] += len(entities)
            stats["relations_found"] += len(relations)

            if (i + 1) % 10 == 0:
                logger.info(f"  [{i+1}/{len(rows)}] Memory {memory_id}: {len(entities)} entities, {len(relations)} relations ({latency_ms}ms)")

        except Exception as e:
            stats["failed"] += 1
            logger.error(f"  Memory {memory_id} failed: {e}")
            try:
                conn.execute(
                    "UPDATE memory_nodes SET ner_status = 'error' WHERE id = ?",
                    (memory_id,),
                )
                conn.commit()
            except Exception:
                pass

    conn.close()
    return stats, last_seen_id


def main():
    from nima_core.storage import writer_lock

    parser = argparse.ArgumentParser(description="Full NER Backfill")
    parser.add_argument("--batch-size", "-b", type=int, default=100, help="Batch size")
    parser.add_argument("--after-id", type=int, default=0, help="Start after this memory ID (cursor)")
    parser.add_argument("--limit", "-l", type=int, default=None, help="Max total memories to process")
    parser.add_argument(
        "--lock-timeout",
        type=float,
        default=60.0,
        help="Seconds to wait for the cross-process writer lock before bailing",
    )
    args = parser.parse_args()

    # Serialize against other batch writers. The API takes no cross-process
    # lock, so this only queues us behind other backfills/ops — not behind
    # live /memorize traffic. A clear TimeoutError names the conflicting
    # PID when the operator needs to intervene.
    with writer_lock(timeout=args.lock_timeout):
        _run_main(args)


def _run_main(args):
    total_memories = get_total_memories()
    target_memories = min(args.limit or total_memories, total_memories)

    logger.info("=" * 70)
    logger.info("FULL NER BACKFILL - OVERNIGHT BATCH")
    logger.info("=" * 70)
    logger.info(f"Model: {NIMA_LLM_MODEL}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info(f"Eligible memories (pending/null): {total_memories}")
    logger.info(f"Target: {target_memories}")
    logger.info(f"Batch size: {args.batch_size}")
    logger.info(f"Starting after id: {args.after_id}")
    logger.info("=" * 70)

    total_stats = {
        "processed": 0,
        "entities_found": 0,
        "relations_found": 0,
        "failed": 0,
    }

    start_time = time.time()
    batch_num = 0
    last_id = args.after_id

    while True:
        if args.limit and total_stats["processed"] >= target_memories:
            break

        batch_num += 1
        logger.info(f"\n--- Batch {batch_num} (after id: {last_id}) ---")

        batch_start = time.time()
        stats, last_id = run_backfill_batch(batch_size=args.batch_size, last_id=last_id)
        batch_elapsed = time.time() - batch_start

        if stats["processed"] == 0:
            break  # no more eligible memories

        # Accumulate stats
        for key in total_stats:
            total_stats[key] += stats[key]

        # Progress report
        elapsed = time.time() - start_time
        avg_time_per_mem = elapsed / max(total_stats["processed"], 1)
        eta_seconds = avg_time_per_mem * max(target_memories - total_stats["processed"], 0)

        logger.info(f"Batch {batch_num} complete: {stats['processed']} processed, {stats['entities_found']} entities, {stats['relations_found']} relations ({batch_elapsed:.1f}s)")
        logger.info(f"Total: {total_stats['processed']}/{target_memories} | ETA: {eta_seconds/3600:.1f} hours")

        # Small delay between batches to avoid overwhelming the system
        time.sleep(2)
    
    total_elapsed = time.time() - start_time
    
    logger.info("\n" + "=" * 70)
    logger.info("FULL BACKFILL COMPLETE")
    logger.info("=" * 70)
    logger.info(f"Total memories: {total_stats['processed']}")
    logger.info(f"Total entities: {total_stats['entities_found']}")
    logger.info(f"Total relations: {total_stats['relations_found']}")
    logger.info(f"Failed: {total_stats['failed']}")
    logger.info(f"Total time: {total_elapsed/3600:.2f} hours")
    logger.info(f"Avg speed: {total_stats['processed']/total_elapsed*60:.1f} memories/minute")
    logger.info("=" * 70)

    return 0


if __name__ == "__main__":
    sys.exit(main())