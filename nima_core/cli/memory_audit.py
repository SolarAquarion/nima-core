#!/usr/bin/env python3
"""
Memory Quality Audit & Cleanup
==============================
Scans NIMA memories, identifies noise, and optionally cleans them.

Usage:
    python3 memory_audit.py scan          # Audit without changes
    python3 memory_audit.py clean         # Remove noise, backup first
    python3 memory_audit.py stats         # Quick stats

Author: Lilu & Melissa
Date: Feb 7, 2026
"""

import os
import sys
import torch
import shutil
import tempfile
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "storage", "data", "sessions")
BACKUP_DIR = os.path.join(BASE_DIR, "storage", "data", "backups")


def atomic_torch_save(data, path):
    """DB-3: Atomic save via temp file + os.replace."""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    os.close(fd)
    torch.save(data, tmp_path)
    os.replace(tmp_path, path)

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


def scan_memories(data_dir: str = DATA_DIR):
    """Scan all memories and report quality."""
    latest = os.path.join(data_dir, "latest.pt")
    if not os.path.exists(latest):
        print("No latest.pt found")
        return
    
    data = torch.load(latest, map_location='cpu', weights_only=False)
    state = data.get('state', {})
    memories = state.get('metadata', [])
    
    total = len(memories)
    noise_count = 0
    clean_count = 0
    reasons = {}
    sources = {}
    
    for mem in memories:
        content = mem.get('what', '') or mem.get('raw_text', '') or mem.get('context', '')
        source = mem.get('who', 'unknown')
        
        sources[source] = sources.get(source, 0) + 1
        
        noisy, reason = is_noise(content, source)
        if noisy:
            noise_count += 1
            reasons[reason] = reasons.get(reason, 0) + 1
        else:
            clean_count += 1
    
    print("📊 NIMA MEMORY QUALITY AUDIT")
    print(f"{'=' * 50}")
    print(f"Total memories: {total}")
    print(f"✅ Clean: {clean_count} ({clean_count*100//total}%)")
    print(f"❌ Noise: {noise_count} ({noise_count*100//total}%)")
    print()
    
    if reasons:
        print("Noise breakdown:")
        for reason, count in sorted(reasons.items(), key=lambda x: -x[1]):
            print(f"  {reason}: {count}")
    
    print()
    print("Sources:")
    for src, count in sorted(sources.items(), key=lambda x: -x[1]):
        print(f"  {src}: {count}")
    
    return noise_count


def clean_memories(data_dir: str = DATA_DIR, backup: bool = True):
    """Remove noise memories from latest.pt."""
    latest = os.path.join(data_dir, "latest.pt")
    if not os.path.exists(latest):
        print("No latest.pt found")
        return
    
    # Backup first
    if backup:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = os.path.join(BACKUP_DIR, f"latest_pre_cleanup_{timestamp}.pt")
        shutil.copy2(latest, backup_path)
        print(f"💾 Backup saved: {backup_path}")
    
    data = torch.load(latest, map_location='cpu', weights_only=False)
    state = data.get('state', {})
    memories = state.get('metadata', [])
    
    original_count = len(memories)
    cleaned = []
    removed = []
    
    for mem in memories:
        content = mem.get('what', '') or mem.get('raw_text', '') or mem.get('context', '')
        source = mem.get('who', 'unknown')
        
        noisy, reason = is_noise(content, source)
        if noisy:
            removed.append((reason, source, content[:80]))
        else:
            cleaned.append(mem)
    
    # Update state
    state['metadata'] = cleaned
    state['memory_count'] = len(cleaned)
    data['state'] = state
    
    # Save
    atomic_torch_save(data, latest)  # DB-3: Use atomic save
    
    # Delete stale cache so it rebuilds with clean data
    cache_path = os.path.join(BASE_DIR, "storage", "data", "cache", "sparse_index.pt")
    if os.path.exists(cache_path):
        os.remove(cache_path)
        print("🗑️  Deleted stale sparse index cache")
    
    print("\n🧹 CLEANUP COMPLETE")
    print(f"  Before: {original_count} memories")
    print(f"  Removed: {len(removed)} noise memories")
    print(f"  After: {len(cleaned)} clean memories")
    print(f"  Improvement: {len(removed)*100//original_count}% noise removed")
    
    if removed:
        print("\nRemoved samples:")
        for reason, source, content in removed[:10]:
            print(f"  🗑️ [{reason}] {source}: {content}")


def quick_stats(data_dir: str = DATA_DIR):
    """Quick memory stats."""
    latest = os.path.join(data_dir, "latest.pt")
    if not os.path.exists(latest):
        print("No latest.pt found")
        return
    
    data = torch.load(latest, map_location='cpu', weights_only=False)
    state = data.get('state', {})
    memories = state.get('metadata', [])
    
    print("🧠 NIMA Quick Stats")
    print(f"  Memories: {len(memories)}")
    print(f"  Last saved: {data.get('saved_at', 'unknown')}")
    
    # Source breakdown
    sources = {}
    for mem in memories:
        src = mem.get('who', 'unknown')
        sources[src] = sources.get(src, 0) + 1
    
    print(f"  Sources: {', '.join(f'{k}:{v}' for k,v in sorted(sources.items(), key=lambda x:-x[1])[:5])}")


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
