#!/usr/bin/env python3
"""NIMA Core Database Cleanup - Fix Referential Integrity"""

import sqlite3
from pathlib import Path
import json
from datetime import datetime
import shutil
import sys
import logging

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

DB_PATH = Path.home() / ".nima" / "memory" / "graph.sqlite"
BACKUP_DIR = Path.home() / ".nima" / "memory" / "backups"

def backup_database():
    """Create timestamped backup before any changes"""
    if not DB_PATH.exists():
        logger.error(f"Database not found at {DB_PATH}")
        sys.exit(1)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup_path = BACKUP_DIR / f"graph.sqlite.cleanup_{timestamp}"
    
    try:
        shutil.copy2(DB_PATH, backup_path)
        logger.info(f"Backup created at {backup_path}")
        return backup_path
    except Exception as e:
        logger.error(f"Backup failed: {e}")
        sys.exit(1)

def delete_orphaned_edges(conn, deleted_log):
    """Delete edges with missing source/target nodes"""
    cursor = conn.cursor()
    
    # Count before
    before = cursor.execute("SELECT COUNT(*) FROM memory_edges").fetchone()[0]
    
    # Identify orphans (source missing)
    cursor.execute("""
        SELECT id FROM memory_edges 
        WHERE source_id NOT IN (SELECT id FROM memory_nodes)
    """)
    source_orphans = [row[0] for row in cursor.fetchall()]
    deleted_log.setdefault("orphaned_edges_source_missing", []).extend(source_orphans)

    # Delete orphans (source missing)
    cursor.execute("""
        DELETE FROM memory_edges 
        WHERE source_id NOT IN (SELECT id FROM memory_nodes)
    """)
    source_deleted = cursor.rowcount
    
    # Identify orphans (target missing)
    cursor.execute("""
        SELECT id FROM memory_edges
        WHERE target_id NOT IN (SELECT id FROM memory_nodes)
    """)
    target_orphans = [row[0] for row in cursor.fetchall()]
    deleted_log.setdefault("orphaned_edges_target_missing", []).extend(target_orphans)

    # Delete orphans (target missing)
    cursor.execute("""
        DELETE FROM memory_edges
        WHERE target_id NOT IN (SELECT id FROM memory_nodes)
    """)
    target_deleted = cursor.rowcount
    
    return {"before": before, "source_deleted": source_deleted, "target_deleted": target_deleted}

def fix_orphaned_turns(conn, deleted_log):
    """Nullify invalid node references in memory_turns"""
    cursor = conn.cursor()
    
    # Check input_node_id
    cursor.execute("UPDATE memory_turns SET input_node_id = NULL WHERE input_node_id NOT IN (SELECT id FROM memory_nodes)")
    input_fixed = cursor.rowcount
    
    # Check contemplation_node_id
    cursor.execute("UPDATE memory_turns SET contemplation_node_id = NULL WHERE contemplation_node_id NOT IN (SELECT id FROM memory_nodes)")
    contemplation_fixed = cursor.rowcount
    
    # Check output_node_id
    cursor.execute("UPDATE memory_turns SET output_node_id = NULL WHERE output_node_id NOT IN (SELECT id FROM memory_nodes)")
    output_fixed = cursor.rowcount
    
    return {"input_fixed": input_fixed, "contemplation_fixed": contemplation_fixed, "output_fixed": output_fixed}

def fix_timestamps(conn):
    """Convert seconds to milliseconds for legacy records"""
    cursor = conn.cursor()
    
    # Threshold: 2000-01-01 in ms
    threshold = 946684800000
    
    before = cursor.execute("SELECT COUNT(*) FROM memory_nodes WHERE timestamp < ?", (threshold,)).fetchone()[0]
    
    cursor.execute("""
        UPDATE memory_nodes 
        SET timestamp = timestamp * 1000 
        WHERE timestamp < ?
    """, (threshold,))
    
    fixed_count = cursor.rowcount
    
    return {"before": before, "fixed": fixed_count}

def delete_ghost_nodes(conn, deleted_log):
    """Delete nodes with empty text/summary"""
    cursor = conn.cursor()
    
    # Count before
    before = cursor.execute("SELECT COUNT(*) FROM memory_nodes WHERE text = '' OR summary = ''").fetchone()[0]
    
    # Identify ghosts
    cursor.execute("SELECT id FROM memory_nodes WHERE text = '' OR summary = ''")
    ghost_ids = [row[0] for row in cursor.fetchall()]
    deleted_log.setdefault("ghost_nodes", []).extend(ghost_ids)
    
    # Delete connected edges first to avoid orphans
    cursor.execute("DELETE FROM memory_edges WHERE source_id IN (SELECT id FROM memory_nodes WHERE text = '' OR summary = '')")
    edges_source_deleted = cursor.rowcount
    
    cursor.execute("DELETE FROM memory_edges WHERE target_id IN (SELECT id FROM memory_nodes WHERE text = '' OR summary = '')")
    edges_target_deleted = cursor.rowcount

    # Also fix turns referencing these ghosts
    cursor.execute("UPDATE memory_turns SET input_node_id = NULL WHERE input_node_id IN (SELECT id FROM memory_nodes WHERE text = '' OR summary = '')")
    turns_input_fixed = cursor.rowcount
    
    cursor.execute("UPDATE memory_turns SET contemplation_node_id = NULL WHERE contemplation_node_id IN (SELECT id FROM memory_nodes WHERE text = '' OR summary = '')")
    turns_contemplation_fixed = cursor.rowcount
    
    cursor.execute("UPDATE memory_turns SET output_node_id = NULL WHERE output_node_id IN (SELECT id FROM memory_nodes WHERE text = '' OR summary = '')")
    turns_output_fixed = cursor.rowcount

    # Delete ghosts
    cursor.execute("DELETE FROM memory_nodes WHERE text = '' OR summary = ''")
    deleted_count = cursor.rowcount
    
    return {
        "before": before, 
        "deleted": deleted_count, 
        "edges_source_deleted": edges_source_deleted,
        "edges_target_deleted": edges_target_deleted,
        "turns_fixed": turns_input_fixed + turns_contemplation_fixed + turns_output_fixed
    }

def enable_foreign_keys(conn):
    """Enable foreign key enforcement"""
    # Must be outside transaction usually, but let's try.
    # Actually, pragma foreign_keys is not transactional.
    conn.execute("PRAGMA foreign_keys = ON")
    fk_status = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    return fk_status

def verify_integrity(conn):
    """Run final integrity checks"""
    cursor = conn.cursor()
    
    orphans_source = cursor.execute("""
        SELECT COUNT(*) FROM memory_edges e 
        LEFT JOIN memory_nodes n ON e.source_id = n.id 
        WHERE n.id IS NULL
    """).fetchone()[0]
    
    orphans_target = cursor.execute("""
        SELECT COUNT(*) FROM memory_edges e
        LEFT JOIN memory_nodes n ON e.target_id = n.id
        WHERE n.id IS NULL
    """).fetchone()[0]
    
    ghosts = cursor.execute("SELECT COUNT(*) FROM memory_nodes WHERE text = '' OR summary = ''").fetchone()[0]
    
    bad_timestamps = cursor.execute("SELECT COUNT(*) FROM memory_nodes WHERE timestamp < 946684800000").fetchone()[0]
    
    fk_check = cursor.execute("PRAGMA foreign_key_check").fetchall()
    
    return {
        "orphans_source": orphans_source,
        "orphans_target": orphans_target,
        "ghosts": ghosts,
        "bad_timestamps": bad_timestamps,
        "fk_violations": len(fk_check)
    }

def main():
    logger.info("Starting NIMA Core Database Cleanup...")
    
    # 1. Backup
    backup_path = backup_database()
    
    deleted_log = {}
    
    conn = sqlite3.connect(DB_PATH)
    try:
        # Enable FKs first (before transaction)
        conn.execute("PRAGMA foreign_keys = ON")
        
        # Start transaction explicitly
        conn.execute("BEGIN TRANSACTION")
        
        # 2. Delete Orphaned Edges (Pre-existing)
        logger.info("Step 1: Deleting orphaned edges...")
        orphan_res = delete_orphaned_edges(conn, deleted_log)
        logger.info(f"Orphans: {orphan_res}")
        
        # 3. Fix Orphaned Turns (Pre-existing)
        logger.info("Step 2: Fixing orphaned turns...")
        turns_res = fix_orphaned_turns(conn, deleted_log)
        logger.info(f"Turns: {turns_res}")
        
        # 4. Delete Ghost Nodes (and their edges/turns)
        logger.info("Step 3: Deleting ghost nodes...")
        ghost_res = delete_ghost_nodes(conn, deleted_log)
        logger.info(f"Ghost Nodes: {ghost_res}")
        
        # 5. Fix Timestamps
        logger.info("Step 4: Fixing timestamps...")
        ts_res = fix_timestamps(conn)
        logger.info(f"Timestamps: {ts_res}")
        
        # 6. Check Foreign Keys status
        logger.info("Step 5: Checking foreign keys status...")
        fk_status = enable_foreign_keys(conn)
        logger.info(f"Foreign Keys Enabled: {fk_status}")
        
        # 7. Verify
        logger.info("Step 6: Verifying integrity...")
        verification = verify_integrity(conn)
        logger.info(f"Verification: {verification}")
        
        # Check if verification passed
        failed = False
        for k, v in verification.items():
            if v > 0:
                logger.error(f"Integrity check failed: {k} = {v}")
                failed = True
                
        if failed:
            logger.warning("Integrity check failed! Rolling back changes.")
            conn.rollback()
            sys.exit(1)
        
        # Commit
        conn.commit()
        logger.info("Cleanup successful. Changes committed.")
        
        # Save log
        log_path = DB_PATH.parent / f"cleanup_log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        with open(log_path, 'w') as f:
            json.dump(deleted_log, f, indent=2)
        logger.info(f"Deleted IDs log saved to {log_path}")
        
    except Exception as e:
        logger.error(f"Error during cleanup: {e}", exc_info=True)
        try:
            conn.rollback()
        except:
            pass
        sys.exit(1)
    finally:
        conn.close()

if __name__ == "__main__":
    main()
