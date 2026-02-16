#!/usr/bin/env python3
"""
Backfill User Attribution
==========================
Fixes memories with unknown attribution.

Problem: Webchat messages don't have channel prefixes, so they defaulted to "unknown".
Solution: Update all "unknown" INPUT layer memories to a specified owner.

Usage:
  python3 backfill_user_attribution.py --dry-run --who "Owner Name"
  python3 backfill_user_attribution.py --apply --who "Owner Name"
"""

import sqlite3
from pathlib import Path
import sys
import argparse

DB_PATH = Path.home() / ".nima" / "memory" / "graph.sqlite"

def backfill_attribution(owner_name: str, dry_run=True):
    """Update unknown INPUT memories to correct owner attribution"""

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # Find all unknown INPUT memories (layer='input')
    cursor.execute("""
        SELECT id, substr(text, 1, 100) as preview, timestamp
        FROM memory_nodes
        WHERE who = 'unknown' AND layer = 'input'
        ORDER BY timestamp DESC
        LIMIT 10
    """)

    print("=== SAMPLE 'unknown' MEMORIES ===")
    for row in cursor.fetchall():
        print(f"  ID {row[0]}: {row[1]}...")

    # Count total
    cursor.execute("""
        SELECT COUNT(*) FROM memory_nodes
        WHERE who = 'unknown' AND layer = 'input'
    """)
    count = cursor.fetchone()[0]

    print(f"\n=== TOTAL TO UPDATE: {count} memories ===")

    if dry_run:
        print("\n✅ DRY RUN - No changes made")
        print(f"Run with --apply to update {count} memories to '{owner_name}'")
        conn.close()
        return

    # Apply changes
    print(f"\n🔧 Updating {count} memories to '{owner_name}'...")

    cursor.execute("""
        UPDATE memory_nodes
        SET who = ?
        WHERE who = 'unknown' AND layer = 'input'
    """, (owner_name,))

    conn.commit()
    updated = cursor.rowcount

    print(f"✅ Updated {updated} memories")

    # Verify
    cursor.execute("""
        SELECT COUNT(*) FROM memory_nodes
        WHERE who = 'unknown' AND layer = 'input'
    """)
    remaining = cursor.fetchone()[0]

    print(f"✅ Remaining 'unknown' INPUT memories: {remaining}")

    conn.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='Backfill user attribution')
    parser.add_argument('--apply', action='store_true', help='Apply changes (default: dry-run)')
    parser.add_argument('--who', required=True, help='Owner name to attribute to')

    args = parser.parse_args()

    if not args.apply:
        print("=== DRY RUN MODE ===\n")
    else:
        print("=== APPLYING CHANGES ===\n")

    backfill_attribution(owner_name=args.who, dry_run=not args.apply)
