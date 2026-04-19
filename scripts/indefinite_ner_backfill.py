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
_ensure_log_dir = ensure_log_dir()

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(_ensure_log_dir / "indefinite_ner_backfill.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

import hashlib
import sqlite3
from datetime import datetime

from nima_core.cognition.knowledge_miner import KnowledgeMiner
from nima_core.storage.db_health import with_writer_lock, db_path_of, get_unified_conn
from nima_core.storage.unified_db import (
    upsert_entity,
    link_memory_to_entity,
    upsert_edge,
    log_extraction,
    mark_enriched,
)
from nima_core.cognition.ner_extractor import NERExtractor


def process_memories_batch(batch_size: int = 50, sleep_seconds: int = 5, lock_timeout: float = 60.0):
    """Process a batch of memories needing NER extraction.
    
    Args:
        batch_size: Number of memories to process in this batch
        sleep_seconds: Seconds to sleep between batches  
        lock_timeout: Seconds to wait for writer lock before failing
        
    Returns:
        Tuple of (stats dict, last_seen_id)
    """
    ner = NERExtractor()
    miner = KnowledgeMiner()
    
    stats = {
        "processed": 0,
        "failed": 0,
        "entities_found": 0,
        "relations_found": 0,
    }
    last_seen_id = None
    
    conn = get_unified_conn(Path(NIMA_DB_PATH))
    conn.execute("PRAGMA busy_timeout = 5000")
    
    # Find memories needing NER (no ner_status or ner_status != 'enriched')
    rows = conn.execute(
        """
        SELECT id, text, created_at 
        FROM memory_nodes 
        WHERE ner_status IS NULL OR ner_status != 'enriched'
        ORDER BY id
        LIMIT ?
        """,
        (batch_size,)
    ).fetchall()
    
    if not rows:
        logger.info("No memories need NER processing")
        conn.close()
        return stats, last_seen_id
        
    logger.info(f"Processing {len(rows)} memories...")
    
    for i, row in enumerate(rows):
        memory_id = row["id"]
        text = row["text"]
        last_seen_id = memory_id
        
        try:
            # Skip if text is too short
            if not text or len(text.strip()) < 10:
                logger.debug(f"  Memory {memory_id}: text too short, skipping")
                stats["processed"] += 1
                continue
                
            start_time = datetime.now()
            
            # Extract entities and relations using NER
            entities, relations = ner.extract(text)
            
            latency_ms = int((datetime.now() - start_time).total_seconds() * 1000)
            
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
            try:
                with with_writer_lock(db_path=db_path_of(conn)):
                    # Success path: persist all extracted data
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
                    
                    stats["processed"] += 1
                    stats["entities_found"] += len(entities)
                    stats["relations_found"] += len(relations)
                    
                    if (i + 1) % 10 == 0:
                        logger.info(f"  [{i+1}/{len(rows)}] Memory {memory_id}: {len(entities)} entities, {len(relations)} relations ({latency_ms}ms)")
            except Exception:
                conn.rollback()
                raise
                
        except Exception as e:
            stats["failed"] += 1
            logger.error(f"  Memory {memory_id} failed: {e}")
            try:
                with with_writer_lock(db_path=db_path_of(conn)):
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
    
    logger.info("=" * 60)
    logger.info("Indefinite NER Backfill Starting")
    logger.info(f"Batch size: {args.batch_size}")
    logger.info(f"Sleep between batches: {args.sleep}s")
    logger.info(f"Sleep when empty: {args.sleep_empty}s")
    logger.info("=" * 60)
    
    total_stats = {
        "processed": 0,
        "failed": 0,
        "entities_found": 0,
        "relations_found": 0,
        "batches": 0,
    }
    
    try:
        while True:
            stats, last_id = process_memories_batch(
                batch_size=args.batch_size,
                sleep_seconds=args.sleep,
                lock_timeout=args.lock_timeout
            )
            
            total_stats["processed"] += stats["processed"]
            total_stats["failed"] += stats["failed"]
            total_stats["entities_found"] += stats["entities_found"]
            total_stats["relations_found"] += stats["relations_found"]
            total_stats["batches"] += 1
            
            if stats["processed"] == 0:
                logger.info(f"No work found. Sleeping {args.sleep_empty}s...")
                time.sleep(args.sleep_empty)
            else:
                logger.info(
                    f"Batch complete: {stats['processed']} processed, "
                    f"{stats['failed']} failed, {stats['entities_found']} entities, "
                    f"{stats['relations_found']} relations"
                )
                if args.sleep > 0:
                    time.sleep(args.sleep)
                    
    except KeyboardInterrupt:
        logger.info("\nShutdown requested by user")
        logger.info(f"Final stats: {total_stats}")
        print("\nGoodbye!")
        sys.exit(0)


if __name__ == "__main__":
    main()
