#!/usr/bin/env python3
"""
Backfill workspace_path for existing memories from session_key.

Derives workspace_path from session_key using the same logic as the plugin:
- agent:main:telegram:direct:... -> "main"
- agent:celeste:telegram:direct:... -> "celeste"
- agent:main:cron:{name} -> "cron-{name}"
- Others -> "general"

Usage:
    python3 scripts/backfill_workspace_path.py --dry-run    # Preview
    python3 scripts/backfill_workspace_path.py              # Apply changes
    python3 scripts/backfill_workspace_path.py --verbose    # Show each update
"""

import argparse
import sys
from pathlib import Path

# Bootstrap path
_repo_root = Path(__file__).parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from nima_core.config import NIMA_DB_PATH  # noqa: E402  # noqa: E402
from nima_core.storage import open_nima_db  # noqa: E402


def derive_workspace_from_session_key(session_key: str) -> str:
    """Derive workspace path from session_key (same logic as plugin)."""
    if not session_key:
        return "general"
    
    # sessionKey format: agent:{agent}:telegram:direct:{id} or agent:main:cron:{name}
    if session_key.startswith("agent:"):
        parts = session_key.split(":")
        if len(parts) >= 2:
            agent_name = parts[1]  # e.g., "main", "celeste", "luna"
            if len(parts) >= 4 and parts[2] == "cron":
                # For cron jobs: agent:main:cron:{cron-name} -> cron-{cron-name}
                return f"cron-{parts[3]}"
            # For regular agents: use agent name
            return agent_name
    
    return "general"


def backfill_workspace_paths(db_path: str, dry_run: bool = False, verbose: bool = False) -> dict:
    """Backfill workspace_path for all memories with NULL workspace_path."""
    conn = open_nima_db(db_path, timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        
        stats = {
            "total": 0,
            "updated": 0,
            "by_workspace": {},
        }
        
        # Find memories needing workspace_path (NULL or empty string)
        rows = conn.execute(
            "SELECT id, session_key FROM memory_nodes WHERE workspace_path IS NULL OR workspace_path = ''"
        ).fetchall()
        
        stats["total"] = len(rows)
        
        if dry_run:
            print(f"[DRY RUN] Would update {len(rows)} memories")
        else:
            print(f"Updating {len(rows)} memories...")
        
        for row_id, session_key in rows:
            workspace_path = derive_workspace_from_session_key(session_key)
            
            stats["by_workspace"][workspace_path] = stats["by_workspace"].get(workspace_path, 0) + 1
            
            if verbose:
                print(f"  ID {row_id}: session_key='{session_key}' -> workspace='{workspace_path}'")
            
            if not dry_run:
                conn.execute(
                    "UPDATE memory_nodes SET workspace_path = ? WHERE id = ?",
                    (workspace_path, row_id),
                )
                stats["updated"] += 1
        
        if not dry_run:
            conn.commit()
        
        return stats
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Backfill workspace_path from session_key")
    parser.add_argument("--db", default=str(NIMA_DB_PATH), help="Path to SQLite DB")
    parser.add_argument("--dry-run", action="store_true", help="Preview without modifying")
    parser.add_argument("--verbose", action="store_true", help="Show each update")
    args = parser.parse_args()
    
    if not Path(args.db).exists():
        print(f"Error: DB not found at {args.db}")
        sys.exit(1)
    
    stats = backfill_workspace_paths(args.db, args.dry_run, args.verbose)
    
    print(f"\n{'='*50}")
    if args.dry_run:
        print(f"[DRY RUN] Would update {stats['total']} memories")
    else:
        print(f"Updated {stats['updated']} memories")
    
    print("\nWorkspace distribution:")
    for workspace, count in sorted(stats["by_workspace"].items(), key=lambda x: -x[1]):
        print(f"  {workspace:20}: {count}")


if __name__ == "__main__":
    main()
