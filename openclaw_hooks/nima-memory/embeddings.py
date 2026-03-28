#!/usr/bin/env python3
"""
NIMA Embedding System
=====================
Embeds memory nodes with nomic-embed-text via Ollama for semantic search.
Supports: embed single text, batch embed, cosine similarity search.

# EMBEDDING STANDARD: Use nima_core.embeddings — see docs/EMBEDDING_STANDARD.md

Usage:
  # Embed a single text
  python3 embeddings.py embed "some text here"

  # Backfill all un-embedded nodes (re-embeds stale 512D nodes too)
  python3 embeddings.py backfill [--batch-size 64]

  # Semantic search
  python3 embeddings.py search "feeling isolated and scared" [--top 5]

  # Stats
  python3 embeddings.py stats
"""

import os
import sqlite3
import sys
import time
from typing import Any, Dict, List, Optional

# ── Resolve nima_core on path ─────────────────────────────────────────────────
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_THIS_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nima_core.embeddings import (  # noqa: E402
    EMBEDDING_DIM,
    bytes_to_embedding,
    cosine_similarity,
    embed,
    embed_batch,
    embed_to_bytes,
)

GRAPH_DB = os.path.expanduser(os.environ.get("NIMA_DB_PATH", "~/.nima/memory/nima.db"))
BATCH_SIZE = 64
MAX_TEXT_CHARS = 2000


# ── Compat shims (used by other modules that call encode_vector / decode_vector) ──

def encode_vector(vec: List[float]) -> bytes:
    """Pack float list into bytes for SQLite BLOB storage."""
    return embed_to_bytes.__wrapped__(vec) if hasattr(embed_to_bytes, "__wrapped__") else _encode(vec)


def _encode(vec: List[float]) -> bytes:
    import struct
    return struct.pack(f"{len(vec)}f", *vec)


def decode_vector(blob: bytes) -> List[float]:
    """Unpack bytes back to float list."""
    return bytes_to_embedding(blob)


# ── DB helpers ────────────────────────────────────────────────────────────────

def ensure_embedding_columns(db: sqlite3.Connection) -> None:
    """Add embedding / embedding_dim columns if they don't exist."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(memory_nodes)").fetchall()}
    if "embedding" not in cols:
        db.execute("ALTER TABLE memory_nodes ADD COLUMN embedding BLOB DEFAULT NULL")
        print("✅ Added 'embedding' column to memory_nodes")
    if "embedding_dim" not in cols:
        db.execute("ALTER TABLE memory_nodes ADD COLUMN embedding_dim INTEGER DEFAULT NULL")
        print("✅ Added 'embedding_dim' column to memory_nodes")
    db.commit()


# ── Backfill ──────────────────────────────────────────────────────────────────

def backfill(batch_size: int = BATCH_SIZE, max_retries: int = 3) -> None:
    """Re-embed all nodes that are un-embedded or have stale 512D embeddings."""
    db: Optional[sqlite3.Connection] = None
    try:
        db = sqlite3.connect(GRAPH_DB, timeout=30.0)
        db.row_factory = sqlite3.Row
        ensure_embedding_columns(db)

        # Count stale (NULL or 512D) and already-current nodes
        total = db.execute(
            "SELECT COUNT(*) FROM memory_nodes "
            "WHERE embedding IS NULL OR embedding_dim IS NULL OR embedding_dim != 768"
        ).fetchone()[0]
        current = db.execute(
            "SELECT COUNT(*) FROM memory_nodes WHERE embedding_dim = 768"
        ).fetchone()[0]
        print(f"📊 {current} already at 768D, {total} stale/missing")

        if total == 0:
            print("✅ All nodes already embedded at 768D!")
            return

        processed = 0
        failed = 0
        start = time.time()

        while True:
            rows = db.execute(
                """
                SELECT id, text, summary
                FROM memory_nodes
                WHERE embedding IS NULL OR embedding_dim IS NULL OR embedding_dim != 768
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (batch_size,),
            ).fetchall()

            if not rows:
                break

            texts = [
                (r["summary"] if r["summary"] and len(r["summary"]) > 10 else r["text"] or "")[
                    :MAX_TEXT_CHARS
                ]
                for r in rows
            ]

            for attempt in range(1, max_retries + 1):
                try:
                    embeddings = embed_batch(texts)
                    db.execute("BEGIN TRANSACTION")
                    try:
                        for row, emb in zip(rows, embeddings):
                            import struct as _struct
                            blob = _struct.pack(f"{len(emb)}f", *emb)
                            db.execute(
                                "UPDATE memory_nodes SET embedding = ?, embedding_dim = ? WHERE id = ?",
                                (blob, EMBEDDING_DIM, row["id"]),
                            )
                        db.execute("COMMIT")
                    except Exception:
                        db.execute("ROLLBACK")
                        raise

                    processed += len(rows)
                    elapsed = time.time() - start
                    rate = processed / elapsed if elapsed > 0 else 0
                    print(f"  ... embedded {processed}/{total} ({rate:.0f}/s)")
                    break

                except Exception as exc:
                    if attempt < max_retries:
                        delay = min(2**attempt, 30)
                        print(f"  ⚠️  Attempt {attempt} failed, retry in {delay}s: {exc}")
                        time.sleep(delay)
                    else:
                        print(f"  ❌ Batch failed after {max_retries} attempts: {exc}")
                        failed += 1
                        break

        elapsed = time.time() - start
        print(f"\n✅ Backfill complete! {processed} nodes re-embedded in {elapsed:.1f}s")
        if failed:
            print(f"   ⚠️  {failed} batches skipped due to errors")
    except Exception as exc:
        print(f"❌ Fatal backfill error: {exc}", file=sys.stderr)
        raise
    finally:
        if db:
            try:
                db.close()
            except Exception:
                pass


# ── Search ────────────────────────────────────────────────────────────────────

def search(query: str, top_k: int = 5) -> List[Dict[str, Any]]:
    """Semantic search using nomic-embed-text embeddings (brute-force cosine)."""
    query_vec = embed(query[:MAX_TEXT_CHARS])

    db = sqlite3.connect(GRAPH_DB)
    db.row_factory = sqlite3.Row

    rows = db.execute(
        """
        SELECT id, layer, text, summary, who, timestamp, turn_id, affect_json, embedding
        FROM memory_nodes
        WHERE embedding IS NOT NULL AND embedding_dim = 768
        """
    ).fetchall()

    scored = []
    for r in rows:
        vec = bytes_to_embedding(r["embedding"])
        sim = cosine_similarity(query_vec, vec)
        scored.append((sim, r))

    scored.sort(key=lambda x: x[0], reverse=True)

    results = []
    for sim, r in scored[:top_k]:
        results.append(
            {
                "id": r["id"],
                "score": round(sim, 4),
                "layer": r["layer"],
                "who": r["who"],
                "summary": (r["summary"] or "")[:150],
                "turn_id": r["turn_id"],
                "timestamp": r["timestamp"],
            }
        )

    db.close()
    return results


def stats() -> None:
    """Show embedding stats."""
    db = sqlite3.connect(GRAPH_DB)
    total = db.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
    embedded = db.execute(
        "SELECT COUNT(*) FROM memory_nodes WHERE embedding IS NOT NULL"
    ).fetchone()[0]
    current_768 = db.execute(
        "SELECT COUNT(*) FROM memory_nodes WHERE embedding_dim = 768"
    ).fetchone()[0]
    stale = db.execute(
        "SELECT COUNT(*) FROM memory_nodes "
        "WHERE embedding IS NOT NULL AND (embedding_dim IS NULL OR embedding_dim != 768)"
    ).fetchone()[0]
    pct = (embedded / total * 100) if total > 0 else 0
    print("📊 Embedding Stats:")
    print(f"   Total nodes:     {total}")
    print(f"   Embedded:        {embedded} ({pct:.1f}%)")
    print(f"   Current (768D):  {current_768}")
    print(f"   Stale (512D):    {stale}")
    print(f"   Missing:         {total - embedded}")
    db.close()


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)

    cmd = sys.argv[1]

    if cmd == "backfill":
        bs = int(sys.argv[2]) if len(sys.argv) > 2 else BATCH_SIZE
        backfill(bs)
    elif cmd == "search":
        q = sys.argv[2] if len(sys.argv) > 2 else ""
        top = int(sys.argv[3]) if len(sys.argv) > 3 else 5
        for r in search(q, top):
            print(f"  [{r['score']:.3f}] [{r['who']}] {r['summary']}")
    elif cmd == "stats":
        stats()
    elif cmd == "embed":
        text = sys.argv[2] if len(sys.argv) > 2 else ""
        vec = embed(text)
        print(f"Dim: {len(vec)}")
    else:
        print(f"Unknown command: {cmd}")
        print(__doc__)
