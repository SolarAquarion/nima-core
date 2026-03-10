#!/usr/bin/env python3
"""
NIMA DB Migration Manager
=========================
Adds missing schema columns to memory databases.

Usage:
    python3 migrate_themes.py  # Add themes column
    python3 migrate_themes.py --dry-run  # Preview only

Adds:
- themes TEXT column to memory_nodes table
- Backfilled with [] for all existing rows
"""

import sqlite3
import json
from pathlib import Path
from datetime import datetime

# Databases to migrate
DB_PATHS = [
    Path.home() / '.nima' / 'memory' / 'graph.sqlite',
    Path.home() / '.nima' / 'memory' / 'ladybug.lbug',
]


def needs_themes_migration(db_path: Path) -> bool:
    """Check if themes column exists."""
    if not db_path.exists():
        return False
    
    try:
        conn = sqlite3.connect(str(db_path))
        cursor = conn.execute("PRAGMA table_info(memory_nodes)")
        columns = [col[1] for col in cursor.fetchall()]
        conn.close()
        return 'themes' not in columns
    except Exception as e:
        print(f"Error checking {db_path}: {e}")
        return False


def add_themes_column(db_path: Path, dry_run: bool = False) -> bool:
    """Add themes column to memory_nodes schema."""
    if not db_path.exists():
        print(f"⚠️  {db_path.name} not found, skipping")
        return False
    
    try:
        conn = sqlite3.connect(str(db_path), timeout=30.0)
        
        if dry_run:
            # Check only
            cursor = conn.execute("PRAGMA table_info(memory_nodes)")
            columns = [col[1] for col in cursor.fetchall()]
            has_themes = 'themes' in columns
            print(f"  {'✅' if has_themes else '❌'} {db_path.name}: themes column {'exists' if has_themes else 'MISSING'}")
            conn.close()
            return not has_themes
        
        # Add column
        conn.execute("ALTER TABLE memory_nodes ADD COLUMN themes TEXT")
        
        # Backfill existing rows with empty array
        conn.execute("UPDATE memory_nodes SET themes = '[]' WHERE themes IS NULL")
        
        # Verify
        cursor = conn.execute("SELECT COUNT(*) FROM memory_nodes WHERE themes IS NOT NULL")
        count = cursor.fetchone()[0]
        conn.close()
        
        print(f"  ✅ {db_path.name}: themes column added ({count:,} rows backfilled)")
        return True
        
    except sqlite3.OperationalError as e:
        if 'duplicate column' in str(e).lower():
            print(f"  ℹ️  {db_path.name}: themes column already exists")
            return False
        raise


def main():
    dry_run = '--dry-run' in sys.argv
    
    print(f"{'Dry-run' if dry_run else 'Migration'}: themes column")
    print(f"{'=' * 40}")
    print(f"Target: {len(DB_PATHS)} databases")
    print(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print()
    
    migrated = []
    
    for db_path in DB_PATHS:
        if needs_themes_migration(db_path):
            if add_themes_column(db_path, dry_run):
                migrated.append(db_path)
        else:
            print(f"  ✅ {db_path.name}: already has themes column")
    
    print()
    if migrated:
        print(f"✅ Migration complete: {len(migrated)} databases updated")
        print(f"   Run: python3 migrate_themes.py on all bots (Jac, Pinky, Knox, Phil, Atlas)")
    elif not dry_run:
        print(f"ℹ️  All databases already migrated")


if __name__ == "__main__":
    import sys
    main()
