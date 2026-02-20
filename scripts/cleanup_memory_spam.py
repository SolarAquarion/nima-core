#!/usr/bin/env python3
"""
NIMA Memory Cleanup - Remove Spam & Dedup
==========================================
Fixes critical issues:
1. Removes heartbeat spam (thousands of duplicates)
2. Removes system messages (compaction, NIMA recalls)  
3. Deduplicates remaining memories
4. Preserves actual conversations

Author: Lilu
Date: 2026-02-17
"""

import sqlite3
import sys
from pathlib import Path
from datetime import datetime

# Paths
WORKSPACE = Path.home() / ".openclaw" / "workspace"
LILU_CORE = WORKSPACE / "lilu_core"
DB_PATH = LILU_CORE / "storage" / "data" / "knowledge_graph.db"

# Noise patterns to remove
NOISE_PATTERNS = [
    "Read HEARTBEAT.md if it exists",
    "HEARTBEAT_OK",
    "Pre-compaction memory flush",
    "[NIMA RECALL —",
    "🎭 AFFECT STATE",
    "[Dynamic affect system active",
    "GatewayRestart:",
    "Queued announce messages",
    "background task",
    "exec completed",
    "process exited",
    "command still running",
]

def analyze_database():
    """Analyze current state."""
    db = sqlite3.connect(str(DB_PATH))
    cur = db.cursor()
    
    # Total count
    total = cur.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
    
    # Unique content count
    unique = cur.execute("SELECT COUNT(DISTINCT content) FROM episodes").fetchone()[0]
    
    # Top duplicates
    print("🔍 Database Analysis")
    print(f"Total episodes: {total:,}")
    print(f"Unique content: {unique:,}")
    if total > 0:
        print(f"Duplication rate: {(1 - unique/total)*100:.1f}%")
    else:
        print("Duplication rate: 0.0%")
    print()
    
    # Top 10 most duplicated
    print("📊 Top 10 Most Duplicated:")
    rows = cur.execute("""
        SELECT content, COUNT(*) as count 
        FROM episodes 
        GROUP BY content 
        ORDER BY count DESC 
        LIMIT 10
    """).fetchall()
    
    for content, count in rows:
        preview = content[:80].replace('\n', ' ')
        print(f"  {count:>5}x: {preview}...")
    
    db.close()
    print()

def cleanup_database(dry_run=True):
    """Remove spam and deduplicate."""
    db = sqlite3.connect(str(DB_PATH))
    cur = db.cursor()
    
    print(f"🧹 Cleanup Mode: {'DRY RUN' if dry_run else 'LIVE'}")
    print()
    
    # Step 1: Remove noise patterns
    print("Step 1: Removing noise patterns...")
    noise_count = 0
    
    for pattern in NOISE_PATTERNS:
        count = cur.execute(
            "SELECT COUNT(*) FROM episodes WHERE content LIKE ?",
            (f"%{pattern}%",)
        ).fetchone()[0]
        
        if count > 0:
            print(f"  - '{pattern[:50]}...': {count:,} entries")
            noise_count += count
            
            if not dry_run:
                cur.execute(
                    "DELETE FROM episodes WHERE content LIKE ?",
                    (f"%{pattern}%",)
                )
    
    print(f"  Total noise to remove: {noise_count:,}")
    print()
    
    # Step 2: Deduplicate (keep oldest)
    print("Step 2: Deduplicating remaining memories...")
    
    # Find duplicates
    duplicates = cur.execute("""
        SELECT content, COUNT(*) as count, MIN(id) as keep_id
        FROM episodes
        GROUP BY content
        HAVING count > 1
    """).fetchall()
    
    dup_count = 0
    for content, count, keep_id in duplicates:
        dup_count += (count - 1)  # Count duplicates to remove
        
        if not dry_run:
            # Delete all except the oldest (MIN(id))
            cur.execute("""
                DELETE FROM episodes 
                WHERE content = ? AND id != ?
            """, (content, keep_id))
    
    print(f"  Duplicates to remove: {dup_count:,}")
    print()
    
    # Step 3: Summary
    if not dry_run:
        db.commit()
        print("✅ Cleanup complete!")
    else:
        print("💡 This was a dry run. Re-run with --apply to execute.")
        print("   Note: Duplicate count includes episodes that may be removed as noise in Step 1")
    
    # Final stats
    if not dry_run:
        remaining = cur.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        print()
        print(f"📊 After cleanup: {remaining:,} episodes remaining")
    else:
        # In dry-run mode, no deletions occurred, so count is unchanged
        remaining = cur.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        print()
        print(f"📊 Episodes (no changes in dry run): {remaining:,}")
    
    db.close()

def backup_database():
    """Create backup before cleanup."""
    import shutil
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = DB_PATH.parent / f"knowledge_graph_backup_{timestamp}.db"
    
    print(f"💾 Creating backup: {backup_path.name}")
    shutil.copy2(DB_PATH, backup_path)
    print()

if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Clean up NIMA memory spam")
    parser.add_argument("--apply", action="store_true", help="Apply changes (default: dry run)")
    parser.add_argument("--no-backup", action="store_true", help="Skip backup")
    
    args = parser.parse_args()
    
    print("🧬 NIMA Memory Cleanup Tool")
    print("=" * 50)
    print()
    
    # Analyze first
    analyze_database()
    
    # Backup if applying changes
    if args.apply and not args.no_backup:
        backup_database()
    
    # Run cleanup
    cleanup_database(dry_run=not args.apply)