#!/usr/bin/env python3
"""
Full Memory Graph Rebuild with NER - Rebuilds the entire graph from memories using LLM NER.

Usage:
    NIMA_LLM_MODEL=gemini-3-pro-preview:latest python rebuild_graph_with_ner.py [--limit N] [--verbose]

Environment:
    NIMA_LLM_MODEL      Model to use for NER extraction (default: gemini-3-pro-preview:latest)
    NIMA_LLM_BASE_URL   Base URL for LLM API (default: http://localhost:11434)
"""

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from typing import Optional

# Add nima-core to path
nima_core_path = Path(__file__).parent.parent
if nima_core_path.exists():
    sys.path.insert(0, str(nima_core_path))

import json as _json

from nima_core.config import (
    NIMA_DB_PATH,
    NIMA_LLM_MODEL,
    NIMA_LLM_BASE_URL,
)
from nima_core.storage import open_nima_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("nima.graph_rebuild")


def load_memories_from_db(db_path: Path, limit: Optional[int] = None) -> list:
    """Load memories from SQLite database."""
    import sqlite3

    memories = []
    try:
        conn = open_nima_db(db_path)
        conn.row_factory = sqlite3.Row

        # Try memory_nodes table first (unified schema)
        try:
            query = """
                SELECT id, text, summary, who, timestamp, 
                       affect_json as emotions, layer, session_key
                FROM memory_nodes
                WHERE is_ghost = 0
                ORDER BY timestamp DESC
            """
            params = [limit] if limit else []
            if limit:
                query += " LIMIT ?"
            rows = conn.execute(query, params).fetchall()
            for row in rows:
                mem = dict(row)
                # Normalize emotions: BatchGraphRebuilder expects a list of strings
                raw_emo = mem.get("emotions")
                if isinstance(raw_emo, str):
                    try:
                        parsed = _json.loads(raw_emo)
                        mem["emotions"] = list(parsed.keys()) if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
                    except (_json.JSONDecodeError, TypeError):
                        mem["emotions"] = []
                elif isinstance(raw_emo, dict):
                    mem["emotions"] = list(raw_emo.keys())
                elif not isinstance(raw_emo, list):
                    mem["emotions"] = []
                memories.append(mem)
        except sqlite3.OperationalError as e:
            logger.debug(f"memory_nodes table error: {e}")

        # Try nima_memories table (legacy)
        if not memories:
            try:
                query = """
                    SELECT id, text, summary, what, raw_text, context, who, timestamp, emotions
                    FROM nima_memories
                    ORDER BY timestamp DESC
                """
                legacy_params = [limit] if limit else []
                if limit:
                    query += " LIMIT ?"
                rows = conn.execute(query, legacy_params).fetchall()
                for row in rows:
                    memories.append(dict(row))
            except sqlite3.OperationalError as e:
                logger.debug(f"nima_memories table not found: {e}")

        # Try turns table as fallback
        if not memories:
            try:
                query = """
                    SELECT id, content as text, role as who, timestamp
                    FROM turns
                    ORDER BY timestamp DESC
                """
                turns_params = [limit] if limit else []
                if limit:
                    query += " LIMIT ?"
                rows = conn.execute(query, turns_params).fetchall()
                for row in rows:
                    memories.append(dict(row))
            except sqlite3.OperationalError as e:
                logger.debug(f"turns table not found: {e}")

        conn.close()
    except Exception as e:
        logger.error(f"Failed to load memories: {e}")

    return memories


def run_graph_rebuild(limit: Optional[int] = None) -> dict:
    """Run full graph rebuild with NER."""
    from nima_core.storage.batch_rebuild import BatchGraphRebuilder
    from nima_core.storage.graph_repository import GraphRepository
    from nima_core.cognition.ner_extractor import NERExtractor

    stats = {
        "memories_processed": 0,
        "entities_created": 0,
        "edges_created": 0,
        "links_created": 0,
    }

    # Load memories
    memories = load_memories_from_db(NIMA_DB_PATH, limit=limit)
    if not memories:
        logger.error("No memories found in database")
        return stats

    logger.info(f"Loaded {len(memories)} memories from database")

    # Initialize rebuilder pointing at the unified DB
    rebuilder = BatchGraphRebuilder(
        repository=GraphRepository(db_path=str(NIMA_DB_PATH))
    )

    # Initialize NER extractor for callback
    extractor = NERExtractor()

    def ner_callback(content: str, source: str) -> dict:
        """NER extraction callback for the rebuilder."""
        from nima_core.cognition.ontology import NIMA_ONTOLOGY
        try:
            return extractor.extract(content, NIMA_ONTOLOGY)
        except Exception as e:
            logger.warning(f"NER extraction failed: {e}")
            return None

    # Run rebuild — always pass ner_callback regardless of verbosity
    logger.info("Starting graph rebuild with NER...")
    start_time = time.time()

    try:
        stats = rebuilder.rebuild_from_memories(
            memories=memories,
            extraction_callback=ner_callback,
        )
        elapsed = time.time() - start_time
        logger.info(f"Rebuild completed in {elapsed:.1f}s")
    except Exception as e:
        logger.error(f"Rebuild failed: {e}")
        raise

    return stats


def main():
    parser = argparse.ArgumentParser(description="Full Memory Graph Rebuild with NER")
    parser.add_argument("--limit", "-l", type=int, default=None, help="Max memories to process")
    parser.add_argument("--verbose", "-v", action="store_true", default=True, help="Verbose output")
    parser.add_argument("--quiet", "-q", action="store_true", help="Quiet output")
    args = parser.parse_args()

    # Log configuration
    logger.info("=" * 60)
    logger.info("NIMA Memory Graph Rebuild with NER")
    logger.info("=" * 60)
    logger.info(f"Model: {NIMA_LLM_MODEL}")
    _OLLAMA_DEFAULT = os.environ.get("NIMA_OLLAMA_BASE_URL", "http://localhost:11434")
    logger.info(f"Base URL: {NIMA_LLM_BASE_URL or _OLLAMA_DEFAULT}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info(f"Limit: {args.limit or 'all'}")
    logger.info("=" * 60)

    # Run rebuild
    start_time = time.time()
    stats = run_graph_rebuild(limit=args.limit)
    elapsed = time.time() - start_time

    # Print summary
    logger.info("=" * 60)
    logger.info("Rebuild Complete")
    logger.info("=" * 60)
    logger.info(f"Memories processed: {stats.get('memories_processed', 0)}")
    logger.info(f"Entities created:   {stats.get('entities_created', 0)}")
    logger.info(f"Edges created:      {stats.get('edges_created', 0)}")
    logger.info(f"Links created:      {stats.get('links_created', 0)}")
    logger.info(f"Time:               {elapsed:.1f}s")
    logger.info("=" * 60)

    return 0


if __name__ == "__main__":
    sys.exit(main())