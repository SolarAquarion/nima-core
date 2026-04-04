#!/usr/bin/env python3
"""
NIMA NER Backfill Script
=========================
Extracts named entities and relations from all memory_nodes and populates:
  - entities table
  - memory_entities junction table
  - entity_versions table
  - knowledge_relations table

Uses KnowledgeMiner (LLM-based NER) to extract entities guided by ontology.

Usage:
    python3 scripts/backfill_ner.py [--db PATH] [--batch-size N] [--dry-run] [--verbose]

Options:
    --db PATH         Path to SQLite DB (default: $NIMA_DB_PATH or ~/.nima/memory/nima.db)
    --batch-size N    Nodes per batch (default: 32)
    --dry-run         Show counts without modifying the DB
    --verbose         Print each batch
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ── Resolve nima_core on path ─────────────────────────────────────────────────
_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPTS_DIR, ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nima_core.cognition.knowledge_miner import KnowledgeMiner  # noqa: E402
from nima_core.storage.unified_db import get_unified_conn  # noqa: E402

DEFAULT_DB = os.path.expanduser(
    os.environ.get(
        "NIMA_DB_PATH",
        os.environ.get("NIMA_SQLITE_DB", "~/.nima/memory/nima.db"),
    )
)

# Fallback to graph.sqlite if nima.db doesn't have data
_GRAPH_DB = os.path.expanduser("~/.nima/memory/graph.sqlite")

MAX_TEXT_CHARS = 2000


def resolve_db_path(explicit_path: Optional[str] = None) -> str:
    """Resolve database path, preferring graph.sqlite if it has data."""
    if explicit_path:
        return os.path.expanduser(explicit_path)
    
    # Check which DB has the most memory_nodes
    for db in [_GRAPH_DB, DEFAULT_DB]:
        if os.path.exists(db):
            try:
                conn = sqlite3.connect(db)
                count = conn.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
                conn.close()
                if count > 0:
                    return db
            except Exception:
                pass
    
    # Default to graph.sqlite if it exists
    if os.path.exists(_GRAPH_DB):
        return _GRAPH_DB
    return DEFAULT_DB


def get_ontology(conn: sqlite3.Connection) -> Dict[str, Any]:
    """
    Extract ontology from existing entities and relations in the graph.
    If empty, return a sensible default ontology.
    """
    try:
        # Try to get entity types from existing entities
        entity_types = conn.execute(
            "SELECT DISTINCT type FROM entities WHERE type IS NOT NULL LIMIT 20"
        ).fetchall()
        entity_types = [t[0] for t in entity_types]
        
        # Try to get relation types from edges
        relation_types = conn.execute(
            "SELECT DISTINCT relationship FROM edges WHERE relationship IS NOT NULL LIMIT 20"
        ).fetchall()
        relation_types = [r[0] for r in relation_types]
        
        if entity_types and relation_types:
            return {
                "entity_types": entity_types,
                "relation_types": relation_types,
            }
    except Exception:
        pass
    
    # Default comprehensive ontology
    return {
        "entity_types": [
            "PERSON",
            "ORGANIZATION",
            "LOCATION",
            "PROJECT",
            "TECHNOLOGY",
            "CONCEPT",
            "DATE",
            "PRODUCT",
            "DOCUMENT",
            "SYSTEM",
        ],
        "relation_types": [
            "works_at",
            "manages",
            "created",
            "owns",
            "uses",
            "implements",
            "references",
            "related_to",
            "part_of",
            "depends_on",
        ],
    }


def get_unenriched_nodes(
    conn: sqlite3.Connection,
    limit: int = 1000,
    offset: int = 0,
) -> List[Tuple[int, str, int]]:
    """Fetch memory nodes that haven't been NER-enriched yet."""
    rows = conn.execute(
        """
        SELECT mn.id, mn.text, mn.timestamp
        FROM memory_nodes mn
        WHERE mn.id NOT IN (
            SELECT DISTINCT me.memory_id FROM memory_entities me
        )
        AND mn.text IS NOT NULL
        AND mn.text != ''
        ORDER BY mn.timestamp DESC
        LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ).fetchall()
    return rows


def extract_entity_id(conn: sqlite3.Connection, name: str, entity_type: str) -> int:
    """Get or create an entity, returning its ID."""
    # Try to find existing
    row = conn.execute(
        "SELECT id FROM entities WHERE name = ? AND type = ?",
        (name, entity_type),
    ).fetchone()
    if row:
        return row[0]
    
    # Create new
    now = datetime.utcnow().isoformat()
    cur = conn.execute(
        """INSERT INTO entities (name, type, created_at, updated_at, mention_count, extraction_method)
           VALUES (?, ?, ?, ?, 0, 'knowledge_miner')""",
        (name, entity_type, now, now),
    )
    return cur.lastrowid


def extract_relation_id(
    conn: sqlite3.Connection,
    source_id: int,
    target_id: int,
    relation_type: str,
    fact: str = "",
) -> int:
    """Get or create a relation/edge, returning its ID."""
    now = datetime.utcnow().isoformat()
    
    # Check if exists
    row = conn.execute(
        """SELECT id FROM edges WHERE source_id = ? AND target_id = ? AND relationship = ?""",
        (source_id, target_id, relation_type),
    ).fetchone()
    if row:
        return row[0]
    
    # Create new
    cur = conn.execute(
        """INSERT INTO edges (source_id, target_id, relationship, ner_source, timestamp, fact)
           VALUES (?, ?, ?, 1, ?, ?)""",
        (source_id, target_id, relation_type, now, fact),
    )
    return cur.lastrowid


def store_entities_and_relations(
    conn: sqlite3.Connection,
    memory_id: int,
    extraction_result: Dict[str, Any],
    timestamp: int,
) -> Tuple[int, int]:
    """
    Store extracted entities and relations.
    Returns (entities_stored, relations_stored).
    """
    entities_stored = 0
    relations_stored = 0
    entity_map = {}  # name -> id
    
    # Store entities
    for entity in extraction_result.get("entities", []):
        name = entity.get("name")
        entity_type = entity.get("type")
        
        if not name or not entity_type:
            continue
        
        try:
            entity_id = extract_entity_id(conn, name, entity_type)
            entity_map[name] = entity_id
            
            # Link to memory
            conn.execute(
                """INSERT OR IGNORE INTO memory_entities (memory_id, entity_id, extraction_confidence, role, extracted_at)
                   VALUES (?, ?, 1.0, 'extracted', ?)""",
                (memory_id, entity_id, timestamp),
            )
            
            # Create/increment entity version
            version_row = conn.execute(
                "SELECT MAX(version_number) FROM entity_versions WHERE entity_id = ?",
                (entity_id,),
            ).fetchone()
            next_version = (version_row[0] or 0) + 1
            
            attrs = json.dumps(entity.get("attributes", {}))
            conn.execute(
                """INSERT INTO entity_versions (entity_id, version_number, attributes, valid_from)
                   VALUES (?, ?, ?, ?)""",
                (entity_id, next_version, attrs, timestamp),
            )
            
            entities_stored += 1
        except Exception as e:
            print(f"    ⚠️  Error storing entity '{name}': {e}")
    
    # Store relations
    for relation in extraction_result.get("relations", []):
        source_name = relation.get("source")
        target_name = relation.get("target")
        relation_type = relation.get("type")
        fact = relation.get("fact", "")
        
        if not all([source_name, target_name, relation_type]):
            continue
        
        # Look up entity IDs
        source_id = entity_map.get(source_name)
        target_id = entity_map.get(target_name)
        
        if not source_id or not target_id:
            continue
        
        try:
            extract_relation_id(conn, source_id, target_id, relation_type, fact)
            relations_stored += 1
        except Exception as e:
            print(f"    ⚠️  Error storing relation: {e}")
    
    return entities_stored, relations_stored


def backfill(
    db_path: str,
    batch_size: int = 32,
    dry_run: bool = False,
    verbose: bool = False,
) -> int:
    """
    Extract NER from all memory nodes and populate entity tables.

    Returns:
        Number of nodes processed.
    """
    if not os.path.exists(db_path):
        print(f"❌ Database not found: {db_path}", file=sys.stderr)
        return 0

    try:
        miner = KnowledgeMiner()
    except Exception as e:
        print(f"❌ Failed to initialize KnowledgeMiner: {e}", file=sys.stderr)
        return 0

    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    ontology = get_ontology(conn)
    
    print(f"📊 Database: {db_path}")
    print(f"🧠 Ontology: {len(ontology.get('entity_types', []))} entity types, {len(ontology.get('relation_types', []))} relation types")
    
    # Count unenriched
    total_unenriched = conn.execute(
        """
        SELECT COUNT(*) FROM memory_nodes mn
        WHERE mn.id NOT IN (SELECT DISTINCT me.memory_id FROM memory_entities me)
        """
    ).fetchone()[0]
    
    print(f"📈 Unenriched nodes: {total_unenriched}")
    
    if dry_run:
        conn.close()
        print(f"🏃 Dry run: would process {total_unenriched} nodes")
        return total_unenriched
    
    processed = 0
    batch_num = 0
    start_time = time.time()
    
    while processed < total_unenriched:
        batch = get_unenriched_nodes(conn, limit=batch_size, offset=processed)
        if not batch:
            break
        
        batch_num += 1
        print(f"\n📦 Batch {batch_num}: Processing {len(batch)} nodes...")
        
        entities_total = 0
        relations_total = 0
        errors = 0
        
        for node_id, text, timestamp in batch:
            try:
                # Truncate text for LLM
                text_chunk = text[:MAX_TEXT_CHARS]
                
                # Extract
                result = miner.extract(
                    text=text_chunk,
                    ontology=ontology,
                    source=f"memory_node_{node_id}",
                    timestamp=datetime.fromtimestamp(timestamp / 1000).isoformat(),
                )
                
                # Store
                ents, rels = store_entities_and_relations(conn, node_id, result, timestamp)
                entities_total += ents
                relations_total += rels
                
                if verbose:
                    print(f"  ✓ Node {node_id}: {ents} entities, {rels} relations")
                
            except Exception as e:
                errors += 1
                print(f"  ❌ Node {node_id}: {e}")
        
        conn.commit()
        processed += len(batch)
        
        elapsed = time.time() - start_time
        rate = processed / elapsed if elapsed > 0 else 0
        remaining = (total_unenriched - processed) / rate if rate > 0 else 0
        
        print(f"   ✅ Stored: {entities_total} entities, {relations_total} relations")
        print(f"   Progress: {processed}/{total_unenriched} ({100*processed//total_unenriched}%) | ETA: {remaining:.0f}s")
        if errors:
            print(f"   ⚠️  Errors: {errors}")
    
    # Final stats
    final_entities = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    final_mem_entities = conn.execute("SELECT COUNT(*) FROM memory_entities").fetchone()[0]
    final_entity_versions = conn.execute("SELECT COUNT(*) FROM entity_versions").fetchone()[0]
    final_edges = conn.execute("SELECT COUNT(*) FROM edges WHERE ner_source = 1").fetchone()[0]
    
    conn.close()
    
    elapsed = time.time() - start_time
    print(f"\n{'='*60}")
    print(f"✅ NER Backfill Complete")
    print(f"   Nodes processed: {processed}/{total_unenriched}")
    print(f"   Entities created: {final_entities}")
    print(f"   Memory-Entity links: {final_mem_entities}")
    print(f"   Entity versions: {final_entity_versions}")
    print(f"   Relations created: {final_edges}")
    print(f"   Elapsed time: {elapsed:.1f}s ({elapsed/max(1, processed):.2f}s/node)")
    print(f"{'='*60}")
    
    return processed


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Backfill NER extraction for NIMA memory nodes"
    )
    parser.add_argument(
        "--db",
        type=str,
        help="Path to SQLite database (default: $NIMA_DB_PATH or ~/.nima/memory/graph.sqlite)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=32,
        help="Nodes per batch (default: 32)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be done without modifying the DB",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Print each node's extraction results",
    )
    
    args = parser.parse_args()
    
    try:
        db_path = resolve_db_path(args.db)
        processed = backfill(
            db_path=db_path,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            verbose=args.verbose,
        )
        return 0 if processed >= 0 else 1
    except Exception as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
