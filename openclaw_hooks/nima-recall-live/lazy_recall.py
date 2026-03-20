#!/usr/bin/env python3
"""
NIMA Lazy Recall (v5.1 — Noise Filtering)
==========================================

Enterprise-grade recall with:
- Learned sparse projections (384D → 50,000D)
- Hybrid search (keyword + semantic + text)
- Noise filtering (auto-filters system output, exec logs, affect headers)
- Metadata stripping

Author: Extracted from nima_core/cli/recall.py + memory_audit.py
Ported: 2026-03-10
Updated: v5.1 — noise filtering added
"""

import sqlite3
import json
import sys
import os
import time
import numpy as np
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

# Try SparseRetriever first
try:
    from nima_core.cognition.sparse_retrieval import SparseRetriever
    HAS_SPARSE = True
    print("[lazy_recall] ✅ SparseRetriever", file=sys.stderr)
except ImportError:
    HAS_SPARSE = False

# Fallback HybridSearcher
try:
    from nima_core.storage.hybrid_search import HybridSearcher
    HAS_HYBRID = True
    print("[lazy_recall] ⚡ HybridSearcher", file=sys.stderr)
except ImportError:
    HAS_HYBRID = False

# Config
DEFAULT_DB = os.path.expanduser("~/.nima/memory/graph.sqlite")
MAX_RESULTS = 7
TIME_WINDOW_DAYS = 90

# Noise patterns to filter
NOISE_PATTERNS = [
    'command still running',
    'process exited with',
    'process still running',
    'read heartbeat',
    'affect state',
    'dynamic affect',
    'mood: balanced',
    '<media:audio>',
    'transcript:',
    'queued message',
    '[system:',
    'tool result',
    'pre-compaction',
    'exec failed',
    'exec completed',
    'background task',
    'heartbeat.ok',
    'no action needed',
]

MIN_CONTENT_LENGTH = 15

# Voyage API key - loaded lazily (only required when semantic search is used)
VOYAGE_KEY = os.environ.get("VOYAGE_API_KEY")

# Query cache
_query_cache: Dict[str, tuple] = {}

def get_cached(query: str) -> Optional[Dict]:
    if query in _query_cache:
        result, ts = _query_cache[query]
        if time.time() - ts < 300:
            return result
    return None

def cache(query: str, result: Dict):
    if len(_query_cache) >= 100:
        oldest = min(_query_cache.keys(), key=lambda k: _query_cache[k][1])
        del _query_cache[oldest]
    _query_cache[query] = (result, time.time())

def is_noise(content: str, source: str) -> tuple:
    """Check if memory is noise. Returns (is_noise, reason)."""
    if not content or not content.strip():
        return True, "empty"
    
    lower = content.lower()
    for p in NOISE_PATTERNS:
        if p in lower:
            return True, f"noise:{p}"
    
    if len(content.strip()) < MIN_CONTENT_LENGTH:
        return True, "too_short"
    
    return False, "clean"

def embed(text: str) -> Optional[np.ndarray]:
    """
    Get Voyage embedding for text.

    Requires VOYAGE_API_KEY env var. Raises RuntimeError if key is missing
    (only called in hybrid/semantic mode, not --fts-only).

    Args:
        text: Text to embed

    Returns:
        Embedding array or None if failed
    """
    if not VOYAGE_KEY:
        raise RuntimeError(
            "VOYAGE_API_KEY environment variable required for semantic search. "
            "Use --fts-only mode to skip embeddings."
        )
    try:
        import voyageai
        client = voyageai.Client(api_key=VOYAGE_KEY)
        result = client.embed([text[:500]], model="voyage-3-lite")
        return np.array(result.embeddings[0], dtype=np.float32)
    except Exception as e:
        print(f"[lazy_recall] Embedding failed. Operation: embed, Text: {text[:50]}, Exception: {type(e).__name__}: {e}", file=sys.stderr)
        return None

_AFFECT_MAP: Dict[str, str] = {
    'curiosity': 'SEEKING', 'anticipation': 'SEEKING',
    'anger': 'RAGE', 'frustration': 'RAGE',
    'fear': 'FEAR', 'anxiety': 'FEAR',
    'love': 'CARE', 'trust': 'CARE',
    'sadness': 'PANIC', 'grief': 'PANIC',
    'joy': 'PLAY', 'humor': 'PLAY',
}

_VALID_AFFECTS: frozenset = frozenset({'SEEKING', 'RAGE', 'FEAR', 'LUST', 'CARE', 'PANIC', 'PLAY'})


def _parse_em_entry(em: Any) -> tuple:
    """Return (emotion_str, intensity) from an emotion entry that may be a tuple or scalar."""
    if isinstance(em, tuple):
        return em
    return str(em), 0.1


def _accumulate_affect_from_em(em_field: Any, affect_bleed: Dict) -> None:
    """Accumulate affect bleed values from a single HybridSearcher emotion field."""
    if not isinstance(em_field, (list, dict)):
        return
    ems = em_field if isinstance(em_field, list) else [em_field]
    for em in ems:
        emotion, intensity = _parse_em_entry(em)
        affect = _AFFECT_MAP.get(str(emotion).lower())
        if affect:
            affect_bleed[affect] = affect_bleed.get(affect, 0) + intensity * 0.05


def _filter_hybrid_result(r: Dict, affect_bleed: Dict) -> Optional[Dict]:
    """
    Validate and convert a single HybridSearcher result to a memory entry.
    Returns None when the result should be discarded (noise or low score).
    Mutates affect_bleed in-place when emotional data is present.
    """
    content = r.get('content', '')
    source = r.get('source', 'unknown')

    is_n, reason = is_noise(content, source)
    if is_n:
        print(f"[lazy_recall] Filtered noise: {reason}", file=sys.stderr)
        return None

    score = r.get('weighted_score') or r.get('score', 0)
    if score < 0.35:
        return None

    _accumulate_affect_from_em(r.get('em'), affect_bleed)

    return {
        'turn_id': r.get('memory_id') or r.get('turn_id'),
        'timestamp': r.get('timestamp', 0),
        'score': score,
        'content': content,
        'who': r.get('who', ''),
        'source': source,
    }


def _normalize_scores(memories: List[Dict]) -> None:
    """Normalize memory scores to [0, 1] range in-place."""
    if not memories:
        return
    max_score = max(m['score'] for m in memories)
    if max_score > 0:
        for m in memories:
            m['score'] /= max_score


def _run_hybrid_search(query: str, max_results: int) -> Optional[Dict]:
    """
    Execute a HybridSearcher query and return a recall result dict.
    Returns None on failure so the caller can fall back to FTS5.
    """
    try:
        searcher = HybridSearcher()
        results = searcher.search(query, limit=max_results, combine=True)

        memories: List[Dict] = []
        affect_bleed: Dict = {}

        for r in results:
            entry = _filter_hybrid_result(r, affect_bleed)
            if entry is not None:
                memories.append(entry)

        _normalize_scores(memories)

        return {
            'memories': memories[:max_results],
            'affect_bleed': affect_bleed or None,
        }
    except Exception as e:
        print(
            f"[lazy_recall] Hybrid search failed. Operation: hybrid_search, "
            f"Query: {query[:50]}, Exception: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        return None


def lazy_recall(query: str, max_results: int = MAX_RESULTS, fts_only: bool = False) -> Dict:
    """Recall with noise filtering."""
    min_ts = int((datetime.now() - timedelta(days=TIME_WINDOW_DAYS)).timestamp() * 1000)

    cached = get_cached(query)
    if cached:
        return cached

    print(f"[lazy_recall] v5.1: '{query[:50]}'", file=sys.stderr)

    # Try HybridSearcher
    if 'HAS_HYBRID' in globals() and HAS_HYBRID and not fts_only:
        result = _run_hybrid_search(query, max_results)
        if result is not None:
            cache(query, result)
            return result

    # Fallback FTS5
    return fts5_only(query, max_results, min_ts)

def _normalise_row_timestamp(raw_ts: int) -> int:
    """Convert seconds-epoch to milliseconds if needed."""
    return raw_ts * 1000 if raw_ts < 10_000_000_000 else raw_ts


def _accumulate_affect_from_json(affect_json: Optional[str], affect_bleed: Dict) -> None:
    """Merge affect values from a JSON field string into affect_bleed (in-place)."""
    try:
        affect_data = json.loads(affect_json or '{}')
        for affect, val in affect_data.items():
            if affect in _VALID_AFFECTS:
                affect_bleed[affect] = affect_bleed.get(affect, 0) + val * 0.05
    except (json.JSONDecodeError, TypeError, AttributeError):
        pass


def _process_fts5_row(row: Any, min_ts: int, memories: List[Dict], affect_bleed: Dict) -> None:
    """
    Convert a single FTS5 result row into a memory entry and append it.
    Skips rows that are too old, noisy, or have no useful content.
    Mutates memories and affect_bleed in-place.
    """
    ts = _normalise_row_timestamp(row[1])
    if ts < min_ts:
        return

    content = row[2] or ''
    is_n, _reason = is_noise(content, row[3] or '')
    if is_n:
        return

    score = min(1.0, abs(row[5]) / 10.0) if row[5] else 0

    memories.append({
        'turn_id': row[0],
        'timestamp': ts,
        'score': score,
        'content': content[:500],
        'who': row[3] or '',
        'source': 'sqlite_fts5',
    })

    _accumulate_affect_from_json(row[4], affect_bleed)


def fts5_only(query: str, max_results: int, min_ts: int) -> Dict:
    """FTS5-only recall."""
    if not os.path.exists(DEFAULT_DB):
        return {'memories': [], 'affect_bleed': None}

    conn = None
    try:
        conn = sqlite3.connect(DEFAULT_DB, timeout=30.0)
        cursor = conn.execute("""
            SELECT n.turn_id, n.timestamp, n.text, n.who, n.affect_json, bm25(memory_fts) as rank
            FROM memory_fts
            JOIN memory_nodes n ON memory_fts.rowid = n.id
            WHERE memory_fts MATCH ?
            AND n.timestamp >= ?
            ORDER BY rank
            LIMIT ?
        """, (query, min_ts, max_results * 5))

        memories: List[Dict] = []
        affect_bleed: Dict = {}

        for row in cursor:
            _process_fts5_row(row, min_ts, memories, affect_bleed)

        conn.close()
        memories.sort(key=lambda x: x['score'], reverse=True)

        return {'memories': memories[:max_results], 'affect_bleed': affect_bleed or None}

    except Exception as e:
        print(
            f"[lazy_recall] FTS5 search failed. Operation: fts5_search, "
            f"Path: {DEFAULT_DB}, Exception: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        return {'memories': [], 'affect_bleed': None}
    finally:
        if conn:
            conn.close()

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('query', nargs='?')
    parser.add_argument('--top', type=int, default=7)
    parser.add_argument('--fts-only', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    
    if not args.query:
        parser.print_help()
        sys.exit(1)
    
    result = lazy_recall(args.query, max_results=args.top, fts_only=args.fts_only)
    if args.json:
        print(json.dumps(result))
    else:
        memories = result.get('memories', [])
        if memories:
            print(f"[NIMA RECALL — {len(memories)} memories]")
            for i, m in enumerate(memories, 1):
                print(f"  {i}. [{m.get('who','?')}] {m.get('content','')[:100]} ({m.get('score',0):.2f})")
        else:
            print("[NIMA RECALL — no memories]")
