#!/usr/bin/env python3
"""
Backfill conversation_id in memory_nodes based on session_key and timestamp proximity.
"""

import sqlite3
import os
import sys
import argparse

DB_PATH = os.path.expanduser("~/.nima/memory/graph.sqlite")

def backfill(dry_run=False):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    print(f"Checking for orphaned memories (missing conversation_id)...")
    
    # Count orphaned memories
    cursor.execute("SELECT COUNT(*) FROM memory_nodes WHERE conversation_id IS NULL OR conversation_id = ''")
    orphaned_count = cursor.fetchone()[0]
    print(f"Found {orphaned_count} orphaned memories.")
    
    if orphaned_count == 0:
        print("No backfill needed.")
        return

    # Heuristic SQL
    sql = """
    UPDATE memory_nodes 
    SET conversation_id = (
        SELECT DISTINCT conversation_id 
        FROM memory_nodes m2 
        WHERE m2.session_key = memory_nodes.session_key 
          AND m2.conversation_id IS NOT NULL
          AND ABS(m2.timestamp - memory_nodes.timestamp) < 3600000  -- 1 hour
        LIMIT 1
    )
    WHERE conversation_id IS NULL OR conversation_id = '';
    """
    
    if dry_run:
        print("Running in DRY-RUN mode. Checking potential updates...")
        # To simulate dry run and count, we might want to run a SELECT instead or use a transaction rollback
        # Using transaction rollback for accuracy
        try:
            conn.execute("BEGIN TRANSACTION")
            cursor.execute(sql)
            affected = cursor.rowcount
            print(f"DRY-RUN: Would update {affected} rows.")
            conn.rollback()
            print("Rolled back changes.")
        except Exception as e:
            print(f"Error during dry run: {e}")
            conn.rollback()
    else:
        print("Running UPDATE...")
        try:
            cursor.execute(sql)
            affected = cursor.rowcount
            conn.commit()
            print(f"Successfully updated {affected} rows.")
        except Exception as e:
            print(f"Error during update: {e}")
            conn.rollback()
            
    conn.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backfill conversation_id")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without applying changes")
    parser.add_argument("--apply", action="store_true", help="Apply changes")
    
    args = parser.parse_args()
    
    if not args.dry_run and not args.apply:
        print("Please specify --dry-run or --apply")
        sys.exit(1)
        
    backfill(dry_run=args.dry_run)
