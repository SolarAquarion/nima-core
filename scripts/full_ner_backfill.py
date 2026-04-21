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
            conn.execute("SAVEPOINT ner_backfill_memory")
            start = time.perf_counter()
            result = extractor.extract(text, NIMA_ONTOLOGY)
            latency_ms = int((time.perf_counter() - start) * 1000)

            entities = result.get("entities", [])
            relations = result.get("relations", [])

            # Persist extracted graph data
            text_hash = hashlib.md5(text.encode()).hexdigest()
            entity_id_map: dict = {}
            for ent in entities:
                ename = ent.get("name", "").strip()
                etype = ent.get("type", "Entity")
                if not ename:
                    continue
                eid, _ = upsert_entity(conn, ename, etype)
                entity_id_map[ename.lower()] = eid
                if not link_memory_to_entity(conn, memory_id, eid, role="subject"):
                    raise RuntimeError(
                        f"Failed to link memory {memory_id} to entity {eid}"
                    )

            for rel in relations:
                src = rel.get("source", "").strip().lower()
                tgt = rel.get("target", "").strip().lower()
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
            conn.execute("RELEASE SAVEPOINT ner_backfill_memory")
            conn.commit()

            stats["processed"] += 1
            stats["entities_found"] += len(entities)
            stats["relations_found"] += len(relations)

            if (i + 1) % 10 == 0:
                logger.info(f"  [{i+1}/{len(rows)}] Memory {memory_id}: {len(entities)} entities, {len(relations)} relations ({latency_ms}ms)")

        except Exception as e:
            conn.execute("ROLLBACK TO SAVEPOINT ner_backfill_memory")
            conn.execute("RELEASE SAVEPOINT ner_backfill_memory")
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

    logger.info(f"Target: {target_memories:,} of {total_memories:,} memories")

    processed = 0
    last_id = args.after_id

    while processed < target_memories:
        batch_size = min(args.batch_size, target_memories - processed)
        stats, last_id = run_backfill_batch(
            batch_size=batch_size,
            last_id=last_id,
        )
        processed += stats["processed"]
        logger.info(
            f"  → {stats['processed']:,} processed ({stats['entities_found']:,} entities, "
            f"{stats['relations_found']:,} relations); {stats['failed']:,} failed "
            f"(cumulative: {processed:,}/{target_memories:,})"
        )
        if stats["processed"] == 0:
            break

    logger.info(f"Backfill complete. Total: {processed:,} memories")


if __name__ == "__main__":
    main()
