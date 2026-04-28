#!/usr/bin/env python3
"""
Backfill memory_type and cortex for existing memories.

Uses zero-LLM heuristics to classify memories that were created before
the API server started capturing memory_type.

Usage:
    python3 scripts/backfill_memory_type.py --dry-run    # Preview
    python3 scripts/backfill_memory_type.py              # Apply changes
    python3 scripts/backfill_memory_type.py --verbose    # Show each classification
"""

import argparse
import sys
from pathlib import Path

# Bootstrap path
_repo_root = Path(__file__).parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from nima_core.cognition.memory_kernel_extractor import infer_memory_type, classify_cortex  # noqa: E402
from nima_core.config import NIMA_DB_PATH  # noqa: E402
from nima_core.storage import open_nima_db  # noqa: E402


def backfill_memory_types(db_path: str, dry_run: bool = False, verbose: bool = False) -> dict:
    """Backfill memory_type and cortex for all NULL records."""
    conn = open_nima_db(db_path, timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        
        stats = {
            "total": 0,
            "updated": 0,
            "by_type": {},
        }
        
        # Find memories needing classification
        rows = conn.execute(
            "SELECT id, text FROM memory_nodes WHERE memory_type IS NULL"
        ).fetchall()
        
        stats["total"] = len(rows)
        
        if dry_run:
            print(f"[DRY RUN] Would classify {len(rows)} memories")
        else:
            print(f"Classifying {len(rows)} memories...")
        
        for row_id, text in rows:
            memory_type = infer_memory_type(text)
            cortex = classify_cortex(memory_type)
            
            stats["by_type"][memory_type] = stats["by_type"].get(memory_type, 0) + 1
            
            if verbose:
                preview = (text or "")[:60].replace("\n", " ")
                print(f"  [{memory_type:12}] {cortex:10} | {preview}...")
            
            if not dry_run:
                conn.execute(
                    "UPDATE memory_nodes SET memory_type = ?, cortex = ? WHERE id = ?",
                    (memory_type, cortex, row_id),
                )
                stats["updated"] += 1
        
        if not dry_run:
            conn.commit()
        
        return stats
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Backfill memory_type and cortex")
    parser.add_argument("--db", default=str(NIMA_DB_PATH), help="Path to SQLite DB")
    parser.add_argument("--dry-run", action="store_true", help="Preview without modifying")
    parser.add_argument("--verbose", action="store_true", help="Show each classification")
    args = parser.parse_args()
    
    if not Path(args.db).exists():
        print(f"Error: DB not found at {args.db}")
        sys.exit(1)
    
    stats = backfill_memory_types(args.db, args.dry_run, args.verbose)
    
    print(f"\n{'='*50}")
    if args.dry_run:
        print(f"[DRY RUN] Would update {stats['total']} memories")
    else:
        print(f"Updated {stats['updated']} memories")
    
    print("\nDistribution:")
    for memory_type, count in sorted(stats["by_type"].items(), key=lambda x: -x[1]):
        print(f"  {memory_type:12}: {count}")


if __name__ == "__main__":
    main()
