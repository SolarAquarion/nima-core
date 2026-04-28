#!/usr/bin/env python3
"""
Dream Database Operations
==========================
Database access layer for dream consolidation system.

Handles:
  - Table creation and schema management
  - Memory loading from multiple table formats
  - Insight/pattern/session persistence
  - Query helpers for historical data

Author: Lilu / nima-core
"""

from __future__ import annotations

import json
import sqlite3
import logging
from nima_core.storage.open import open_nima_db
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, List

from nima_core.config import NIMA_DREAM_MAX_MEMORIES

__all__ = [
    "ensure_tables",
    "load_memories",
    "load_sqlite_turns",
    "open_connection",
    "MAX_MEMORIES",
    "MIN_IMPORTANCE",
]

logger = logging.getLogger(__name__)


def _dict_row_factory(cursor, row):
    """Driver-agnostic row factory with stable dict output."""
    desc = getattr(cursor, "description", None)
    if not desc:
        raise ValueError("Row factory missing cursor.description")
    cols = [col[0] for col in desc]
    if len(cols) != len(row):
        raise ValueError(f"Row/column length mismatch: cols={len(cols)} row={len(row)}")
    return {cols[i]: row[i] for i in range(len(cols))}

# ── Constants ─────────────────────────────────────────────────────────────────
MAX_MEMORIES = NIMA_DREAM_MAX_MEMORIES
MIN_IMPORTANCE = 0.2


# ── Database Connection ────────────────────────────────────────────────────────

def open_connection(db_path: Path) -> sqlite3.Connection:
    """Open a database connection with driver-agnostic dict rows."""
    conn = open_nima_db(db_path)
    conn.row_factory = _dict_row_factory
    return conn


# ── Table Management ───────────────────────────────────────────────────────────

def ensure_tables(conn: sqlite3.Connection) -> None:
    """Ensure dream consolidation tables exist in the database."""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS nima_insights (
        id          TEXT PRIMARY KEY,
        type        TEXT,
        content     TEXT NOT NULL,
        confidence  REAL DEFAULT 0.5,
        sources     TEXT,
        domains     TEXT,
        timestamp   TEXT,
        importance  REAL DEFAULT 0.5,
        bot_name    TEXT
    );

    CREATE TABLE IF NOT EXISTS nima_patterns (
        id          TEXT PRIMARY KEY,
        name        TEXT,
        description TEXT,
        occurrences INTEGER DEFAULT 1,
        domains     TEXT,
        examples    TEXT,
        first_seen  TEXT,
        last_seen   TEXT,
        strength    REAL DEFAULT 0.5,
        bot_name    TEXT
    );

    CREATE TABLE IF NOT EXISTS nima_dream_runs (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id          TEXT,
        started_at          TEXT,
        ended_at            TEXT,
        hours               INTEGER,
        memories_processed  INTEGER,
        patterns_found      INTEGER,
        insights_generated  INTEGER,
        top_domains         TEXT,
        dominant_emotion    TEXT,
        narrative           TEXT,
        bot_name            TEXT
    );

    CREATE TABLE IF NOT EXISTS dream_vectors (
        session_id TEXT PRIMARY KEY,
        vector BLOB NOT NULL,
        created_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS somni_consolidation_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        phase TEXT NOT NULL,
        started_at INTEGER NOT NULL,
        ended_at INTEGER,
        memories_scored INTEGER DEFAULT 0,
        memories_selected INTEGER DEFAULT 0,
        memories_reactivated INTEGER DEFAULT 0,
        memories_integrated INTEGER DEFAULT 0,
        memories_stabilized INTEGER DEFAULT 0,
        uncertainty_threshold REAL,
        dream_memories_generated INTEGER DEFAULT 0,
        hebbian_edges_strengthened INTEGER DEFAULT 0,
        bot_name TEXT
    );

    CREATE TABLE IF NOT EXISTS dream_memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_cluster TEXT NOT NULL,
        text TEXT NOT NULL,
        embedding BLOB,
        uncertainty REAL DEFAULT 0.3,
        layer TEXT DEFAULT 'dream',
        created_at INTEGER NOT NULL,
        consolidation_session TEXT,
        strength REAL DEFAULT 0.6
    );
    """)
    conn.commit()


# ── Memory Loading ─────────────────────────────────────────────────────────────

def load_memories(conn: sqlite3.Connection, hours: int) -> List[Dict]:
    """
    Load memories from the memories table within the specified time window.

    Handles both ISO string timestamps (traditional) and integer milliseconds
    timestamps.

    Args:
        conn: Database connection
        hours: Number of hours to look back

    Returns:
        List of memory dictionaries
    """
    since_iso = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    since_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - (hours * 3600 * 1000)
    
    # Try memory_nodes (v4 unified schema) with fe_score
    try:
        rows = conn.execute("""
            SELECT id, text, summary, who, timestamp,
                   fe_score AS importance, layer, themes, memory_type,
                   embedding, dominant_emotion, affect_json
            FROM memory_nodes
            WHERE CAST(timestamp AS INTEGER) >= ?
              AND COALESCE(fe_score, 0) >= ?
              AND (is_ghost IS NULL OR is_ghost = 0)
            ORDER BY fe_score DESC, timestamp DESC
            LIMIT ?
        """, (since_ms, MIN_IMPORTANCE, MAX_MEMORIES)).fetchall()
        if rows:
            return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        pass

    # Fallback: legacy 'memories' table with ISO timestamps
    try:
        rows = conn.execute("""
            SELECT id, text, summary, who, timestamp, importance,
                   layer, themes, memory_type,
                   embedding, dominant_emotion, affect_json
            FROM memories
            WHERE timestamp >= ?
              AND importance >= ?
              AND (is_ghost IS NULL OR is_ghost = 0)
            ORDER BY importance DESC, timestamp DESC
            LIMIT ?
        """, (since_iso, MIN_IMPORTANCE, MAX_MEMORIES)).fetchall()
        if rows:
            return [dict(r) for r in rows]
    except sqlite3.OperationalError as e:
        logger.warning(f"Could not load memories: {e}")
        return []

    return []


def _detect_timestamp_format(conn: sqlite3.Connection, table: str) -> str:
    """Detect if a table uses ISO strings or integer milliseconds for timestamps."""
    try:
        cursor = conn.execute(f"SELECT timestamp FROM {table} WHERE timestamp IS NOT NULL LIMIT 1")
        row = cursor.fetchone()
        if row:
            sample = row.get("timestamp") if isinstance(row, dict) else row[0]
            if sample is None:
                return "iso"
            # If it's a large integer (> 1 trillion), it's likely milliseconds
            try:
                if int(sample) > 1_000_000_000_000:
                    return "milliseconds"
            except (ValueError, TypeError):
                pass
            return "iso"
    except Exception:
        pass
    return "iso"  # default


def load_sqlite_turns(conn: sqlite3.Connection, hours: int) -> List[Dict]:
    """
    Load memories from episodes table (graph.sqlite compatibility).

    Alternative table format for systems using raw SQLite episodes storage.
    Also handles memory_turns table.

    Args:
        conn: Database connection
        hours: Number of hours to look back

    Returns:
        List of memory dictionaries normalized to standard format
    """
    since_iso = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    since_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - (hours * 3600 * 1000)
    
    # Try episodes table (ISO format)
    try:
        rows = conn.execute("""
            SELECT id, content, timestamp, source, properties_json
            FROM episodes
            WHERE timestamp >= ?
            ORDER BY timestamp DESC
            LIMIT ?
        """, (since_iso, MAX_MEMORIES)).fetchall()
        if rows:
            return _normalize_turns(rows)
    except sqlite3.OperationalError:
        pass
    
    # Try memory_turns table (integer milliseconds format)
    try:
        rows = conn.execute("""
            SELECT id, turn_id, input_node_id, contemplation_node_id, output_node_id,
                   timestamp, affect_json
            FROM memory_turns
            WHERE CAST(timestamp AS INTEGER) >= ?
            ORDER BY timestamp DESC
            LIMIT ?
        """, (since_ms, MAX_MEMORIES)).fetchall()
        if rows:
            return _normalize_memory_turns(conn, rows)
    except sqlite3.OperationalError:
        pass
    
    return []


def _normalize_turns(rows) -> List[Dict]:
    """Normalize traditional episode rows."""
    result = []
    for r in rows:
        content = r["content"] or ""
        if len(content) < 10:
            continue
        props = {}
        try:
            props = json.loads(r["properties_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            pass
        affect = props.get("affect", {})
        dominant_emotion = None
        if affect:
            dominant_emotion = max(affect.items(), key=lambda x: x[1])[0]
        result.append({
            "id": r["id"],
            "text": content,
            "summary": content[:120],
            "who": props.get("who", r["source"] or ""),
            "timestamp": r["timestamp"],
            "importance": props.get("importance", 0.5),
            "affect": affect,
            "dominant_emotion": dominant_emotion,
            "participants": [props["who"]] if props.get("who") and props["who"] != "self" else [],
        })
    return result


def _normalize_memory_turns(conn: sqlite3.Connection, rows) -> List[Dict]:
    """Normalize memory_turns rows by fetching associated nodes."""
    result = []
    for r in rows:
        # Get the contemplation/output node text
        node_id = r["contemplation_node_id"] or r["output_node_id"] or r["input_node_id"]
        if not node_id:
            continue
            
        try:
            node_row = conn.execute(
                "SELECT text, who, affect_json, fe_score FROM memory_nodes WHERE id = ?",
                (node_id,)
            ).fetchone()
            
            if not node_row or not node_row["text"]:
                continue
                
            content = node_row["text"]
            if len(content) < 10:
                continue
                
            affect = {}
            try:
                affect = json.loads(node_row["affect_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                pass
                
            dominant_emotion = None
            if affect:
                dominant_emotion = max(affect.items(), key=lambda x: x[1])[0]
                
            result.append({
                "id": r["id"],
                "text": content,
                "summary": content[:120],
                "who": node_row["who"] or "",
                "timestamp": r["timestamp"],
                "importance": node_row["fe_score"] or 0.5,
                "affect": affect,
                "dominant_emotion": dominant_emotion,
                "participants": [],
            })
        except Exception:
            continue
            
    return result
