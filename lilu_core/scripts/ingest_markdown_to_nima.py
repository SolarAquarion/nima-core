#!/usr/bin/env python3
"""
OpenClaw Markdown → NIMA Memory Ingestion
==========================================
Reads markdown files from workspace/memory/ and MEMORY.md,
extracts meaningful chunks, deduplicates against existing NIMA memories,
and adds new ones to latest.pt.

This makes the bridge BIDIRECTIONAL:
- NIMA → OpenClaw: sync_to_openclaw_memory.py (exports .pt → .md)
- OpenClaw → NIMA: THIS SCRIPT (imports .md → .pt)

Usage:
    python3 ingest_markdown_to_nima.py                  # Ingest all
    python3 ingest_markdown_to_nima.py --dry-run        # Preview only
    python3 ingest_markdown_to_nima.py --file memory/2026-02-06.md  # Single file

Author: Lilu
Date: February 6, 2026
"""

import os
import sys
import re
import json
import hashlib
import tempfile
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Set, Tuple, Optional

logger = logging.getLogger(__name__)

# Paths
WORKSPACE_DIR = Path(os.environ.get("LILU_WORKSPACE", str(Path.home() / ".openclaw" / "workspace")))
MEMORY_DIR = WORKSPACE_DIR / "memory"
MEMORY_MD = WORKSPACE_DIR / "MEMORY.md"
LILU_CORE_DIR = Path(os.environ.get("LILU_CORE_DIR", str(WORKSPACE_DIR / "lilu_core")))
SESSIONS_DIR = LILU_CORE_DIR / "storage" / "data" / "sessions"
LATEST_PT = SESSIONS_DIR / "latest.pt"

# Chunking config
MIN_CHUNK_LENGTH = 30       # Skip tiny fragments
MAX_CHUNK_LENGTH = 500      # Truncate very long chunks  
SIMILARITY_THRESHOLD = 0.7  # Jaccard similarity for dedup
DEFAULT_IMPORTANCE = 0.6    # Markdown memories are curated = higher importance


def extract_chunks_from_markdown(filepath: Path) -> List[Dict]:
    """
    Extract meaningful chunks from a markdown file.
    
    Strategy:
    - Split on ## headers (each section = a chunk)
    - Within sections, split on blank lines for long sections
    - Skip metadata lines, headers-only sections, code blocks
    - Preserve the source file and approximate timestamp
    """
    chunks = []
    
    try:
        text = filepath.read_text(encoding='utf-8')
    except (IOError, UnicodeDecodeError) as e:
        logger.warning(f"Cannot read {filepath}: {e}")
        return []
    
    filename = filepath.name
    
    # Try to extract date from filename (2026-02-06.md)
    date_match = re.match(r'(\d{4}-\d{2}-\d{2})', filename)
    file_date = date_match.group(1) if date_match else None
    
    # Determine who wrote this
    # Daily journals are written by Lilu about conversations
    who = "Lilu"
    source_type = "daily_journal"
    
    if filename == "MEMORY.md" or filepath == MEMORY_MD:
        source_type = "long_term_memory"
        who = "Lilu"
    elif "research" in filename.lower() or "archaeology" in filename.lower():
        source_type = "research_notes"
    elif "nima" in filename.lower():
        source_type = "technical_notes"
    elif "skills" in filename.lower() or "learning" in filename.lower():
        source_type = "learning_notes"
    
    # Split into sections by headers
    sections = re.split(r'\n(?=#{1,3} )', text)
    
    for section in sections:
        section = section.strip()
        if not section:
            continue
        
        # Extract header if present
        header = ""
        body = section
        header_match = re.match(r'^(#{1,3})\s+(.+?)$', section, re.MULTILINE)
        if header_match:
            header = header_match.group(2).strip()
            body = section[header_match.end():].strip()
        
        # Skip empty sections, TOC-like headers, metadata-only
        if not body or len(body) < MIN_CHUNK_LENGTH:
            continue
        
        # Skip code-only sections
        if body.count('```') >= 2 and len(body.replace('```', '').strip()) < 30:
            continue
        
        # Skip if it's just a list of file paths or technical noise
        lines = [l.strip() for l in body.split('\n') if l.strip()]
        if all(l.startswith('- ') and '/' in l for l in lines):
            continue  # File listing
        
        # Clean the body
        # Remove code blocks (keep descriptions, not code)
        body_clean = re.sub(r'```[\s\S]*?```', '[code block]', body)
        # Remove inline code
        body_clean = re.sub(r'`[^`]+`', '', body_clean)
        # Remove markdown formatting
        body_clean = re.sub(r'\*\*([^*]+)\*\*', r'\1', body_clean)
        body_clean = re.sub(r'\*([^*]+)\*', r'\1', body_clean)
        # Remove image links
        body_clean = re.sub(r'!\[.*?\]\(.*?\)', '', body_clean)
        # Remove links but keep text
        body_clean = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', body_clean)
        # Collapse whitespace
        body_clean = re.sub(r'\n{3,}', '\n\n', body_clean).strip()
        
        if len(body_clean) < MIN_CHUNK_LENGTH:
            continue
        
        # Truncate if too long
        what = body_clean[:MAX_CHUNK_LENGTH]
        if len(body_clean) > MAX_CHUNK_LENGTH:
            what = what.rsplit(' ', 1)[0] + '...'
        
        # Build the memory entry
        chunk = {
            "who": who,
            "what": what,
            "importance": DEFAULT_IMPORTANCE,
            "timestamp": file_date or datetime.now().isoformat(),
            "context": f"markdown:{source_type}:{filename}",
            "source_file": filename,
            "section_header": header,
        }
        
        # Boost importance for certain content
        what_lower = what.lower()
        if any(kw in what_lower for kw in ['important', 'critical', 'decision', 'lesson', 'remember']):
            chunk["importance"] = 0.8
        if any(kw in what_lower for kw in ['david', 'melissa', 'family']):
            chunk["importance"] = max(chunk["importance"], 0.7)
        if source_type == "long_term_memory":
            chunk["importance"] = max(chunk["importance"], 0.75)
        
        chunks.append(chunk)
    
    return chunks


def compute_text_fingerprint(text: str) -> str:
    """Compute a normalized fingerprint for deduplication."""
    # Normalize: lowercase, strip punctuation, collapse whitespace
    normalized = re.sub(r'[^\w\s]', '', text.lower())
    normalized = re.sub(r'\s+', ' ', normalized).strip()
    return hashlib.md5(normalized[:200].encode()).hexdigest()


def jaccard_similarity(text1: str, text2: str) -> float:
    """Compute Jaccard similarity between two texts (word-level)."""
    words1 = set(text1.lower().split())
    words2 = set(text2.lower().split())
    
    if not words1 or not words2:
        return 0.0
    
    intersection = words1 & words2
    union = words1 | words2
    
    return len(intersection) / len(union)


def deduplicate(new_chunks: List[Dict], existing_memories: List[Dict]) -> Tuple[List[Dict], int]:
    """
    Deduplicate new chunks against existing NIMA memories.
    
    Uses two-stage dedup:
    1. Exact fingerprint match (fast, catches identical content)
    2. Jaccard similarity (catches paraphrases / overlapping content)
    
    Returns:
        (unique_chunks, num_duplicates)
    """
    # Build fingerprint set from existing memories
    existing_fingerprints: Set[str] = set()
    existing_texts: List[str] = []
    
    for mem in existing_memories:
        what = mem.get("what", "")
        if what:
            existing_fingerprints.add(compute_text_fingerprint(what))
            existing_texts.append(what)
    
    unique = []
    duplicates = 0
    
    for chunk in new_chunks:
        what = chunk["what"]
        fp = compute_text_fingerprint(what)
        
        # Stage 1: Exact fingerprint match
        if fp in existing_fingerprints:
            duplicates += 1
            continue
        
        # Stage 2: Jaccard similarity against recent existing memories
        # (Only check last 200 for speed — most dupes are recent)
        is_dupe = False
        for existing_text in existing_texts[-200:]:
            sim = jaccard_similarity(what, existing_text)
            if sim > SIMILARITY_THRESHOLD:
                is_dupe = True
                break
        
        if is_dupe:
            duplicates += 1
            continue
        
        # Also dedup against other new chunks
        is_internal_dupe = False
        for prev in unique:
            sim = jaccard_similarity(what, prev["what"])
            if sim > SIMILARITY_THRESHOLD:
                is_internal_dupe = True
                break
        
        if is_internal_dupe:
            duplicates += 1
            continue
        
        # Unique! Add to results and tracking sets
        existing_fingerprints.add(fp)
        existing_texts.append(what)
        unique.append(chunk)
    
    return unique, duplicates


def ingest_to_nima(chunks: List[Dict], dry_run: bool = False) -> int:
    """
    Add chunks to NIMA's latest.pt.
    
    Returns number of memories added.
    """
    import torch
    
    if not LATEST_PT.exists():
        logger.error(f"latest.pt not found at {LATEST_PT}")
        return 0
    
    # Load existing
    data = torch.load(LATEST_PT, weights_only=False, map_location='cpu')
    metadata = data.get("state", {}).get("metadata", [])
    
    before_count = len(metadata)
    
    # Deduplicate
    unique_chunks, num_dupes = deduplicate(chunks, metadata)
    
    print(f"📊 Dedup: {len(chunks)} candidates → {len(unique_chunks)} unique, {num_dupes} duplicates skipped")
    
    if dry_run:
        print(f"\n🔍 DRY RUN — Would add {len(unique_chunks)} memories:")
        for i, chunk in enumerate(unique_chunks[:20], 1):
            print(f"  {i}. [{chunk['who']}] {chunk['what'][:80]}...")
            print(f"     source={chunk['context']}, importance={chunk['importance']:.1f}")
        if len(unique_chunks) > 20:
            print(f"  ... and {len(unique_chunks) - 20} more")
        return 0
    
    # Add unique chunks to metadata
    for chunk in unique_chunks:
        metadata.append({
            "who": chunk["who"],
            "what": chunk["what"],
            "importance": chunk["importance"],
            "timestamp": chunk["timestamp"],
            "context": chunk["context"],
            "fe_reason": "markdown_ingestion",
            "fe_score": chunk["importance"],
            "affect": None,
            "valence": 0,
            "arousal": 0.5,
            "v2": ["markdown_bridge"],
        })
    
    # Update state
    data["state"]["metadata"] = metadata
    data["state"]["memory_count"] = len(metadata)
    data["state"]["timestamp"] = datetime.now().isoformat()
    
    # Atomic save
    LATEST_PT.parent.mkdir(parents=True, exist_ok=True)
    _tf = tempfile.NamedTemporaryFile(dir=LATEST_PT.parent, suffix='.tmp', delete=False)
    tmp = _tf.name
    _tf.close()
    torch.save(data, tmp)
    os.replace(tmp, LATEST_PT)
    
    after_count = len(metadata)
    print(f"✅ Added {after_count - before_count} memories to NIMA ({before_count} → {after_count})")
    
    return after_count - before_count


def main():
    import argparse
    
    parser = argparse.ArgumentParser(description="Ingest OpenClaw markdown into NIMA")
    parser.add_argument("--dry-run", "-n", action="store_true", help="Preview without writing")
    parser.add_argument("--file", "-f", type=Path, help="Ingest a single file")
    parser.add_argument("--include-export", action="store_true", 
                        help="Include nima_memories_export.md (usually skip to avoid circular)")
    args = parser.parse_args()
    
    print("=" * 60)
    print("📥 OpenClaw Markdown → NIMA Memory Ingestion")
    print("=" * 60)
    
    # Collect files to process
    files_to_process = []
    
    if args.file:
        target = args.file if args.file.is_absolute() else WORKSPACE_DIR / args.file
        if target.exists():
            files_to_process.append(target)
        else:
            print(f"❌ File not found: {target}")
            sys.exit(1)
    else:
        # All markdown files in memory/
        if MEMORY_DIR.exists():
            for f in sorted(MEMORY_DIR.glob("*.md")):
                # Skip the NIMA export (circular!) and integration docs
                if not args.include_export and f.name == "nima_memories_export.md":
                    continue
                if f.name == "openclaw-memory-integration.md":
                    continue
                if f.name == "nima-integration-audit.md":
                    continue
                files_to_process.append(f)
        
        # Also MEMORY.md (curated long-term memory)
        if MEMORY_MD.exists():
            files_to_process.append(MEMORY_MD)
    
    print(f"\n📁 Files to process: {len(files_to_process)}")
    for f in files_to_process:
        print(f"   {f.name}")
    
    # Extract chunks from all files
    all_chunks = []
    for filepath in files_to_process:
        chunks = extract_chunks_from_markdown(filepath)
        print(f"   📄 {filepath.name}: {len(chunks)} chunks extracted")
        all_chunks.extend(chunks)
    
    print(f"\n📊 Total chunks extracted: {len(all_chunks)}")
    
    if not all_chunks:
        print("⚠️ No chunks to ingest")
        return
    
    # Ingest
    added = ingest_to_nima(all_chunks, dry_run=args.dry_run)
    
    if not args.dry_run and added > 0:
        print(f"\n💡 Run `openclaw memory index` to update search index")
    
    print("\n✅ Done!")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
