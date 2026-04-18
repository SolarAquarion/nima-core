#!/usr/bin/env python3
"""
Simple NER Backfill - Process memories through NER and populate the graph.

Usage:
    NIMA_LLM_MODEL=gemini-3-pro-preview:latest python simple_ner_backfill.py [--limit N] [--offset N]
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("nima.simple_ner_backfill")


def run_backfill(limit: int = 10, offset: int = 0) -> dict:
    """Run NER backfill on memories."""
    import os
    from nima_core.cognition.ner_extractor import NERExtractor
    from nima_core.cognition.ontology import NIMA_ONTOLOGY
    from nima_core.storage import open_nima_db

    stats = {
        "processed": 0,
        "entities_found": 0,
        "relations_found": 0,
        "failed": 0,
    }

    # Initialize NER extractor with longer timeout via monkey patch
    logger.info(f"Initializing NER extractor with model: {NIMA_LLM_MODEL}")
    extractor = NERExtractor()

    # Hardened entry point — applies SAFETY_PRAGMAS (WAL, busy_timeout=5s,
    # foreign_keys=ON, mmap cleanup-on-close).
    conn = open_nima_db(NIMA_DB_PATH)
    # sqlite3.Row is bound to stdlib's C connection type and breaks on sqlean
    # connections. Use a dict factory that works with both backends.
    conn.row_factory = lambda cur, row: {col[0]: row[i] for i, col in enumerate(cur.description)}
    
    # Get memories that haven't been successfully processed yet
    rows = conn.execute(
        """
        SELECT id, text, who, timestamp
        FROM memory_nodes
        WHERE is_ghost = 0 AND text IS NOT NULL AND LENGTH(text) > 20
          AND (ner_status IS NULL OR ner_status = 'pending')
        ORDER BY id ASC
        LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ).fetchall()
    
    logger.info(f"Processing {len(rows)} memories...")
    
    for i, row in enumerate(rows):
        memory_id = row["id"]
        text = row["text"]
        who = row["who"] or "unknown"
        
        logger.info(f"[{i+1}/{len(rows)}] Memory {memory_id}: {len(text)} chars")
        
        try:
            start = time.perf_counter()
            result = extractor.extract(text, NIMA_ONTOLOGY)
            latency_ms = int((time.perf_counter() - start) * 1000)
            
            entities = result.get("entities", [])
            relations = result.get("relations", [])
            
            stats["processed"] += 1
            stats["entities_found"] += len(entities)
            stats["relations_found"] += len(relations)
            
            logger.info(f"  → {len(entities)} entities, {len(relations)} relations ({latency_ms}ms)")
            
            # Log first few entities for verification
            for e in entities[:3]:
                logger.info(f"    - {e.get('name')} ({e.get('type')})")
                
        except Exception as e:
            stats["failed"] += 1
            logger.error(f"  → FAILED: {e}")
    
    conn.close()
    return stats


def main():
    from nima_core.storage import writer_lock

    parser = argparse.ArgumentParser(description="Simple NER Backfill")
    parser.add_argument("--limit", "-l", type=int, default=10, help="Max memories to process")
    parser.add_argument("--offset", "-o", type=int, default=0, help="Offset for pagination")
    parser.add_argument("--lock-timeout", type=float, default=60.0,
                        help="Seconds to wait for the cross-process writer lock")
    args = parser.parse_args()

    with writer_lock(timeout=args.lock_timeout):
        return _run_main(args)


def _run_main(args):
    logger.info("=" * 60)
    logger.info("Simple NER Backfill")
    logger.info("=" * 60)
    logger.info(f"Model: {NIMA_LLM_MODEL}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info(f"Limit: {args.limit}, Offset: {args.offset}")
    logger.info("=" * 60)

    start_time = time.time()
    stats = run_backfill(limit=args.limit, offset=args.offset)
    elapsed = time.time() - start_time

    logger.info("=" * 60)
    logger.info("Backfill Complete")
    logger.info("=" * 60)
    logger.info(f"Processed: {stats['processed']}")
    logger.info(f"Entities:  {stats['entities_found']}")
    logger.info(f"Relations: {stats['relations_found']}")
    logger.info(f"Failed:    {stats['failed']}")
    logger.info(f"Time:      {elapsed:.1f}s")
    logger.info("=" * 60)

    return 0


if __name__ == "__main__":
    sys.exit(main())