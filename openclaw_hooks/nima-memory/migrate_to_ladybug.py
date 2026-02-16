#!/usr/bin/env python3.13
"""
NIMA Memory - SQLite to LadybugDB Migration
============================================

Secure batch migration with proper parameterization and transaction handling.

Usage:
  python3 migrate_to_ladybug.py --batch-size 500
  python3 migrate_to_ladybug.py --reset  # Start from beginning
  python3 migrate_to_ladybug.py --dry-run  # Preview without changes
  python3 migrate_to_ladybug.py --verify  # Verify existing migration

Security Features:
  - Parameterized Cypher queries (NO f-string interpolation)
  - Explicit transaction boundaries (BEGIN/COMMIT/ROLLBACK)
  - Idempotent MERGE operations (safe to re-run)
  - Checkpoint persistence (resume on failure)
  - Resource cleanup (try/finally)
  - Verification step

Author: Lilu (Security hardened by subagent)
Date: 2026-02-15
"""

import sqlite3
import json
import sys
import os
import time
from pathlib import Path
from typing import Optional, Dict, List, Any, Tuple
import argparse
from contextlib import contextmanager

# Paths
NIMA_HOME = Path.home() / ".nima" / "memory"
SQLITE_DB = NIMA_HOME / "graph.sqlite"
LADYBUG_DB = NIMA_HOME / "ladybug.lbug"
MIGRATION_LOG = NIMA_HOME / "migration.log"
STATE_FILE = NIMA_HOME / "migration.state"

# Defaults
DEFAULT_BATCH_SIZE = 500
MAX_RETRIES = 3
RETRY_BACKOFF = [1, 5, 15]  # seconds


class MigrationStats:
    """Track migration progress and performance metrics."""
    
    def __init__(self):
        self.total_nodes = 0
        self.migrated_nodes = 0
        self.failed_batches = 0
        self.retries = 0
        self.start_time = time.time()
        self.batch_times: List[float] = []
    
    def elapsed(self) -> float:
        return time.time() - self.start_time
    
    def avg_batch_time(self) -> float:
        return sum(self.batch_times) / len(self.batch_times) if self.batch_times else 0
    
    def eta(self, remaining_batches: int) -> Optional[float]:
        avg = self.avg_batch_time()
        if avg == 0:
            return None
        return avg * remaining_batches
    
    def summary(self) -> str:
        elapsed = self.elapsed()
        rate = self.migrated_nodes / elapsed if elapsed > 0 else 0
        return (
            f"Migrated: {self.migrated_nodes}/{self.total_nodes} nodes | "
            f"Failed batches: {self.failed_batches} | "
            f"Retries: {self.retries} | "
            f"Rate: {rate:.1f} nodes/sec | "
            f"Elapsed: {elapsed:.1f}s"
        )


def log_migration(message: str, level: str = "INFO"):
    """Log migration progress to console and file."""
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    log_line = f"[{timestamp}] [{level}] {message}"
    print(log_line)
    
    try:
        NIMA_HOME.mkdir(parents=True, exist_ok=True)
        with open(MIGRATION_LOG, "a") as f:
            f.write(log_line + "\n")
    except Exception as e:
        print(f"[WARN] Could not write to log file: {e}")


def save_state(offset: int, stats: Optional[MigrationStats] = None):
    """Save current progress for resume capability."""
    try:
        state = {
            "offset": offset,
            "timestamp": time.time(),
            "migrated": stats.migrated_nodes if stats else offset,
        }
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        log_migration(f"Failed to save state: {e}", "WARN")


def load_state() -> Tuple[int, Dict[str, Any]]:
    """Load last successful offset and metadata."""
    if not STATE_FILE.exists():
        return 0, {}
    try:
        with open(STATE_FILE, "r") as f:
            data = json.load(f)
            return data.get("offset", 0), data
    except Exception as e:
        log_migration(f"Failed to load state: {e}", "WARN")
        return 0, {}


def clear_state():
    """Remove state file to start fresh."""
    if STATE_FILE.exists():
        STATE_FILE.unlink()
        log_migration("State file cleared", "INFO")


def check_ladybug_available() -> bool:
    """Check if LadybugDB is installed."""
    try:
        import real_ladybug
        return True
    except ImportError:
        return False


def get_sqlite_stats() -> Dict[str, Any]:
    """Get statistics from source SQLite database."""
    if not SQLITE_DB.exists():
        raise FileNotFoundError(f"SQLite database not found: {SQLITE_DB}")
    
    db = sqlite3.connect(str(SQLITE_DB))
    try:
        total_nodes = db.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
        try:
            total_turns = db.execute("SELECT COUNT(*) FROM memory_turns").fetchone()[0]
        except sqlite3.OperationalError:
            total_turns = 0
            
        layers = db.execute(
            "SELECT layer, COUNT(*) FROM memory_nodes GROUP BY layer"
        ).fetchall()
        db_size = SQLITE_DB.stat().st_size
    finally:
        db.close()
    
    return {
        "nodes": total_nodes,
        "turns": total_turns,
        "layers": dict(layers),
        "size_bytes": db_size,
        "size_mb": round(db_size / (1024 * 1024), 2)
    }


@contextmanager
def transaction(conn):
    """
    Context manager for explicit transaction handling.
    
    Usage:
        with transaction(conn):
            conn.execute(query, params)
    
    Commits on success, rolls back on exception.
    """
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass  # Rollback may fail if connection is broken
        raise


def prepare_batch_data(nodes: List[tuple]) -> List[Dict[str, Any]]:
    """
    Prepare batch data for safe parameterized insertion.
    
    All values are sanitized and typed appropriately.
    """
    batch_data = []
    for node in nodes:
        (node_id, timestamp, layer, text, summary, who, affect_json,
         session_key, conversation_id, turn_id, fe_score, created_at) = node
        
        # Sanitize and type-check all values
        item = {
            "id": int(node_id) if node_id is not None else 0,
            "timestamp": float(timestamp) if timestamp is not None else 0.0,
            "layer": str(layer or ""),
            "text": str(text or "")[:2000],  # Truncate to prevent size issues
            "summary": str(summary or "")[:500],
            "who": str(who or "unknown"),
            "affect_json": str(affect_json or "{}"),
            "session_key": str(session_key or ""),
            "conversation_id": str(conversation_id or ""),
            "turn_id": str(turn_id or ""),
            "fe_score": float(fe_score) if fe_score is not None else 0.5
        }
        batch_data.append(item)
    
    return batch_data


def migrate_batch(
    source_db: sqlite3.Connection,
    target_db: Any,
    offset: int,
    batch_size: int,
    dry_run: bool = False
) -> int:
    """
    Migrate a batch using parameterized UNWIND for atomicity and security.
    
    SECURITY: Uses $batch parameter instead of f-string interpolation.
    This prevents Cypher injection attacks.
    """
    # Fetch batch from SQLite
    cursor = source_db.execute("""
        SELECT id, timestamp, layer, text, summary, who, affect_json, 
               session_key, conversation_id, turn_id, fe_score, created_at
        FROM memory_nodes
        ORDER BY id
        LIMIT ? OFFSET ?
    """, (batch_size, offset))
    
    nodes = cursor.fetchall()
    
    if not nodes:
        return 0
    
    if dry_run:
        log_migration(f"DRY RUN: Would migrate {len(nodes)} nodes (offset {offset})", "DEBUG")
        return len(nodes)
    
    # Prepare batch data
    batch_data = prepare_batch_data(nodes)
    
    # SECURE Cypher Query using parameterized $batch
    # NO f-string interpolation of user data!
    query = """
    UNWIND $batch AS row
    MERGE (n:MemoryNode {id: row.id})
    ON CREATE SET
        n.timestamp = row.timestamp,
        n.layer = row.layer,
        n.text = row.text,
        n.summary = row.summary,
        n.who = row.who,
        n.affect_json = row.affect_json,
        n.session_key = row.session_key,
        n.conversation_id = row.conversation_id,
        n.turn_id = row.turn_id,
        n.fe_score = row.fe_score,
        n.migrated_at = timestamp()
    ON MATCH SET
        n.timestamp = row.timestamp,
        n.layer = row.layer,
        n.text = row.text,
        n.summary = row.summary,
        n.who = row.who,
        n.affect_json = row.affect_json,
        n.session_key = row.session_key,
        n.conversation_id = row.conversation_id,
        n.turn_id = row.turn_id,
        n.fe_score = row.fe_score,
        n.updated_at = timestamp()
    """
    
    # Execute with explicit transaction and parameterized query
    with transaction(target_db):
        target_db.execute(query, {"batch": batch_data})
    
    return len(nodes)


def migrate_with_retry(
    source_db: sqlite3.Connection,
    target_db: Any,
    offset: int,
    batch_size: int,
    stats: MigrationStats,
    dry_run: bool = False
) -> bool:
    """
    Migrate a batch with retry logic and exponential backoff.
    """
    for attempt in range(MAX_RETRIES):
        try:
            batch_start = time.time()
            count = migrate_batch(source_db, target_db, offset, batch_size, dry_run)
            batch_time = time.time() - batch_start
            
            stats.batch_times.append(batch_time)
            stats.migrated_nodes += count
            
            # Save checkpoint on success
            if not dry_run and count > 0:
                save_state(offset + count, stats)
            
            if attempt > 0:
                stats.retries += attempt
                log_migration(f"Batch succeeded on retry {attempt + 1}", "INFO")
            
            return True
            
        except Exception as e:
            if attempt < MAX_RETRIES - 1:
                backoff = RETRY_BACKOFF[attempt]
                log_migration(f"Batch failed ({e}). Retrying in {backoff}s...", "WARN")
                time.sleep(backoff)
            else:
                log_migration(f"Batch failed permanently: {e}", "ERROR")
                stats.failed_batches += 1
                return False
    
    return False


def verify_migration(source_db: sqlite3.Connection, target_db: Any) -> Tuple[bool, Dict[str, Any]]:
    """
    Verify migration integrity by comparing source and target counts.
    
    Returns (success, details_dict)
    """
    log_migration("Running verification...", "INFO")
    
    # Count source nodes
    source_count = source_db.execute(
        "SELECT COUNT(*) FROM memory_nodes"
    ).fetchone()[0]
    
    # Count target nodes
    result = target_db.execute(
        "MATCH (n:MemoryNode) RETURN count(n) as count"
    )
    # Handle different result formats
    if hasattr(result, 'fetchone'):
        target_count = result.fetchone()[0]
    elif hasattr(result, '__iter__'):
        for row in result:
            target_count = row[0] if isinstance(row, (list, tuple)) else row.get('count', 0)
            break
    else:
        target_count = 0
    
    # Sample verification: check a few random nodes
    sample_ids = source_db.execute(
        "SELECT id FROM memory_nodes ORDER BY RANDOM() LIMIT 5"
    ).fetchall()
    
    samples_verified = 0
    for (node_id,) in sample_ids:
        result = target_db.execute(
            "MATCH (n:MemoryNode {id: $id}) RETURN n.id",
            {"id": node_id}
        )
        if result:
            samples_verified += 1
    
    details = {
        "source_count": source_count,
        "target_count": target_count,
        "match": source_count == target_count,
        "samples_checked": len(sample_ids),
        "samples_verified": samples_verified,
    }
    
    success = details["match"] and samples_verified == len(sample_ids)
    
    if success:
        log_migration(f"✓ Verification PASSED: {target_count} nodes migrated correctly", "INFO")
    else:
        log_migration(
            f"✗ Verification FAILED: source={source_count}, target={target_count}, "
            f"samples={samples_verified}/{len(sample_ids)}", 
            "ERROR"
        )
    
    return success, details


def run_migration(
    batch_size: int = DEFAULT_BATCH_SIZE,
    dry_run: bool = False,
    reset: bool = False,
    verify_only: bool = False
) -> MigrationStats:
    """
    Main migration orchestrator with proper resource management.
    """
    stats = MigrationStats()
    log_migration("=" * 60)
    log_migration("NIMA Memory Migration: SQLite → LadybugDB (Security Hardened)")
    log_migration("=" * 60)
    
    # Pre-flight checks
    if not dry_run and not check_ladybug_available():
        log_migration("LadybugDB (real_ladybug) not installed. Install with: pip install real-ladybug", "ERROR")
        sys.exit(1)
    
    source_stats = get_sqlite_stats()
    stats.total_nodes = source_stats["nodes"]
    log_migration(f"Source: {stats.total_nodes} nodes, {source_stats['size_mb']} MB", "INFO")
    log_migration(f"Layers: {source_stats['layers']}", "INFO")
    
    # Handle reset
    if reset:
        clear_state()
    
    # Determine start offset
    start_offset, state_meta = load_state()
    if start_offset > 0 and not reset:
        log_migration(f"Resuming from checkpoint: offset={start_offset}", "INFO")
        stats.migrated_nodes = state_meta.get("migrated", start_offset)
    
    # Resource management with try/finally
    source_db: Optional[sqlite3.Connection] = None
    target_db = None
    
    try:
        source_db = sqlite3.connect(str(SQLITE_DB))
        
        if not dry_run:
            import real_ladybug as lb
            lbug = lb.Database(str(LADYBUG_DB))
            target_db = lb.Connection(lbug)
            
            # Initialize vector extension if available
            try:
                target_db.execute("LOAD VECTOR")
            except Exception:
                pass
        
        # Verify-only mode
        if verify_only:
            if target_db is None:
                log_migration("Cannot verify in dry-run mode", "ERROR")
                sys.exit(1)
            success, details = verify_migration(source_db, target_db)
            return stats
        
        # Main migration loop
        offset = start_offset
        batch_count = 0
        total_batches = (stats.total_nodes - start_offset + batch_size - 1) // batch_size
        
        log_migration(f"Starting migration: {total_batches} batches of {batch_size}", "INFO")
        
        while offset < stats.total_nodes:
            batch_count += 1
            remaining = total_batches - batch_count + 1
            
            # Progress reporting
            pct = (offset / stats.total_nodes * 100) if stats.total_nodes > 0 else 0
            eta = stats.eta(remaining)
            eta_str = f", ETA: {eta:.0f}s" if eta else ""
            log_migration(
                f"Batch {batch_count}/{total_batches} | Offset {offset} | {pct:.1f}%{eta_str}",
                "INFO"
            )
            
            success = migrate_with_retry(
                source_db, target_db, offset, batch_size, stats, dry_run
            )
            
            if not success:
                log_migration(f"Migration stopped at offset {offset} due to failures", "ERROR")
                break
            
            offset += batch_size
        
        # Run verification after migration completes
        if not dry_run and target_db and stats.failed_batches == 0:
            verify_migration(source_db, target_db)
        
    finally:
        # Guaranteed cleanup
        if source_db is not None:
            try:
                source_db.close()
            except Exception as e:
                log_migration(f"Error closing source DB: {e}", "WARN")
        
        if target_db is not None:
            try:
                target_db.close()
            except Exception as e:
                log_migration(f"Error closing target DB: {e}", "WARN")
    
    # Final summary
    log_migration("=" * 60)
    log_migration(stats.summary(), "INFO")
    log_migration("=" * 60)
    
    return stats


def main():
    parser = argparse.ArgumentParser(
        description="Migrate NIMA memories from SQLite to LadybugDB",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --dry-run              # Preview migration
  %(prog)s --batch-size 200       # Smaller batches for constrained systems
  %(prog)s --reset                # Start fresh (ignore checkpoint)
  %(prog)s --verify               # Verify existing migration
        """
    )
    parser.add_argument(
        "--batch-size", "-b",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Nodes per batch (default: {DEFAULT_BATCH_SIZE})"
    )
    parser.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Preview migration without making changes"
    )
    parser.add_argument(
        "--reset", "-r",
        action="store_true",
        help="Ignore checkpoint and start from beginning"
    )
    parser.add_argument(
        "--verify", "-v",
        action="store_true",
        help="Verify migration integrity only"
    )
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Use config defaults (same as no args)"
    )
    
    args = parser.parse_args()
    
    try:
        stats = run_migration(
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            reset=args.reset,
            verify_only=args.verify
        )
        
        # Exit code based on success
        if stats.failed_batches > 0:
            sys.exit(1)
        
    except FileNotFoundError as e:
        log_migration(str(e), "ERROR")
        sys.exit(2)
    except KeyboardInterrupt:
        print("\nMigration interrupted by user.")
        log_migration("Migration interrupted by user", "WARN")
        sys.exit(130)
    except Exception as e:
        log_migration(f"Unexpected error: {e}", "ERROR")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
