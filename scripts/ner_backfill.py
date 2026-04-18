#!/usr/bin/env python3
"""NER Backfill — bulk-enriches all pending memory_nodes.

Reads memory_nodes with ner_status='pending' from nima.db, runs NER extraction
via NERExtractor, stores entity graph in memory_graph.db, and updates ner_status
back in nima.db.

Usage:
    python scripts/ner_backfill.py [--batch 500] [--workers 4] [--model ministral-3:8b-cloud]
    python scripts/ner_backfill.py --dry-run --limit 10
"""
from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nima_core.config import NIMA_DB_PATH, NIMA_NER_BACKFILL_LIMIT  # noqa: E402
from nima_core.storage.unified_db import get_unified_conn  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("nima.ner_backfill")


def _process_one(
    memory_id: int,
    text: str,
    extractor: Any,
    ontology: Any,
    model: Optional[str],
    dry_run: bool,
    db_lock: threading.Lock,
) -> Dict[str, Any]:
    """Extract NER for one memory and write results to nima.db.

    LLM call runs outside the lock (parallel). DB writes hold the lock briefly.
    Returns a result dict with status, entity/relation counts, and latency.
    """
    if not text or not text.strip():
        if not dry_run:
            from nima_core.storage.db_health import with_writer_lock, db_path_of
            with db_lock:
                conn = get_unified_conn()
                with with_writer_lock(db_path=db_path_of(conn)):
                    conn.execute(
                        "UPDATE memory_nodes SET ner_status='enriched' WHERE id=?", (memory_id,)
                    )
                    conn.commit()
                conn.close()
        return {"id": memory_id, "status": "skipped", "entities": 0, "relations": 0, "latency_ms": 0}

    t0 = time.perf_counter()
    try:
        # LLM call — outside lock, runs in parallel
        result = extractor.extract(text.strip(), ontology, model=model)
        latency_ms = int((time.perf_counter() - t0) * 1000)

        if not dry_run:
            import hashlib as _hl
            from nima_core.storage.unified_db import (
                upsert_entity, upsert_edge, link_memory_to_entity,
                log_extraction, mark_enriched,
            )
            entities = result.get("entities", [])
            relations = result.get("relations", [])
            text_hash = _hl.sha256(text.encode()).hexdigest()[:16]

            # Wrap the per-memory persist bundle in a single writer lock
            # so entity+link+edge+log+status updates are one atomic unit
            # against concurrent writers. db_lock serializes in-thread
            # across this worker; with_writer_lock serializes across
            # processes (API server, consolidator, migrations, etc.).
            from nima_core.storage.db_health import with_writer_lock, db_path_of
            with db_lock:
                conn = get_unified_conn()
                with with_writer_lock(db_path=db_path_of(conn)):
                    entity_id_map: dict = {}
                    entities_added = 0
                    relations_added = 0
                    for ent in entities:
                        name = str(ent.get("name", "")).strip()
                        etype = str(ent.get("type", "Entity")).strip() or "Entity"
                        if not name:
                            continue
                        eid, _ = upsert_entity(conn, name, etype, extraction_method="ner")
                        entity_id_map[name.lower()] = eid
                        # role=etype.lower() matches consolidator/incremental;
                        # only count links that actually produced a new row.
                        if link_memory_to_entity(conn, memory_id, eid, role=etype.lower()):
                            entities_added += 1
                    for rel in relations:
                        src_id = entity_id_map.get(str(rel.get("source", "")).lower())
                        tgt_id = entity_id_map.get(str(rel.get("target", "")).lower())
                        rtype = str(rel.get("type", "RELATED_TO"))
                        if src_id and tgt_id:
                            upsert_edge(conn, src_id, tgt_id, rtype)
                            relations_added += 1
                    log_extraction(
                        conn, memory_id, text_hash,
                        entities_found=len(entities),
                        relations_found=len(relations),
                        model_used=model or "nima-ner",
                        latency_ms=latency_ms,
                        status="success",
                        entities_added=entities_added,
                        relations_added=relations_added,
                    )
                    mark_enriched(conn, memory_id)
                    conn.execute(
                        "UPDATE memory_nodes SET ner_status='enriched' WHERE id=?", (memory_id,)
                    )
                    conn.commit()
                conn.close()

        return {
            "id": memory_id,
            "status": "enriched",
            "entities": len(result.get("entities", [])),
            "relations": len(result.get("relations", [])),
            "latency_ms": latency_ms,
        }

    except Exception as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        logger.warning("Failed memory_id=%d (%dms): %s", memory_id, latency_ms, exc)
        if not dry_run:
            import hashlib as _hl_err
            from nima_core.storage.unified_db import log_extraction as _log_err
            from nima_core.storage.db_health import with_writer_lock, db_path_of
            err_hash = _hl_err.sha256(text.encode()).hexdigest()[:16]
            with db_lock:
                conn = get_unified_conn()
                with with_writer_lock(db_path=db_path_of(conn)):
                    # Mirror the success-path audit — failed memories also belong
                    # in ner_extraction_log so diagnostics see them.
                    _log_err(
                        conn, memory_id, err_hash,
                        entities_found=0,
                        relations_found=0,
                        model_used=model or "nima-ner",
                        latency_ms=latency_ms,
                        status="error",
                        error=str(exc)[:500],
                        entities_added=0,
                        relations_added=0,
                    )
                    conn.execute(
                        "UPDATE memory_nodes SET ner_status='error' WHERE id=?", (memory_id,)
                    )
                    conn.commit()
                conn.close()
        return {"id": memory_id, "status": "failed", "entities": 0, "relations": 0, "latency_ms": latency_ms}


def run(batch: int, workers: int, model: Optional[str], dry_run: bool, limit: int, total_pending: int = 0) -> None:
    from nima_core.cognition.ner_extractor import NERExtractor
    from nima_core.cognition.ontology import NIMA_ONTOLOGY

    extractor = NERExtractor()
    db_lock = threading.Lock()

    processed = enriched = skipped = failed = 0
    batch_start = time.perf_counter()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        while True:
            fetch = min(batch, limit - processed) if limit else batch

            # Fetch pending IDs — read connection separate from write lock
            reader = get_unified_conn()
            rows = reader.execute(
                "SELECT id, text FROM memory_nodes WHERE ner_status='pending' LIMIT ?",
                (fetch,),
            ).fetchall()
            reader.close()

            if not rows:
                break

            futures = {
                pool.submit(
                    _process_one,
                    memory_id, text, extractor,
                    NIMA_ONTOLOGY, model, dry_run, db_lock,
                ): memory_id
                for memory_id, text in rows
            }

            for fut in as_completed(futures):
                r = fut.result()
                processed += 1
                if r["status"] == "enriched":
                    enriched += 1
                elif r["status"] == "skipped":
                    skipped += 1
                else:
                    failed += 1

                logger.debug(
                    "id=%-6d  [%s]  entities=%-3d  relations=%-3d  %dms",
                    r["id"], r["status"], r["entities"], r["relations"], r["latency_ms"],
                )

            elapsed = time.perf_counter() - batch_start
            rate = processed / elapsed if elapsed > 0 else 0
            _backlog = (total_pending if total_pending > 0 else processed + 1)
            remaining = (
                f"~{int((_backlog - processed) / rate / 60)}min left"
                if rate > 0 else ""
            )
            logger.info(
                "Progress: processed=%d  enriched=%d  skipped=%d  failed=%d  "
                "rate=%.1f/s  %s",
                processed, enriched, skipped, failed, rate, remaining,
            )

            if limit and processed >= limit:
                break

    logger.info(
        "Done%s — processed=%d  enriched=%d  skipped=%d  failed=%d",
        " [DRY RUN]" if dry_run else "",
        processed, enriched, skipped, failed,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="NER backfill for pending memory_nodes")
    parser.add_argument(
        "--batch", type=int, default=max(NIMA_NER_BACKFILL_LIMIT, 500),
        help=f"Memories per fetch (default: {max(NIMA_NER_BACKFILL_LIMIT, 500)})",
    )
    parser.add_argument(
        "--workers", type=int, default=4,
        help="Parallel LLM workers (default: 4)",
    )
    parser.add_argument(
        "--model", type=str, default=None,
        help="Model override, e.g. ministral-3:8b-cloud or gemini-3-flash-preview",
    )
    parser.add_argument("--limit", type=int, default=0,
                        help="Stop after N memories total (0 = all)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Extract but do not write to DB")
    args = parser.parse_args()

    reader = get_unified_conn()
    pending = reader.execute(
        "SELECT COUNT(1) FROM memory_nodes WHERE ner_status='pending'"
    ).fetchone()[0]
    reader.close()

    logger.info(
        "NER backfill starting — db=%s  pending=%d  batch=%d  workers=%d  "
        "model=%s  limit=%s  dry_run=%s",
        NIMA_DB_PATH, pending, args.batch, args.workers,
        args.model or "(default)", args.limit or "all", args.dry_run,
    )

    run(
        batch=args.batch,
        workers=args.workers,
        model=args.model,
        dry_run=args.dry_run,
        limit=args.limit,
        total_pending=pending,
    )


if __name__ == "__main__":
    main()
