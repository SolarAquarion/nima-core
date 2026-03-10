#!/usr/bin/env python3
"""
Deep Memory Cleanup — All Three Stores
=======================================
Cleans noise from:
1. ~/.nima/memory/graph.sqlite (nima-core active DB)
2. lilu_core/storage/data/knowledge_graph.db (old DB)  
3. lilu_core/storage/data/sessions/latest.pt (NIMA sparse memories)

Author: Lilu
Date: 2026-02-17
"""

import sqlite3
import os
import shutil
import tempfile
import signal
from pathlib import Path
from datetime import datetime
from typing import Any

WORKSPACE = Path.home() / ".openclaw" / "workspace"
LILU_CORE = WORKSPACE / "lilu_core"

# All three stores
NIMA_CORE_DB = Path.home() / ".nima" / "memory" / "graph.sqlite"
OLD_DB = LILU_CORE / "storage" / "data" / "knowledge_graph.db"
LATEST_PT = LILU_CORE / "storage" / "data" / "sessions" / "latest.pt"


def atomic_torch_save(data: Any, path: Path, timeout: int = 30) -> None:
    """
    DB-3: Atomic save via temp file + os.replace with timeout.
    
    Args:
        data: Data to save (torch-compatible)
        path: Destination file path
        timeout: Maximum time in seconds to wait for I/O (default: 30)
        
    Raises:
        TimeoutError: If file I/O exceeds timeout
        IOError: If file cannot be written
    """
    path = Path(path)
    
    def timeout_handler(signum: int, frame: Any) -> None:
        raise TimeoutError(f"File write timeout: {path}")
    
    old_handler = signal.signal(signal.SIGALRM, timeout_handler)
    signal.alarm(timeout)
    
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        os.close(fd)
        import torch
        torch.save(data, tmp_path)
        os.replace(tmp_path, path)
    except TimeoutError as e:
        print(f"[deep_memory_cleanup] File write timeout. Operation: atomic_save, Path: {path}, Exception: {type(e).__name__}: {e}")
        raise
    except IOError as e:
        print(f"[deep_memory_cleanup] File write failed. Operation: atomic_save, Path: {path}, Exception: {type(e).__name__}: {e}")
        raise
    finally:
        signal.alarm(0)  # Cancel alarm
        signal.signal(signal.SIGALRM, old_handler)  # Restore handler

# Noise patterns
NOISE_TEXT_PATTERNS = [
    "Read HEARTBEAT.md if it exists",
    "HEARTBEAT_OK",
    "HEARTBEAT",
    "heartbeat",
    "Pre-compaction memory flush",
    "[NIMA RECALL",
    "AFFECT STATE",
    "[Dynamic affect",
    "GatewayRestart:",
    "Queued announce messages",
    "background task",
    "exec completed",
    "process exited",
    "command still running",
    "NO_REPLY",
    "[Historical context:",
    "doctorHint",
    "Run: openclaw doctor",
]

# Contemplation-specific noise (heartbeat mechanics)
CONTEMPLATION_NOISE = [
    "read the HEARTBEAT.md",
    "read HEARTBEAT.md",
    "heartbeat poll",
    "hygiene check",
    "heartbeat check",
    "another heartbeat",
    "Nothing needs attention",
    "Quiet hours",
    "Nothing new.",
    "Check progress.",
    "Same.",
    "Heartbeat.",
]

def backup(path, label):
    """Create timestamped backup."""
    if not path.exists():
        return
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = path.parent / f"{path.stem}_backup_{ts}{path.suffix}"
    shutil.copy2(path, backup_path)
    print(f"  💾 Backup: {backup_path.name}")


def is_noise(text):
    """Check if text matches noise patterns."""
    if not text or not text.strip():
        return True
    for p in NOISE_TEXT_PATTERNS:
        if p in text:
            return True
    return False


def is_contemplation_noise(text):
    """Check if contemplation text is heartbeat mechanics."""
    if not text or not text.strip():
        return True
    text_lower = text.lower().strip()
    for p in CONTEMPLATION_NOISE:
        if p.lower() in text_lower:
            return True
    return False


def is_one_word_noise(text, layer):
    """Check if text is a low-value one-word/short response."""
    if not text:
        return True
    stripped = text.strip()
    if len(stripped) <= 3:  # Empty or single char
        return True
    
    # Short contemplation entries are always noise
    if layer == "contemplation" and len(stripped) <= 20:
        return True
    
    # Very short input/output - check against known noise
    if len(stripped) <= 15:
        noise_shorts = {
            "yes", "no", "ok", "sure", "thanks", "thank you",
            "got it", "same.", "this is a", "nothing new.",
            "check progress.", "heartbeat.", "quiet hours.",
        }
        if stripped.lower().rstrip(".!?") in noise_shorts:
            return True
    
    return False


def clean_nima_core_db(dry_run: bool = True, timeout: int = 30) -> int:
    """
    Clean ~/.nima/memory/graph.sqlite with timeout.
    
    Args:
        dry_run: If True, only analyze without making changes
        timeout: Maximum time in seconds for database operations (default: 30)
        
    Returns:
        Number of items that would be/were removed
    """
    if not NIMA_CORE_DB.exists():
        print("  ⚠️ graph.sqlite not found, skipping")
        return 0
    
    if not dry_run:
        backup(NIMA_CORE_DB, "nima-core")
    
    db = None
    try:
        db = sqlite3.connect(str(NIMA_CORE_DB), timeout=timeout)
        # DB-1: Enable foreign key enforcement
        db.execute("PRAGMA foreign_keys = ON")
        db.row_factory = sqlite3.Row
    
    total = db.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
    
    # Find all noise node IDs
    noise_ids = set()
    orphan_turn_ids = set()
    
    # DB-9: Add LIMIT to prevent unbounded query
    rows = db.execute("SELECT id, text, layer, turn_id FROM memory_nodes LIMIT 10000").fetchall()
    
    for r in rows:
        text = r["text"] or ""
        layer = r["layer"]
        
        # Check various noise types
        if is_noise(text):
            noise_ids.add(r["id"])
            orphan_turn_ids.add(r["turn_id"])
            continue
        
        if layer == "contemplation" and is_contemplation_noise(text):
            noise_ids.add(r["id"])
            continue
        
        if is_one_word_noise(text, layer):
            noise_ids.add(r["id"])
            continue
    
    # Find turns where ALL nodes are noise (remove entire turn)
    full_noise_turns = set()
    for turn_id in orphan_turn_ids:
        turn_nodes = db.execute(
            "SELECT id FROM memory_nodes WHERE turn_id = ?", (turn_id,)
        ).fetchall()
        if all(n["id"] in noise_ids for n in turn_nodes):
            full_noise_turns.add(turn_id)
            for n in turn_nodes:
                noise_ids.add(n["id"])
    
    # Dedup: find duplicate input texts, keep newest
    dupes = db.execute("""
        SELECT text, COUNT(*) as c, MAX(id) as keep_id 
        FROM memory_nodes WHERE layer='input' AND LENGTH(TRIM(text)) > 15
        GROUP BY text HAVING c > 1
    """).fetchall()
    
    dup_ids = set()
    for d in dupes:
        dup_nodes = db.execute(
            "SELECT id FROM memory_nodes WHERE layer='input' AND text = ? AND id != ?",
            (d["text"], d["keep_id"])
        ).fetchall()
        for n in dup_nodes:
            dup_ids.add(n["id"])
    
    all_remove = noise_ids | dup_ids
    
    print(f"  Total nodes: {total:,}")
    print(f"  Noise nodes: {len(noise_ids):,}")
    print(f"  Duplicate nodes: {len(dup_ids):,}")
    print(f"  Full noise turns: {len(full_noise_turns):,}")
    print(f"  → Removing: {len(all_remove):,} ({len(all_remove)/total*100:.1f}%)")
    print(f"  → Keeping: {total - len(all_remove):,}")
    
    if not dry_run and all_remove:
        # Delete in batches
        id_list = list(all_remove)
        batch_size = 500
        for i in range(0, len(id_list), batch_size):
            batch = id_list[i:i+batch_size]
            placeholders = ",".join("?" * len(batch))
            
            # Delete edges referencing these nodes
            db.execute(f"DELETE FROM memory_edges WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders})", batch + batch)
            
            # Delete FTS entries
            db.execute(f"""
                DELETE FROM memory_fts WHERE rowid IN ({placeholders})
            """, batch)
            
            # Delete nodes
            db.execute(f"DELETE FROM memory_nodes WHERE id IN ({placeholders})", batch)
        
        # Delete orphaned turns
        if full_noise_turns:
            for tid in full_noise_turns:
                db.execute("DELETE FROM memory_turns WHERE turn_id = ?", (tid,))
        
        db.commit()
        db.execute("VACUUM")
        print("  ✅ Cleaned!")
    
    except Exception as e:
        print(f"  [deep_memory_cleanup] Database operation failed. Operation: clean_nima_core_db, Path: {NIMA_CORE_DB}, Exception: {type(e).__name__}: {e}")
        raise
    finally:
        if db:
            db.close()
    
    return len(all_remove)


def clean_old_db(dry_run: bool = True, timeout: int = 30) -> int:
    """
    Clean lilu_core/storage/data/knowledge_graph.db with timeout.
    
    Args:
        dry_run: If True, only analyze without making changes
        timeout: Maximum time in seconds for database operations (default: 30)
        
    Returns:
        Number of items that would be/were removed
    """
    if not OLD_DB.exists():
        print("  ⚠️ knowledge_graph.db not found, skipping")
        return 0
    
    if not dry_run:
        backup(OLD_DB, "old-db")
    
    db = None
    try:
        db = sqlite3.connect(str(OLD_DB), timeout=timeout)
        # DB-1: Enable foreign key enforcement
        db.execute("PRAGMA foreign_keys = ON")
    
    total = db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
    
    # Count noise
    noise_count = 0
    for pattern in NOISE_TEXT_PATTERNS:
        c = db.execute("SELECT COUNT(*) FROM episodes WHERE content LIKE ?", (f"%{pattern}%",)).fetchone()[0]
        noise_count += c
    
    # Count duplicates
    dup_count = db.execute("""
        SELECT SUM(c - 1) FROM (
            SELECT COUNT(*) as c FROM episodes GROUP BY content HAVING c > 1
        )
    """).fetchone()[0] or 0
    
    print(f"  Total episodes: {total:,}")
    print(f"  Noise entries: {noise_count:,}")
    print(f"  Duplicate entries: {dup_count:,}")
    print(f"  → Estimated removal: {noise_count + dup_count:,}")
    
    if not dry_run:
        # Remove noise
        for pattern in NOISE_TEXT_PATTERNS:
            db.execute("DELETE FROM episodes WHERE content LIKE ?", (f"%{pattern}%",))
        
        # Dedup (keep oldest)
        db.execute("""
            DELETE FROM episodes WHERE id NOT IN (
                SELECT MIN(id) FROM episodes GROUP BY content
            )
        """)
        
        remaining = db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        db.commit()
        db.execute("VACUUM")
        print(f"  ✅ Cleaned! {remaining:,} remaining")
    
    except Exception as e:
        print(f"  [deep_memory_cleanup] Database operation failed. Operation: clean_old_db, Path: {OLD_DB}, Exception: {type(e).__name__}: {e}")
        raise
    finally:
        if db:
            db.close()
    
    return noise_count + dup_count


def clean_latest_pt(dry_run: bool = True, timeout: int = 30) -> int:
    """
    Clean lilu_core/storage/data/sessions/latest.pt with timeout.
    
    Args:
        dry_run: If True, only analyze without making changes
        timeout: Maximum time in seconds to wait for I/O operations (default: 30)
        
    Returns:
        Number of items that would be/were removed
        
    Raises:
        TimeoutError: If file I/O exceeds timeout
    """
    if not LATEST_PT.exists():
        print("  ⚠️ latest.pt not found, skipping")
        return 0
    
    try:
        import torch
    except ImportError:
        print("  ⚠️ torch not available, skipping latest.pt")
        return 0
    
    def timeout_handler(signum: int, frame: Any) -> None:
        raise TimeoutError(f"File I/O timeout: {LATEST_PT}")
    
    old_handler = signal.signal(signal.SIGALRM, timeout_handler)
    signal.alarm(timeout)
    
    try:
        if not dry_run:
            backup(LATEST_PT, "latest-pt")
        
        data = torch.load(str(LATEST_PT), weights_only=False)
    except TimeoutError as e:
        print(f"  [deep_memory_cleanup] File I/O timeout. Operation: load_latest_pt, Path: {LATEST_PT}, Exception: {type(e).__name__}: {e}")
        raise
    except Exception as e:
        print(f"  [deep_memory_cleanup] File load failed. Operation: load_latest_pt, Path: {LATEST_PT}, Exception: {type(e).__name__}: {e}")
        raise
    finally:
        signal.alarm(0)  # Cancel alarm
        signal.signal(signal.SIGALRM, old_handler)  # Restore handler
    meta = data.get("state", {}).get("metadata", [])
    vectors = data.get("state", {}).get("vectors")
    
    total = len(meta)
    
    # Filter
    clean_meta = []
    clean_indices = []
    removed = 0
    
    seen_texts = set()
    
    for i, m in enumerate(meta):
        what = m.get("what", "")
        
        # Skip noise
        if is_noise(what):
            removed += 1
            continue
        
        # Skip short noise
        if len(what.strip()) <= 10:
            removed += 1
            continue
        
        # Dedup
        key = what[:200].strip()
        if key in seen_texts:
            removed += 1
            continue
        seen_texts.add(key)
        
        clean_meta.append(m)
        clean_indices.append(i)
    
    print(f"  Total memories: {total:,}")
    print(f"  Removing: {removed:,} ({removed/total*100:.1f}%)")
    print(f"  Keeping: {len(clean_meta):,}")
    
    if not dry_run:
        data["state"]["metadata"] = clean_meta
        
        # Also filter vectors if they exist and match
        if vectors is not None and hasattr(vectors, 'shape'):
            if vectors.shape[0] == total:
                import numpy as np
                if isinstance(vectors, torch.Tensor):
                    data["state"]["vectors"] = vectors[clean_indices]
                elif isinstance(vectors, np.ndarray):
                    data["state"]["vectors"] = vectors[clean_indices]
                print("  ✅ Vectors filtered to match")
            else:
                print(f"  ⚠️ Vector count mismatch ({vectors.shape[0]} vs {total}), keeping as-is")
        
        atomic_torch_save(data, LATEST_PT, timeout=timeout)  # DB-3: Use atomic save with timeout
        print("  ✅ Cleaned!")
    
    return removed


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Deep NIMA memory cleanup")
    parser.add_argument("--apply", action="store_true", help="Apply changes (default: dry run)")
    args = parser.parse_args()
    
    dry_run = not args.apply
    
    print("🧹 DEEP MEMORY CLEANUP")
    print("=" * 50)
    print(f"Mode: {'DRY RUN' if dry_run else '⚡ LIVE'}")
    print()
    
    total_removed = 0
    
    # 1. NIMA-Core DB (active)
    print("1️⃣  NIMA-Core graph.sqlite (ACTIVE)")
    total_removed += clean_nima_core_db(dry_run)
    print()
    
    # 2. Old knowledge_graph.db
    print("2️⃣  Old knowledge_graph.db (LEGACY)")
    total_removed += clean_old_db(dry_run)
    print()
    
    # 3. latest.pt (NIMA sparse)
    print("3️⃣  NIMA sparse memories (latest.pt)")
    total_removed += clean_latest_pt(dry_run)
    print()
    
    print("=" * 50)
    print(f"Total items to remove: {total_removed:,}")
    
    if dry_run:
        print("\n💡 Run with --apply to execute cleanup")
    else:
        print("\n✅ All stores cleaned!")


if __name__ == "__main__":
    main()
