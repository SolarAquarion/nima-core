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
    import sqlite3
    conn = sqlite3.connect(str(NIMA_DB_PATH))
    count = conn.execute(
        "SELECT COUNT(*) FROM memory_nodes WHERE is_ghost = 0 AND text IS NOT NULL AND LENGTH(text) > 20"
    ).fetchone()[0]
    conn.close()
    return count


def run_backfill_batch(batch_size: int = 100, offset: int = 0) -> dict:
    """Run NER backfill on a batch of memories."""
    import hashlib
    import sqlite3
    from nima_core.cognition.ner_extractor import NERExtractor
    from nima_core.cognition.ontology import NIMA_ONTOLOGY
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
    conn = sqlite3.connect(str(NIMA_DB_PATH))
    conn.row_factory = sqlite3.Row
    
    rows = conn.execute(
        """
        SELECT id, text, who, timestamp 
        FROM memory_nodes 
        WHERE is_ghost = 0 AND text IS NOT NULL AND LENGTH(text) > 20
        ORDER BY timestamp DESC
        LIMIT ? OFFSET ?
        """,
        (batch_size, offset),
    ).fetchall()
    
    if not rows:
        conn.close()
        return stats
    
    logger.info(f"Processing batch of {len(rows)} memories (offset: {offset})...")
    
    for i, row in enumerate(rows):
        memory_id = row["id"]
        text = row["text"]
        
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
                mark_enriched(conn, memory_id)

            stats["processed"] += 1
            stats["entities_found"] += len(entities)
            stats["relations_found"] += len(relations)

            if (i + 1) % 10 == 0:
                logger.info(f"  [{i+1}/{len(rows)}] Memory {memory_id}: {len(entities)} entities, {len(relations)} relations ({latency_ms}ms)")

        except Exception as e:
            stats["failed"] += 1
            logger.error(f"  Memory {memory_id} failed: {e}")
    
    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Full NER Backfill")
    parser.add_argument("--batch-size", "-b", type=int, default=100, help="Batch size")
    parser.add_argument("--offset", "-o", type=int, default=0, help="Starting offset")
    parser.add_argument("--limit", "-l", type=int, default=None, help="Max total memories")
    args = parser.parse_args()

    total_memories = get_total_memories()
    target_memories = min(args.limit or total_memories, total_memories)
    
    logger.info("=" * 70)
    logger.info("FULL NER BACKFILL - OVERNIGHT BATCH")
    logger.info("=" * 70)
    logger.info(f"Model: {NIMA_LLM_MODEL}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info(f"Total memories: {total_memories}")
    logger.info(f"Target: {target_memories}")
    logger.info(f"Batch size: {args.batch_size}")
    logger.info(f"Starting offset: {args.offset}")
    logger.info("=" * 70)

    total_stats = {
        "processed": 0,
        "entities_found": 0,
        "relations_found": 0,
        "failed": 0,
    }
    
    start_time = time.time()
    batch_num = 0
    current_offset = args.offset
    
    while current_offset < target_memories:
        batch_num += 1
        remaining = target_memories - current_offset
        batch_size = min(args.batch_size, remaining)
        
        logger.info(f"\n--- Batch {batch_num} (offset: {current_offset}, size: {batch_size}) ---")
        
        batch_start = time.time()
        stats = run_backfill_batch(batch_size=batch_size, offset=current_offset)
        batch_elapsed = time.time() - batch_start
        
        # Accumulate stats
        for key in total_stats:
            total_stats[key] += stats[key]
        
        # Progress report
        elapsed = time.time() - start_time
        progress = (current_offset + stats["processed"]) / target_memories * 100
        avg_time_per_mem = elapsed / max(total_stats["processed"], 1)
        eta_seconds = avg_time_per_mem * (target_memories - current_offset - stats["processed"])
        
        logger.info(f"Batch {batch_num} complete: {stats['processed']} processed, {stats['entities_found']} entities, {stats['relations_found']} relations ({batch_elapsed:.1f}s)")
        logger.info(f"Progress: {progress:.1f}% | Total: {total_stats['processed']} memories | ETA: {eta_seconds/3600:.1f} hours")
        
        current_offset += batch_size
        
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