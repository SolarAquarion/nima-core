#!/usr/bin/env python3
"""
Indefinite NER Backfill - Run all night long.

Processes memories in batches, sleeps briefly, then continues.
Will keep running until manually stopped, processing any new
memories that arrive overnight.

Usage:
    NIMA_LLM_MODEL=qwen3-coder:480b-cloud python indefinite_ner_backfill.py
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
        logging.FileHandler(Path.home() / ".nima" / "logs" / "ner_backfill_indefinite.log"),
    ],
)
logger = logging.getLogger("nima.indefinite_ner_backfill")


def get_pending_count() -> int:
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
    from nima_core.storage import open_nima_db, fetch_as_dicts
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

    rows = fetch_as_dicts(
        conn,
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
    )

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

            # Persist extracted graph data. Use sha256 prefix to match
            # incremental_enrichment / consolidator / ner_backfill — diverging
            # hash algorithms cause duplicate ner_extraction_log rows.
            text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]
            entity_id_map: dict = {}
            entities_added = 0
            relations_added = 0
            # Wrap the whole per-memory persist bundle in a single writer
            # lock — entity upserts + link + edge + log_extraction +
            # ner_status update + mark_enriched + commit are all one
            # logical unit. RLock means the helpers' own `_writer` wraps
            # re-enter cheaply.
            from nima_core.storage.db_health import with_writer_lock, db_path_of
            try:
              with with_writer_lock(db_path=db_path_of(conn)):
                for ent in entities:
                    ename = ent.get("name", "")
                    etype = ent.get("type", "Entity")
                    if not ename:
                        continue
                    eid, _ = upsert_entity(conn, ename, etype)
                    entity_id_map[ename.lower()] = eid
                    # role=etype.lower() matches the canonical pipeline in
                    # consolidator.py / incremental_enrichment.py so downstream
                    # retrieval sees consistent role labels.
                    if link_memory_to_entity(conn, memory_id, eid, role=etype.lower()):
                        entities_added += 1

                for rel in relations:
                    src = rel.get("source", "").lower()
                    tgt = rel.get("target", "").lower()
                    rtype = rel.get("type", "RELATED_TO")
                    src_id = entity_id_map.get(src)
                    tgt_id = entity_id_map.get(tgt)
                    if src_id and tgt_id:
                        upsert_edge(conn, src_id, tgt_id, rtype)
                        relations_added += 1

                log_extraction(
                    conn, memory_id, text_hash,
                    entities_found=len(entities),
                    relations_found=len(relations),
                    model_used=NIMA_LLM_MODEL or "unknown",
                    latency_ms=latency_ms,
                    status="success",
                    entities_added=entities_added,
                    relations_added=relations_added,
                )
                # ner_status='enriched' (not 'success'): the enrichment worker
                # in server.py scans ner_status != 'enriched' to decide what
                # needs NER. Anything else re-fires the pipeline needlessly.
                conn.execute(
                    "UPDATE memory_nodes SET ner_status = 'enriched' WHERE id = ?",
                    (memory_id,),
                )
                mark_enriched(conn, memory_id)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

            stats["processed"] += 1
            stats["entities_found"] += len(entities)
            stats["relations_found"] += len(relations)

            if (i + 1) % 10 == 0:
                logger.info(f"  [{i+1}/{len(rows)}] Memory {memory_id}: {len(entities)} entities, {len(relations)} relations ({latency_ms}ms)")

        except Exception as e:
            stats["failed"] += 1
            logger.error(f"  Memory {memory_id} failed: {e}")
            try:
                # Mirror the success-path audit: record the failure in
                # ner_extraction_log so overnight diagnostics see it too.
                _err_hash = hashlib.sha256(text.encode()).hexdigest()[:16]
                log_extraction(
                    conn,
                    memory_id,
                    _err_hash,
                    entities_found=0,
                    relations_found=0,
                    model_used=NIMA_LLM_MODEL or "unknown",
                    latency_ms=0,
                    status="error",
                    error=str(e)[:500],
                    entities_added=0,
                    relations_added=0,
                )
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
    parser = argparse.ArgumentParser(description="Indefinite NER Backfill - Run all night")
    parser.add_argument("--batch-size", "-b", type=int, default=50, help="Batch size")
    parser.add_argument("--sleep", "-s", type=int, default=30, help="Seconds to sleep between batches")
    parser.add_argument("--sleep-empty", type=int, default=300, help="Seconds to sleep when no work found")
    parser.add_argument(
        "--lock-timeout",
        type=float,
        default=60.0,
        help="Seconds to wait for the cross-process writer lock before bailing",
    )
    args = parser.parse_args()

    _run_indefinite(args)


def _run_indefinite(args):
    from nima_core.storage import writer_lock

    logger.info("=" * 70)
    logger.info("INDEFINITE NER BACKFILL - ALL NIGHT MODE")
    logger.info("=" * 70)
    logger.info(f"Model: {NIMA_LLM_MODEL}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info(f"Batch size: {args.batch_size}")
    logger.info(f"Sleep between batches: {args.sleep}s")
    logger.info(f"Sleep when empty: {args.sleep_empty}s")
    logger.info("Press Ctrl+C to stop")
    logger.info("=" * 70)

    total_stats = {
        "processed": 0,
        "entities_found": 0,
        "relations_found": 0,
        "failed": 0,
        "batches": 0,
    }

    start_time = time.time()
    last_id = 0
    empty_cycles = 0

    try:
        while True:
            # Poll pending WITHOUT the writer lock so migrations and other
            # batch jobs aren't starved during our idle cycles.
            pending = get_pending_count()

            if pending == 0:
                empty_cycles += 1
                sleep_time = args.sleep_empty
                logger.info(f"\n🌙 No pending memories. Sleep cycle #{empty_cycles}. Sleeping {sleep_time}s...")
                time.sleep(sleep_time)
                continue

            # Reset empty counter when we find work
            empty_cycles = 0

            total_stats["batches"] += 1
            batch_num = total_stats["batches"]
            logger.info(f"\n🌙 {'='*70}")
            logger.info(f"🌙 Batch #{batch_num} | Pending: {pending} | Last ID: {last_id}")
            logger.info(f"🌙 {'='*70}")

            batch_start = time.time()
            # Hold writer_lock ONLY for the batch itself. Releasing it before
            # the inter-batch sleep lets migrations acquire the lock while we wait.
            with writer_lock(timeout=args.lock_timeout):
                stats, last_id = run_backfill_batch(batch_size=args.batch_size, last_id=last_id)
            batch_elapsed = time.time() - batch_start

            # Accumulate stats
            for key in ["processed", "entities_found", "relations_found", "failed"]:
                total_stats[key] += stats[key]

            if stats["processed"] == 0:
                # No progress - reset cursor to catch any new low-ID memories
                last_id = 0
                logger.info(f"No progress, resetting cursor to 0")
                time.sleep(args.sleep_empty)
                continue

            # Progress report
            elapsed = time.time() - start_time
            avg_time_per_mem = elapsed / max(total_stats["processed"], 1)
            
            logger.info(f"✅ Batch #{batch_num} complete: {stats['processed']} processed, {stats['entities_found']} entities, {stats['relations_found']} relations ({batch_elapsed:.1f}s)")
            logger.info(f"📊 Total: {total_stats['processed']} memories | {total_stats['entities_found']} entities | {total_stats['relations_found']} relations | Runtime: {elapsed/3600:.2f}h")
            
            # Sleep between batches to let system breathe
            logger.info(f"😴 Sleeping {args.sleep}s before next batch...")
            time.sleep(args.sleep)
    
    except KeyboardInterrupt:
        logger.info("\n🛑 Interrupted by user")
    
    total_elapsed = time.time() - start_time
    
    logger.info("\n" + "=" * 70)
    logger.info("INDEFINITE BACKFILL STOPPED")
    logger.info("=" * 70)
    logger.info(f"Total batches: {total_stats['batches']}")
    logger.info(f"Total memories: {total_stats['processed']}")
    logger.info(f"Total entities: {total_stats['entities_found']}")
    logger.info(f"Total relations: {total_stats['relations_found']}")
    logger.info(f"Failed: {total_stats['failed']}")
    logger.info(f"Total runtime: {total_elapsed/3600:.2f} hours")
    logger.info(f"Avg speed: {total_stats['processed']/total_elapsed*60:.1f} memories/minute")
    logger.info("=" * 70)

    return 0


if __name__ == "__main__":
    sys.exit(main())
