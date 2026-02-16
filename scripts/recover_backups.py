#!/usr/bin/env python3
"""
Recover Emergency Backups
==========================
Import emergency backup JSON files into SQLite database.

When nima-memory primary storage fails, it writes JSON backups to:
  ~/.nima/memory/emergency_backups/backup_*.json

This script imports those backups into the main database.

Usage:
    python3 scripts/recover_backups.py
    python3 scripts/recover_backups.py --dry-run
    python3 scripts/recover_backups.py --verbose

Author: Lilu
Date: 2026-02-15
"""

import sqlite3
import json
import os
import sys
from pathlib import Path
from datetime import datetime

# Paths
MEMORY_DIR = Path.home() / ".nima" / "memory"
EMERGENCY_DIR = MEMORY_DIR / "emergency_backups"
GRAPH_DB = MEMORY_DIR / "graph.sqlite"


def recover_backups(dry_run=False, verbose=False):
    """Import all emergency backup files into SQLite database.
    
    Args:
        dry_run: If True, only show what would be recovered
        verbose: If True, show detailed progress
    """
    # Check if emergency directory exists
    if not EMERGENCY_DIR.exists():
        print("✓ No emergency backups directory found")
        return
    
    # Find backup files
    backup_files = sorted(EMERGENCY_DIR.glob("backup_*.json"))
    
    if not backup_files:
        print("✓ No emergency backups to recover")
        return
    
    print(f"Found {len(backup_files)} emergency backup(s)\n")
    
    # Dry run: show what would be recovered
    if dry_run:
        print("🔍 DRY RUN - would recover:")
        for f in backup_files:
            try:
                data = json.loads(f.read_text())
                ts = datetime.fromtimestamp(data['timestamp']).strftime("%Y-%m-%d %H:%M:%S")
                summary = data['input'].get('summary', '')[:60]
                who = data['input'].get('who', 'unknown')
                print(f"  - {f.name}")
                print(f"    {ts} | {who} → {summary}")
            except Exception as e:
                print(f"  - {f.name} (ERROR: {e})")
        return
    
    # Check database exists
    if not GRAPH_DB.exists():
        print(f"❌ Database not found: {GRAPH_DB}")
        print(f"Run: python3 -c 'from openclaw_hooks.nima_memory.index import initDatabase; initDatabase()'")
        return
    
    # Connect to database
    try:
        db = sqlite3.connect(str(GRAPH_DB))
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
    except Exception as e:
        print(f"❌ Failed to connect to database: {e}")
        return
    
    recovered = 0
    failed = []
    
    print("Recovering backups...")
    for backup_file in backup_files:
        try:
            # Load backup data
            data = json.load(open(backup_file))
            
            if verbose:
                ts = datetime.fromtimestamp(data['timestamp']).strftime("%Y-%m-%d %H:%M:%S")
                print(f"  Processing: {backup_file.name} ({ts})")
            
            # Start transaction
            db.execute("BEGIN TRANSACTION")
            
            # Insert input node
            cur = db.execute(
                """INSERT INTO memory_nodes 
                   (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) 
                   VALUES (?, 'input', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    data['timestamp'], 
                    data['input']['text'], 
                    data['input']['summary'], 
                    data['input']['who'],
                    data['affect_json'], 
                    data['session_key'], 
                    data['conversation_id'], 
                    data['turn_id'], 
                    data.get('fe_score', 0.5)
                )
            )
            input_id = cur.lastrowid
            
            # Insert contemplation node
            cur = db.execute(
                """INSERT INTO memory_nodes 
                   (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) 
                   VALUES (?, 'contemplation', ?, ?, 'self', ?, ?, ?, ?, ?)""",
                (
                    data['timestamp'], 
                    data['contemplation']['text'], 
                    data['contemplation']['summary'],
                    data['affect_json'], 
                    data['session_key'], 
                    data['conversation_id'], 
                    data['turn_id'], 
                    data.get('fe_score', 0.5)
                )
            )
            contemp_id = cur.lastrowid
            
            # Insert output node
            cur = db.execute(
                """INSERT INTO memory_nodes 
                   (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) 
                   VALUES (?, 'output', ?, ?, 'self', ?, ?, ?, ?, ?)""",
                (
                    data['timestamp'], 
                    data['output']['text'], 
                    data['output']['summary'],
                    data['affect_json'], 
                    data['session_key'], 
                    data['conversation_id'], 
                    data['turn_id'], 
                    data.get('fe_score', 0.5)
                )
            )
            output_id = cur.lastrowid
            
            # Create edges (temporal flow)
            db.execute(
                "INSERT INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, 'triggered', 1.0)", 
                (input_id, contemp_id)
            )
            db.execute(
                "INSERT INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, 'produced', 1.0)", 
                (contemp_id, output_id)
            )
            db.execute(
                "INSERT INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, 'responded_to', 1.0)", 
                (output_id, input_id)
            )
            
            # Create turn group
            db.execute(
                """INSERT INTO memory_turns 
                   (turn_id, input_node_id, contemplation_node_id, output_node_id, timestamp, affect_json) 
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    data['turn_id'], 
                    input_id, 
                    contemp_id, 
                    output_id, 
                    data['timestamp'], 
                    data['affect_json']
                )
            )
            
            # Commit transaction
            db.commit()
            
            # Archive the backup file
            archive_dir = EMERGENCY_DIR / "recovered"
            archive_dir.mkdir(exist_ok=True)
            backup_file.rename(archive_dir / backup_file.name)
            
            recovered += 1
            if not verbose:
                print(f"✓ {backup_file.name}")
            
        except Exception as e:
            db.rollback()
            failed.append((backup_file.name, str(e)))
            print(f"✗ {backup_file.name} - {e}")
    
    db.close()
    
    # Summary
    print(f"\n{'='*70}")
    print(f"✓ Recovered: {recovered} memory turn(s)")
    if failed:
        print(f"✗ Failed: {len(failed)} backup(s)")
        for name, err in failed:
            print(f"  - {name}: {err}")
    print(f"{'='*70}")
    
    if recovered > 0:
        print(f"\nArchived backups moved to: {EMERGENCY_DIR}/recovered/")


def main():
    """CLI entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(
        description="Recover emergency backup files into NIMA Core database",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Dry run - see what would be recovered
  python3 scripts/recover_backups.py --dry-run
  
  # Actually recover backups
  python3 scripts/recover_backups.py
  
  # Verbose output
  python3 scripts/recover_backups.py --verbose
        """
    )
    parser.add_argument(
        '--dry-run', 
        action='store_true',
        help='Show what would be recovered without making changes'
    )
    parser.add_argument(
        '--verbose', '-v',
        action='store_true',
        help='Show detailed progress'
    )
    
    args = parser.parse_args()
    
    recover_backups(dry_run=args.dry_run, verbose=args.verbose)


if __name__ == "__main__":
    main()
