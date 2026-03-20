#!/usr/bin/env python3
"""
Memory Quality Audit & Cleanup
==============================
Scans NIMA memories in graph.sqlite, identifies noise, and optionally cleans them.

Usage:
    python3 memory_audit.py scan          # Audit without changes
    python3 memory_audit.py clean         # Remove noise, backup first
    python3 memory_audit.py stats         # Quick stats

Author: Lilu & Melissa
Date: Feb 7, 2026
Updated: Mar 2026 — migrated from .pt to SQLite (graph.sqlite)
"""

import os
import sys
import sqlite3
import shutil
from datetime import datetime

# Primary DB location
NIMA_HOME = os.environ.get("NIMA_HOME", os.path.expanduser("~/.nima"))
DEFAULT_DB = os.path.join(NIMA_HOME, "memory", "graph.sqlite")

# Noise patterns to filter
NOISE_PATTERNS = [
    'exec completed',
    'command still running',
    'process exited',
    'process still running',
    'code 0)',
    'code 1)',
    'background task just completed',
    'background task "',
    'use process (list/poll/log',
]

TEST_SOURCES = ['Test', 'TestSystem', 'test']

MIN_CONTENT_LENGTH = 15  # Minimum meaningful content


def find_db() -> str:
    """Find graph.sqlite — check default location and nearby paths."""
    candidates = [
        DEFAULT_DB,
        os.path.join(NIMA_HOME, "graph.sqlite"),
        os.path.expanduser("~/.nima/memory/graph.sqlite"),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return DEFAULT_DB  # Return default even if missing (will error gracefully)


def is_noise(content: str, source: str) -> tuple:
    """Check if a memory is noise. Returns (is_noise, reason)."""
    if not content or not content.strip():
        return True, "empty"

    content_lower = content.lower()

    # System exec noise
    for pattern in NOISE_PATTERNS:
        if pattern in content_lower:
            return True, f"system_noise:{pattern[:20]}"

    # Test data
    if source in TEST_SOURCES:
        return True, "test_data"

    # Too short to be meaningful
    if len(content.strip()) < MIN_CONTENT_LENGTH:
        return True, "too_short"

    return False, "clean"


def load_memories(db_path: str) -> list:
    """Load memories from graph.sqlite memory_nodes table."""
    if not os.path.exists(db_path):
        print(f"No graph.sqlite found at {db_path}")
        return []

    conn = None
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, content, who, created_at FROM memory_nodes ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.OperationalError as e:
        print(f"Failed to query memory_nodes in {db_path}: {e}", file=sys.stderr)
        raise
    finally:
        if conn:
            conn.close()


def _classify_memories(memories: list) -> tuple:
    """Classify memories into noise/clean buckets and collect metadata.

    Returns (noise_count, clean_count, reasons, sources).
    """
    noise_count = 0
    clean_count = 0
    reasons = {}
    sources = {}

    for mem in memories:
        content = mem.get('content', '') or ''
        source = mem.get('who', 'unknown') or 'unknown'
        sources[source] = sources.get(source, 0) + 1

        noisy, reason = is_noise(content, source)
        if noisy:
            noise_count += 1
            reasons[reason] = reasons.get(reason, 0) + 1
        else:
            clean_count += 1

    return noise_count, clean_count, reasons, sources


def _print_audit_header(db_path: str, total: int, noise_count: int, clean_count: int) -> None:
    """Print the top-level audit summary."""
    print("📊 NIMA MEMORY QUALITY AUDIT")
    print(f"{'=' * 50}")
    print(f"Database: {db_path}")
    print(f"Total memories: {total}")
    try:
        print(f"✅ Clean: {clean_count} ({clean_count * 100 // total}%)")
        print(f"❌ Noise: {noise_count} ({noise_count * 100 // total}%)")
    except ZeroDivisionError:
        print(f"✅ Clean: {clean_count} (0%)")
        print(f"❌ Noise: {noise_count} (0%)")
    print()


def _print_audit_breakdown(reasons: dict, sources: dict) -> None:
    """Print noise-reason breakdown and source distribution."""
    if reasons:
        print("Noise breakdown:")
        for reason, count in sorted(reasons.items(), key=lambda x: -x[1]):
            print(f"  {reason}: {count}")
    print()
    print("Sources:")
    for src, count in sorted(sources.items(), key=lambda x: -x[1]):
        print(f"  {src}: {count}")


def scan_memories(db_path: str = None):
    """Scan all memories and report quality."""
    db_path = db_path or find_db()
    memories = load_memories(db_path)

    if not memories:
        print(f"No memories found in {db_path}")
        return 0

    noise_count, clean_count, reasons, sources = _classify_memories(memories)
    _print_audit_header(db_path, len(memories), noise_count, clean_count)
    _print_audit_breakdown(reasons, sources)

    return noise_count


def _backup_db(db_path: str) -> None:
    """Create a timestamped backup of *db_path* in the NIMA backups directory."""
    backup_dir = os.path.join(NIMA_HOME, "memory", "backups")
    os.makedirs(backup_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(backup_dir, f"graph_pre_cleanup_{timestamp}.sqlite")
    shutil.copy2(db_path, backup_path)
    print(f"💾 Backup saved: {backup_path}")


def _collect_noise_ids(memories: list) -> tuple:
    """Scan *memories* and return ``(noise_ids, removed_samples)``.

    ``noise_ids`` is a list of row IDs to delete.
    ``removed_samples`` is a list of ``(reason, source, content_preview)`` tuples.
    """
    noise_ids = []
    removed_samples = []
    for mem in memories:
        content = mem.get('content', '') or ''
        source = mem.get('who', 'unknown') or 'unknown'
        noisy, reason = is_noise(content, source)
        if noisy:
            noise_ids.append(mem['id'])
            removed_samples.append((reason, source, content[:80]))
    return noise_ids, removed_samples


def _delete_noise_rows(db_path: str, noise_ids: list) -> None:
    """Delete *noise_ids* from memory_nodes in batches (avoids SQLite 999-var limit)."""
    conn = sqlite3.connect(db_path)
    try:
        CHUNK_SIZE = 900
        for i in range(0, len(noise_ids), CHUNK_SIZE):
            chunk = noise_ids[i:i + CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))  # nosec: placeholders are parameterized, not user-controlled
            conn.execute(f"DELETE FROM memory_nodes WHERE id IN ({placeholders})", chunk)  # nosec: B608
        conn.commit()
    finally:
        conn.close()


def _purge_sparse_cache() -> None:
    """Delete the stale sparse index cache so it rebuilds with clean data."""
    cache_path = os.path.join(NIMA_HOME, "storage", "data", "sparse_index.pt")
    if os.path.exists(cache_path):
        try:
            os.remove(cache_path)
            print("🗑️  Deleted stale sparse index cache")
        except OSError as e:
            print(f"Error deleting sparse index cache: {e}", file=sys.stderr)


def _print_cleanup_report(original_count: int, noise_ids: list, removed_samples: list) -> None:
    """Print a cleanup summary and sample of removed memories."""
    cleaned_count = original_count - len(noise_ids)
    try:
        improvement_pct = len(noise_ids) * 100 // original_count
    except ZeroDivisionError:
        improvement_pct = 0

    print("\n🧹 CLEANUP COMPLETE")
    print(f"  Before: {original_count} memories")
    print(f"  Removed: {len(noise_ids)} noise memories")
    print(f"  After: {cleaned_count} clean memories")
    print(f"  Improvement: {improvement_pct}% noise removed")

    if removed_samples:
        print("\nRemoved samples:")
        for reason, source, content in removed_samples[:10]:
            print(f"  🗑️ [{reason}] {source}: {content}")


def clean_memories(db_path: str = None, backup: bool = True):
    """Remove noise memories from graph.sqlite."""
    db_path = db_path or find_db()

    if not os.path.exists(db_path):
        print(f"No graph.sqlite found at {db_path}")
        return

    if backup:
        _backup_db(db_path)

    memories = load_memories(db_path)
    if not memories:
        print("No memories found.")
        return

    noise_ids, removed_samples = _collect_noise_ids(memories)

    if not noise_ids:
        print("✅ No noise found — database is clean.")
        return

    _delete_noise_rows(db_path, noise_ids)
    _purge_sparse_cache()
    _print_cleanup_report(len(memories), noise_ids, removed_samples)


def quick_stats(db_path: str = None):
    """Quick memory stats."""
    db_path = db_path or find_db()

    if not os.path.exists(db_path):
        print(f"No graph.sqlite found at {db_path}")
        return

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        total = conn.execute("SELECT count(*) FROM memory_nodes").fetchone()[0]
        print("🧠 NIMA Quick Stats")
        print(f"  Database: {db_path}")
        print(f"  Memories: {total}")

        # Source breakdown
        rows = conn.execute(
            "SELECT who, count(*) as cnt FROM memory_nodes GROUP BY who ORDER BY cnt DESC LIMIT 5"
        ).fetchall()
        sources_str = ', '.join(f"{r['who'] or 'unknown'}:{r['cnt']}" for r in rows)
        print(f"  Top sources: {sources_str}")

        # Most recent
        latest = conn.execute(
            "SELECT created_at FROM memory_nodes ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if latest:
            print(f"  Last saved: {latest['created_at']}")

    except sqlite3.OperationalError as e:
        print(f"  Error: {e}")
    finally:
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: memory_audit.py [scan|clean|stats]")
        sys.exit(1)

    action = sys.argv[1]

    if action == "scan":
        scan_memories()
    elif action == "clean":
        clean_memories()
    elif action == "stats":
        quick_stats()
    else:
        print(f"Unknown action: {action}")
        print("Usage: memory_audit.py [scan|clean|stats]")
