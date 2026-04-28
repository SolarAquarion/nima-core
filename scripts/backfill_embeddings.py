#!/usr/bin/env python3
"""
NIMA Embedding Backfill Script
================================
Re-embeds all memory_nodes where embedding_dim is NULL or != 768
(i.e. stale 512D Voyage embeddings or un-embedded nodes).

Uses nomic-embed-text via Ollama — the NIMA embedding standard.
See docs/EMBEDDING_STANDARD.md.

Usage:
    python3 scripts/backfill_embeddings.py [--db PATH] [--batch-size N] [--dry-run]

Options:
    --db PATH         Path to SQLite DB (default: NIMA_DB_PATH env var or ~/.nima/memory/nima.db)
    --batch-size N    Nodes per batch (default: 64)
    --dry-run         Show counts without modifying the DB
    --verbose         Print each batch
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import struct
import sys
import time

# ── Resolve nima_core on path ─────────────────────────────────────────────────
_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPTS_DIR, ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nima_core.config import _load_nima_dotenv  # noqa: E402
from nima_core.embeddings import EMBEDDING_DIM, embed_batch, is_ollama_available  # noqa: E402
from nima_core.storage import open_nima_db  # noqa: E402


_load_nima_dotenv()
DEFAULT_DB = os.path.expanduser(
    os.environ.get("NIMA_DB_PATH", "~/.nima/memory/nima.db")
)
MAX_TEXT_CHARS = 2000


def ensure_embedding_dim_column(conn: sqlite3.Connection) -> None:
    """Add embedding_dim column if not present (schema guard)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memory_nodes)").fetchall()}
    if "embedding_dim" not in cols:
        conn.execute("ALTER TABLE memory_nodes ADD COLUMN embedding_dim INTEGER DEFAULT NULL")
        conn.commit()
        print("✅ Added embedding_dim column")
    if "embedding" not in cols:
        conn.execute("ALTER TABLE memory_nodes ADD COLUMN embedding BLOB DEFAULT NULL")
        conn.commit()
        print("✅ Added embedding column")


def count_stale(conn: sqlite3.Connection) -> tuple[int, int]:
    """Return (stale_count, current_count)."""
    stale = conn.execute(
        "SELECT COUNT(*) FROM memory_nodes "
        "WHERE embedding IS NULL OR embedding_dim IS NULL OR embedding_dim != 768"
    ).fetchone()[0]
    current = conn.execute(
        "SELECT COUNT(*) FROM memory_nodes WHERE embedding_dim = 768"
    ).fetchone()[0]
    return stale, current


def backfill(
    db_path: str,
    batch_size: int = 64,
    dry_run: bool = False,
    verbose: bool = False,
    max_retries: int = 3,
) -> int:
    """
    Re-embed all stale nodes.

    Returns:
        Number of nodes re-embedded.
    """
    if not os.path.exists(db_path):
        print(f"❌ Database not found: {db_path}", file=sys.stderr)
        return 0

    _ollama_url = os.environ.get("NIMA_OLLAMA_BASE_URL", "http://localhost:11434")
    if not is_ollama_available():
        print(
            f"❌ Ollama is not reachable at {_ollama_url}. "
            "Start Ollama and ensure nomic-embed-text is pulled.",
            file=sys.stderr,
        )
        return 0

    conn = open_nima_db(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row

    try:
        ensure_embedding_dim_column(conn)
        stale, current = count_stale(conn)
        total = stale + current

        print(f"📊 Backfill report for: {db_path}")
        print(f"   Total nodes:     {total}")
        print(f"   Current (768D):  {current}")
        print(f"   Stale / missing: {stale}")

        if stale == 0:
            print("✅ Nothing to backfill — all embeddings are current.")
            return 0

        if dry_run:
            print(f"\n[dry-run] Would re-embed {stale} node(s) in batches of {batch_size}.")
            return 0

        processed = 0
        failed = 0
        start = time.time()

        while True:
            rows = conn.execute(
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

            if verbose:
                print(f"  Processing batch of {len(rows)} nodes …")

            for attempt in range(1, max_retries + 1):
                try:
                    embeddings = embed_batch(texts)

                    conn.execute("BEGIN TRANSACTION")
                    try:
                        for row, emb in zip(rows, embeddings):
                            blob = struct.pack(f"{len(emb)}f", *emb)
                            conn.execute(
                                "UPDATE memory_nodes SET embedding = ?, embedding_dim = ? WHERE id = ?",
                                (blob, EMBEDDING_DIM, row["id"]),
                            )
                        conn.execute("COMMIT")
                    except Exception:
                        conn.execute("ROLLBACK")
                        raise

                    processed += len(rows)
                    elapsed = time.time() - start
                    rate = processed / elapsed if elapsed > 0 else 0
                    print(f"  ✅ {processed}/{stale} re-embedded ({rate:.0f}/s)")
                    break

                except Exception as exc:
                    if attempt < max_retries:
                        delay = min(2**attempt, 30)
                        print(f"  ⚠️  Attempt {attempt} failed, retrying in {delay}s: {exc}")
                        time.sleep(delay)
                    else:
                        print(f"  ❌ Batch failed after {max_retries} attempts: {exc}")
                        failed += 1
                        break

        elapsed = time.time() - start
        print(f"\n🎉 Backfill complete: {processed} nodes in {elapsed:.1f}s")
        if failed:
            print(f"   ⚠️  {failed} batches skipped")

        final_stale, final_current = count_stale(conn)
        print(f"   Current (768D): {final_current}  |  Remaining stale: {final_stale}")
        return processed

    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill NIMA memory embeddings to 768D (nomic-embed-text via Ollama)"
    )
    parser.add_argument("--db", default=DEFAULT_DB, help="Path to SQLite DB")
    parser.add_argument("--batch-size", type=int, default=64, help="Nodes per batch")
    parser.add_argument("--dry-run", action="store_true", help="Show stats without writing")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    args = parser.parse_args()

    backfill(
        db_path=args.db,
        batch_size=args.batch_size,
        dry_run=args.dry_run,
        verbose=args.verbose,
    )


if __name__ == "__main__":
    main()
