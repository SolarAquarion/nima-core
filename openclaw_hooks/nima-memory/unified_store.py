#!/usr/bin/env python3
"""
Unified SQLite storage for NIMA Memory.
Called from index.js via execPython (argv[1] = path to JSON temp file).

Replaces the inline Python script in index.js and the LadybugDB dual-write.
Stores memory turns to unified SQLite with:
  - memory_nodes (text, who, layer, affect, embedding, etc.)
  - memories_vec  (vector index via sqlite-vec, populated at store time)
  - memory_edges  (input->contemplation->output flow)
  - memory_turns  (turn grouping)
  - memory_fts    (auto-populated by SQLite triggers)

# EMBEDDING STANDARD: Use nima_core.embeddings — see docs/EMBEDDING_STANDARD.md

Author: Lilu
Date: 2026-04-04
"""
import sys
import json
import os
import time

# ── Resolve nima_core on path ─────────────────────────────────────────────────
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_THIS_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

MAX_TEXT_LENGTH = 2000
MAX_SUMMARY_LENGTH = 500


def _get_embedding(text: str):
    """Generate embedding via nomic-embed-text (Ollama). Returns bytes blob or None."""
    if not text or not text.strip():
        return None
    try:
        from nima_core.embeddings import embed_to_bytes
        return embed_to_bytes(text[:MAX_TEXT_LENGTH])
    except Exception as exc:
        print(f"[unified_store] Embedding failed (non-fatal): {exc}", file=sys.stderr)
        return None


def _resolve_db_path(data: dict) -> str:
    """Resolve the database path from data or nima_core config."""
    # Prefer explicit db_path from caller (index.js passes GRAPH_DB)
    db_path = data.get("db_path")
    if db_path and os.path.exists(db_path):
        return db_path

    # Fallback to nima_core canonical path
    try:
        from nima_core.config import NIMA_DB_PATH
        p = str(NIMA_DB_PATH)
        if os.path.exists(p):
            return p
    except ImportError:
        pass

    # Last resort: env var
    return os.path.expanduser(
        os.environ.get("NIMA_DB_PATH",
                        os.environ.get("NIMA_SQLITE_DB", "~/.nima/memory/nima.db"))
    )


def _insert_memory_vec_safe(conn, memory_id: int, embedding_blob: bytes):
    """Insert into memories_vec via nima_core helper, with fallback."""
    try:
        from nima_core.storage.unified_db import insert_memory_vec
        insert_memory_vec(conn, memory_id, embedding_blob)
    except ImportError:
        # Fallback: direct insert if unified_db unavailable
        try:
            conn.execute(
                "INSERT OR REPLACE INTO memories_vec (memory_id, embedding) VALUES (?, ?)",
                (memory_id, embedding_blob),
            )
        except Exception:
            # memories_vec table may not exist (sqlite-vec not loaded)
            pass
    except Exception as exc:
        print(f"[unified_store] memories_vec insert failed (non-fatal): {exc}",
              file=sys.stderr)


def truncate(text: str, max_len: int) -> str:
    """Truncate text to max length."""
    if not text:
        return ""
    return text[:max_len] if len(text) <= max_len else text[:max_len - 3] + "..."


def store_memory(data_file: str) -> bool:
    """
    Store a memory turn to unified SQLite.

    Reads JSON from *data_file* (written by index.js), inserts three
    memory_nodes (input / contemplation / output), edges, a turn record,
    and — when an embedding can be generated — a memories_vec row.

    Stdout protocol (consumed by index.js):
        stored:<input_id>,<contemplation_id>,<output_id>

    Args:
        data_file: Path to JSON file with memory data

    Returns:
        True on success
    """
    import sqlite3

    # ── Parse input ───────────────────────────────────────────────────────
    try:
        with open(data_file, "r") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        print(f"error:invalid JSON in data file: {e}", file=sys.stderr)
        return False
    except FileNotFoundError:
        print(f"error:data file not found: {data_file}", file=sys.stderr)
        return False

    db_path = _resolve_db_path(data)
    if not os.path.exists(db_path):
        print(f"error:database not found at {db_path}", file=sys.stderr)
        return False

    # ── Connect with WAL ──────────────────────────────────────────────────
    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")

        timestamp = data.get("timestamp", int(time.time() * 1000))
        turn_id = data.get("turn_id", f"turn_{timestamp}")
        affect_json = data.get("affect_json", "{}")
        session_key = data.get("session_key", "")
        conversation_id = data.get("conversation_id", "")
        fe_score = data.get("fe_score", 0.5)

        # Ensure embedding_dim column exists (migration guard)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(memory_nodes)").fetchall()}
        if "embedding_dim" not in cols:
            conn.execute(
                "ALTER TABLE memory_nodes ADD COLUMN embedding_dim INTEGER DEFAULT NULL"
            )
        has_conversation_id = "conversation_id" in cols

        # ── BEGIN TRANSACTION ─────────────────────────────────────────────
        conn.execute("BEGIN TRANSACTION")

        layers = [
            ("input", data["input"], data["input"].get("who", "unknown")),
            ("contemplation", data["contemplation"], "self"),
            ("output", data["output"], "self"),
        ]

        node_ids = []
        embedding_pairs = []  # (node_id, blob) for memories_vec

        for layer, content, who in layers:
            text = truncate(content.get("text", ""), MAX_TEXT_LENGTH)
            summary = truncate(content.get("summary", ""), MAX_SUMMARY_LENGTH)

            # Generate embedding for output layer (most searchable)
            embedding_blob = _get_embedding(text) if layer == "output" else None
            embedding_dim = 768 if embedding_blob is not None else None

            if has_conversation_id:
                cur = conn.execute(
                    """INSERT INTO memory_nodes
                        (timestamp, layer, text, summary, who, affect_json,
                         session_key, conversation_id, turn_id, fe_score,
                         embedding, embedding_dim)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (timestamp, layer, text, summary, who, affect_json,
                     session_key, conversation_id, turn_id, fe_score,
                     embedding_blob, embedding_dim),
                )
            else:
                cur = conn.execute(
                    """INSERT INTO memory_nodes
                        (timestamp, layer, text, summary, who, affect_json,
                         session_key, turn_id, fe_score,
                         embedding, embedding_dim)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (timestamp, layer, text, summary, who, affect_json,
                     session_key, turn_id, fe_score,
                     embedding_blob, embedding_dim),
                )

            node_id = cur.lastrowid
            node_ids.append(node_id)

            if embedding_blob is not None:
                embedding_pairs.append((node_id, embedding_blob))

        input_id, contemp_id, output_id = node_ids

        # ── Edges: input -> contemplation -> output ───────────────────────
        conn.execute(
            "INSERT INTO memory_edges (source_id, target_id, relation, weight) "
            "VALUES (?, ?, 'triggered', 1.0)",
            (input_id, contemp_id),
        )
        conn.execute(
            "INSERT INTO memory_edges (source_id, target_id, relation, weight) "
            "VALUES (?, ?, 'produced', 1.0)",
            (contemp_id, output_id),
        )
        conn.execute(
            "INSERT INTO memory_edges (source_id, target_id, relation, weight) "
            "VALUES (?, ?, 'responded_to', 1.0)",
            (output_id, input_id),
        )

        # ── Turn record ──────────────────────────────────────────────────
        conn.execute(
            """INSERT OR IGNORE INTO memory_turns
                (turn_id, input_node_id, contemplation_node_id,
                 output_node_id, timestamp, affect_json)
                VALUES (?, ?, ?, ?, ?, ?)""",
            (turn_id, input_id, contemp_id, output_id, timestamp, affect_json),
        )

        # ── COMMIT main transaction ──────────────────────────────────────
        conn.commit()

        # ── Populate memories_vec (outside transaction — non-fatal) ──────
        for mem_id, emb_blob in embedding_pairs:
            try:
                _insert_memory_vec_safe(conn, mem_id, emb_blob)
                conn.commit()
            except Exception as vec_err:
                print(
                    f"[unified_store] memories_vec insert failed for node {mem_id} "
                    f"(non-fatal): {vec_err}",
                    file=sys.stderr,
                )

        # ── Success protocol ─────────────────────────────────────────────
        print(f"stored:{input_id},{contemp_id},{output_id}")
        print(
            f"[unified_store] Stored turn {turn_id}: nodes {node_ids}",
            file=sys.stderr,
        )
        return True

    except Exception as e:
        print(f"error:{e}", file=sys.stderr)
        import traceback
        traceback.print_exc(file=sys.stderr)
        try:
            conn.rollback()
        except Exception:
            pass
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def health_check() -> dict:
    """Check unified SQLite health."""
    import sqlite3

    try:
        from nima_core.config import NIMA_DB_PATH
        db_path = str(NIMA_DB_PATH)
    except ImportError:
        db_path = os.path.expanduser(
            os.environ.get("NIMA_DB_PATH", "~/.nima/memory/nima.db")
        )

    if not os.path.exists(db_path):
        return {"ok": False, "error": f"database not found at {db_path}"}

    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")

        node_count = conn.execute(
            "SELECT count(*) FROM memory_nodes"
        ).fetchone()[0]
        edge_count = conn.execute(
            "SELECT count(*) FROM memory_edges"
        ).fetchone()[0]

        conn.close()

        return {
            "ok": True,
            "stats": {
                "nodes": node_count,
                "edges": edge_count,
                "db_path": db_path,
                "db_size_mb": round(os.path.getsize(db_path) / (1024 * 1024), 2),
            },
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: unified_store.py <data_file.json> | health", file=sys.stderr)
        sys.exit(1)

    if sys.argv[1] == "health":
        print(json.dumps(health_check(), indent=2))
        sys.exit(0)

    success = store_memory(sys.argv[1])
    sys.exit(0 if success else 1)
