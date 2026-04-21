#!/usr/bin/env python3
"""
Parallel NER Backfill — Thread-based LLM extraction + serial DB write.

Uses ThreadPoolExecutor (not ProcessPoolExecutor) — Python 3.14 spawn default
breaks multiprocessing with top-level functions. Threads work fine for I/O-bound
LLM calls (urllib releases GIL).

Architecture:
  1. Read batch of pending memories (no lock)
  2. Extract in parallel via ThreadPoolExecutor (LLM I/O, no GIL)
  3. Serial DB write under cross-process writer lock (fast, ~ms per mem)
  4. No sleep between batches — pipeline continuously

Usage:
    NIMA_LLM_MODEL=qwen3-coder:480b-cloud python scripts/parallel_ner_backfill.py
"""
import argparse
import hashlib
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Tuple, Dict, Any, Optional

# ── Resolve nima_core on path ─────────────────────────────────────────────────
_SCRIPTS_DIR = Path(__file__).parent
_REPO_ROOT = _SCRIPTS_DIR.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from nima_core.config import NIMA_DB_PATH, NIMA_LLM_MODEL
from nima_core.cognition.ontology import NIMA_ONTOLOGY

# ── Logging ────────────────────────────────────────────────────────────────────
_log_dir = Path.home() / ".nima" / "logs"
_log_dir.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(_log_dir / "ner_backfill_parallel.log"),
    ],
)
logger = logging.getLogger("nima.parallel_ner_backfill")


# ── Per-thread extraction (runs in thread, shares memory with main process) ───
def _extract_one(args: Tuple[int, str, Optional[str]]) -> Dict[str, Any]:
    """Extract entities+relations for one memory. Runs in thread pool."""
    memory_id, text, model = args
    try:
        from nima_core.cognition.ner_extractor import NERExtractor
        extractor = NERExtractor()
        result = extractor.extract(text, NIMA_ONTOLOGY, model=model)
        return {
            "memory_id": memory_id,
            "text": text,
            "entities": result.get("entities", []),
            "relations": result.get("relations", []),
            "error": None,
        }
    except Exception as e:
        return {
            "memory_id": memory_id,
            "text": text,
            "entities": [],
            "relations": [],
            "error": str(e)[:200],
        }


# ── Serial persist under writer lock ──────────────────────────────────────────
def _persist_one(conn, result: Dict, model: str) -> Dict[str, int]:
    from nima_core.storage.unified_db import (
        upsert_entity, upsert_edge, link_memory_to_entity,
        log_extraction, mark_enriched,
    )
    memory_id = result["memory_id"]
    text = result["text"]
    entities = result["entities"]
    relations = result["relations"]
    error = result["error"]

    text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]
    stats = {"processed": 0, "entities_added": 0, "relations_added": 0}

    entity_id_map = {}
    for ent in entities:
        ename = ent.get("name", "")
        etype = ent.get("type", "Entity")
        if not ename:
            continue
        eid, _ = upsert_entity(conn, ename, etype)
        entity_id_map[ename.lower()] = eid
        if link_memory_to_entity(conn, memory_id, eid, role=etype.lower()):
            stats["entities_added"] += 1

    for rel in relations:
        src = rel.get("source", "").lower()
        tgt = rel.get("target", "").lower()
        rtype = rel.get("type", "RELATED_TO")
        src_id = entity_id_map.get(src)
        tgt_id = entity_id_map.get(tgt)
        if src_id and tgt_id:
            upsert_edge(conn, src_id, tgt_id, rtype)
            stats["relations_added"] += 1

    status = "error" if error else "success"
    log_extraction(
        conn, memory_id, text_hash,
        entities_found=len(entities),
        relations_found=len(relations),
        model_used=model,
        latency_ms=0,
        status=status,
        entities_added=stats["entities_added"],
        relations_added=stats["relations_added"],
        error=str(error)[:500] if error else None,
    )
    conn.execute(
        "UPDATE memory_nodes SET ner_status = ? WHERE id = ?",
        ("enriched" if not error else "error", memory_id),
    )
    if not error:
        mark_enriched(conn, memory_id)
    conn.commit()
    stats["processed"] = 1
    return stats


# ── Batch pipeline ─────────────────────────────────────────────────────────────
_WORKERS = int(os.environ.get("NER_BACKFILL_WORKERS", os.cpu_count() or 8))


def _process_batch(batch: List[Dict], model: str, lock_timeout: float = 60.0) -> Dict[str, int]:
    """
    Pipeline:
      1. Extract in parallel (ThreadPoolExecutor — no GIL on I/O)
      2. Persist serially under writer lock (fast transaction)
    """
    from nima_core.storage import open_nima_db
    from nima_core.storage.db_health import with_writer_lock, db_path_of

    total = {"processed": 0, "entities_added": 0, "relations_added": 0, "failed": 0}

    # ── Phase 1: Parallel LLM extraction (no lock) ─────────────────────────────
    t0 = time.time()
    extraction_args = [(row["id"], row["text"], model) for row in batch]

    # Wire Issue 21: build id→text lookup so error fallbacks have the text key
    id_to_text = {row["id"]: row["text"] for row in batch}

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        futures = {pool.submit(_extract_one, arg): arg[0] for arg in extraction_args}
        results = []
        for future in as_completed(futures):
            mem_id = futures[future]
            try:
                results.append(future.result())
            except Exception as e:
                results.append({
                    "memory_id": mem_id,
                    "text": id_to_text.get(mem_id, ""),  # avoid KeyError in _persist_one
                    "entities": [],
                    "relations": [],
                    "error": str(e)[:200],
                })

    extract_s = time.time() - t0

    # ── Phase 2: Serial DB write under lock ───────────────────────────────────
    t1 = time.time()
    conn = open_nima_db(NIMA_DB_PATH)
    try:
        with with_writer_lock(db_path=db_path_of(conn), timeout=lock_timeout):
            for result in results:
                if result["error"]:
                    total["failed"] += 1
                    try:
                        _persist_one(conn, result, model)
                    except Exception as e:
                        logger.error(f"_persist_one failed for memory {result.get('memory_id')}: {e}", exc_info=True)
                else:
                    try:
                        s = _persist_one(conn, result, model)
                        total["processed"] += s.get("processed", 0)
                        total["entities_added"] += s.get("entities_added", 0)
                        total["relations_added"] += s.get("relations_added", 0)
                    except Exception as e:
                        logger.error(f"_persist_one failed for memory {result.get('memory_id')}: {e}", exc_info=True)
                        total["failed"] += 1
    finally:
        conn.close()
    persist_s = time.time() - t1

    logger.info(
        f"  {len(batch)} mems | "
        f"extract {extract_s:.1f}s | "
        f"persist {persist_s:.1f}s | "
        f"+{total['entities_added']} ents / +{total['relations_added']} rels | "
        f"failed={total['failed']}"
    )
    return total


# ── Main loop ─────────────────────────────────────────────────────────────────
def run(args):
    from nima_core.storage import open_nima_db

    model = NIMA_LLM_MODEL or "qwen3-coder:480b-cloud"
    lock_timeout = getattr(args, "lock_timeout", 60.0)
    logger.info("=" * 70)
    logger.info("PARALLEL NER BACKFILL (ThreadPool)")
    logger.info("=" * 70)
    logger.info(f"Model: {model}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info(f"Workers: {_WORKERS}")
    logger.info(f"Batch size: {args.batch_size}")
    logger.info(f"Lock timeout: {lock_timeout}s")
    logger.info("=" * 70)

    totals = {"processed": 0, "entities_added": 0, "relations_added": 0, "failed": 0}
    start = time.time()
    last_id = 0

    while True:
        conn = open_nima_db(NIMA_DB_PATH, readonly=True)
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
            (last_id, args.batch_size),
        ).fetchall()
        conn.close()

        if not rows:
            logger.info("All pending memories processed.")
            break

        batch = [{"id": r[0], "text": r[1], "who": r[2], "timestamp": r[3]} for r in rows]
        last_id = batch[-1]["id"]

        batch_stats = _process_batch(batch, model, lock_timeout=lock_timeout)
        for k in totals:
            totals[k] += batch_stats[k]

        elapsed = time.time() - start
        rate = totals["processed"] / max(elapsed, 1) * 60
        logger.info(
            f"  → Running total: {totals['processed']} processed | "
            f"+{totals['entities_added']} ents | +{totals['relations_added']} rels | "
            f"failed={totals['failed']} | {rate:.1f} mems/min | {elapsed/60:.1f}min"
        )

    logger.info("=" * 70)
    logger.info(f"DONE — {totals['processed']} mems | +{totals['entities_added']} ents | +{totals['relations_added']} rels | failed={totals['failed']}")
    logger.info(f"Runtime: {(time.time()-start)/3600:.2f}h")
    logger.info("=" * 70)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-size", "-b", type=int, default=200)
    parser.add_argument("--lock-timeout", type=float, default=60.0)
    run(parser.parse_args())
