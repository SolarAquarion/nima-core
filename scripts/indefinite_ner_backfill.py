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


def run_backfill_batch(
    batch_size: int = 100,
    last_id: int = 0,
    min_confidence: float = 0.7,
    max_entities: int = 10,
) -> tuple:
    """Run NER backfill on a batch of memories using cursor-based pagination.

    LLM inference runs WITHOUT the cross-process writer lock; the lock is
    acquired only for the DB-write phase. This drops average lock-hold time
    from ~100s (50 sequential LLM calls) to ~1-2s (batch DB commit).

    Returns (stats dict, last_seen_id).
    """
    import hashlib
    from nima_core.cognition.ner_extractor import NERExtractor
    from nima_core.cognition.ontology import NIMA_ONTOLOGY
    from nima_core.storage import open_nima_db, fetch_as_dicts
    from nima_core.storage.unified_db import (
        upsert_entity, upsert_edge, link_memory_to_entity,
        log_extraction, mark_enriched,
    )
    from nima_core.storage.db_health import with_writer_lock, db_path_of

    stats = {
        "processed": 0,
        "entities_found": 0,
        "relations_found": 0,
        "failed": 0,
    }

    extractor = NERExtractor(max_entities=max_entities, min_confidence=min_confidence)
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

    logger.info(f"Processing batch of {len(rows)} memories (after id: {last_id}, conf>={min_confidence}, cap={max_entities})...")
    last_seen_id = last_id

    # ── Phase 1: LLM inference (no lock held) ──────────────────────────────
    llm_results: list[dict] = []
    for i, row in enumerate(rows):
        memory_id = row["id"]
        text = row["text"]
        last_seen_id = memory_id
        try:
            start = time.perf_counter()
            result = extractor.extract(text, NIMA_ONTOLOGY)
            latency_ms = int((time.perf_counter() - start) * 1000)
            llm_results.append({
                "row": row,
                "result": result,
                "latency_ms": latency_ms,
                "error": None,
            })
            if (i + 1) % 10 == 0:
                logger.info(
                    f"  [{i+1}/{len(rows)}] Memory {memory_id}: "
                    f"{len(result.get('entities',[]))} entities, "
                    f"{len(result.get('relations',[]))} relations ({latency_ms}ms)"
                )
        except Exception as e:
            logger.error(f"  LLM failed for memory {memory_id}: {e}")
            llm_results.append({"row": row, "result": None, "latency_ms": 0, "error": str(e)})

    # ── Phase 2: DB writes (lock held only for this phase) ─────────────────
    try:
        with with_writer_lock(db_path=db_path_of(conn)):
            for item in llm_results:
                row = item["row"]
                memory_id = row["id"]
                text = row["text"]
                text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]

                if item["error"] or item["result"] is None:
                    try:
                        log_extraction(
                            conn, memory_id, text_hash,
                            entities_found=0, relations_found=0,
                            model_used=NIMA_LLM_MODEL or "unknown",
                            latency_ms=0, status="error",
                            error=(item["error"] or "unknown")[:500],
                            entities_added=0, relations_added=0,
                        )
                        conn.execute(
                            "UPDATE memory_nodes SET ner_status = 'error' WHERE id = ?",
                            (memory_id,),
                        )
                        stats["failed"] += 1
                    except Exception as exc:
                        # Wire Issue 19: log exceptions instead of silent pass —
                        # swallowed errors make DB write failures invisible.
                        logger.error(
                            "[indefinite_ner_backfill] failed to persist NER result for memory %s: %s",
                            memory_id, exc,
                        )
                    continue

                entities = item["result"].get("entities", [])
                relations = item["result"].get("relations", [])
                latency_ms = item["latency_ms"]
                entity_id_map: dict = {}
                entities_added = 0
                relations_added = 0

                try:
                    for ent in entities:
                        ename = ent.get("name", "")
                        etype = ent.get("type", "Entity")
                        if not ename:
                            continue
                        eid, _ = upsert_entity(conn, ename, etype)
                        entity_id_map[ename.lower()] = eid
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
                    conn.execute(
                        "UPDATE memory_nodes SET ner_status = 'enriched' WHERE id = ?",
                        (memory_id,),
                    )
                    mark_enriched(conn, memory_id)

                    stats["processed"] += 1
                    stats["entities_found"] += len(entities)
                    stats["relations_found"] += len(relations)
                except Exception as e:
                    logger.error(f"  DB write failed for memory {memory_id}: {e}")
                    stats["failed"] += 1

            conn.commit()
    except Exception as e:
        logger.error(f"Batch DB write failed: {e}")
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        conn.close()

    return stats, last_seen_id


def main():
    parser = argparse.ArgumentParser(description="Indefinite NER Backfill - Run all night")
    parser.add_argument("--batch-size", "-b", type=int, default=50, help="Batch size")
    parser.add_argument("--sleep", "-s", type=int, default=5, help="Seconds to sleep between batches")
    parser.add_argument("--sleep-empty", type=int, default=300, help="Seconds to sleep when no work found")
    parser.add_argument(
        "--lock-timeout",
        type=float,
        default=60.0,
        help="Seconds to wait for the cross-process writer lock before bailing",
    )
    parser.add_argument(
        "--min-confidence",
        type=float,
        default=0.7,
        help="Minimum confidence score to keep an entity/relation (0.0-1.0)",
    )
    parser.add_argument(
        "--max-entities",
        type=int,
        default=10,
        help="Maximum entities to extract per memory",
    )
    args = parser.parse_args()

    _run_indefinite(args)


def _run_indefinite(args):
    logger.info("=" * 70)
    logger.info("INDEFINITE NER BACKFILL - ALL NIGHT MODE")
    logger.info("=" * 70)
    logger.info(f"Model: {NIMA_LLM_MODEL}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info(f"Batch size: {args.batch_size}")
    logger.info(f"Min confidence: {args.min_confidence}")
    logger.info(f"Max entities/memory: {args.max_entities}")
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
            # LLM inference is now outside the cross-process writer lock;
            # run_backfill_batch acquires it only for the DB-write phase.
            stats, last_id = run_backfill_batch(
                batch_size=args.batch_size,
                last_id=last_id,
                min_confidence=args.min_confidence,
                max_entities=args.max_entities,
            )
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
