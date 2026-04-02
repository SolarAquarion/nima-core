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

import os
import json
import sqlite3
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, List

__all__ = [
    "ensure_tables",
    "load_memories",
    "load_memories_authoritative",
    "load_sqlite_turns",
    "open_connection",
    "MAX_MEMORIES",
    "MIN_IMPORTANCE",
]

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────
MAX_MEMORIES = int(os.environ.get("NIMA_DREAM_MAX_MEMORIES", 500))
MIN_IMPORTANCE = 0.2

# Allowed tables for timestamp detection (prevents SQL injection)
_ALLOWED_TABLES = frozenset({"memories", "episodes", "memory_turns", "memory_nodes"})


# ── Database Connection ────────────────────────────────────────────────────────


def open_connection(db_path: Path) -> sqlite3.Connection:
    """Open a database connection without forcing Row factory for sqlean compatibility."""
    conn = sqlite3.connect(str(db_path))
    # Note: Not setting row_factory to support both stdlib sqlite3 and sqlean wrappers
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
    """)
    conn.commit()


# ── Memory Loading ─────────────────────────────────────────────────────────────


def load_memories_authoritative(
    conn: sqlite3.Connection, hours: int
) -> tuple[List[Dict], bool]:
    """Load memories and report whether the result is authoritative.

    Returns ``(memories, authoritative)`` where ``authoritative`` is True when
    the unified ``memory_nodes`` query executed successfully, even if it
    produced zero rows. Callers can use this to distinguish an empty unified
    result from a schema/query fallback condition.
    """
    since_iso = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    since_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - (
        hours * 3600 * 1000
    )

    # Prefer unified NIMA 2.x schema first.
    try:
        cursor = conn.execute(
            """
            SELECT mn.id,
                   mn.text,
                   mn.summary,
                   mn.who,
                   mn.timestamp,
                   COALESCE(mn.fe_score, mk.importance_hint, 0.5) AS importance,
                   mn.layer,
                   mn.themes,
                   COALESCE(mk.memory_type, mn.memory_type, 'episodic') AS memory_type
            FROM memory_nodes mn
            LEFT JOIN memory_kernels mk ON mk.memory_id = mn.id
            WHERE COALESCE(mn.is_ghost, 0) = 0
              AND CAST(mn.timestamp AS INTEGER) >= ?
              AND COALESCE(mn.fe_score, mk.importance_hint, 0.5) >= ?
            ORDER BY COALESCE(mn.fe_score, mk.importance_hint, 0.5) DESC, mn.timestamp DESC
            LIMIT ?
        """,
            (since_ms, MIN_IMPORTANCE, MAX_MEMORIES),
        )
        rows = cursor.fetchall()
        cols = [d[0] for d in (cursor.description or [])]
        return [dict(zip(cols, row)) for row in rows], True
    except sqlite3.OperationalError:
        pass

    # Try ISO format first (legacy nima schema)
    try:
        cursor = conn.execute(
            """
            SELECT id, text, summary, who, timestamp, importance,
                   layer, themes, memory_type
            FROM memories
            WHERE timestamp >= ?
              AND importance >= ?
              AND (is_ghost IS NULL OR is_ghost = 0)
            ORDER BY importance DESC, timestamp DESC
            LIMIT ?
        """,
            (since_iso, MIN_IMPORTANCE, MAX_MEMORIES),
        )
        rows = cursor.fetchall()
        cols = [d[0] for d in (cursor.description or [])]
        return [dict(zip(cols, row)) for row in rows], False
    except sqlite3.OperationalError:
        pass

    # Try integer milliseconds format on legacy memories table.
    try:
        cursor = conn.execute(
            """
            SELECT id, text, summary, who, timestamp, importance,
                   layer, themes, memory_type
            FROM memories
            WHERE CAST(timestamp AS INTEGER) >= ?
              AND importance >= ?
              AND (is_ghost IS NULL OR is_ghost = 0)
            ORDER BY importance DESC, timestamp DESC
            LIMIT ?
        """,
            (since_ms, MIN_IMPORTANCE, MAX_MEMORIES),
        )
        rows = cursor.fetchall()
        cols = [d[0] for d in (cursor.description or [])]
        return [dict(zip(cols, row)) for row in rows], False
    except sqlite3.OperationalError as e:
        logger.warning(f"Could not load memories: {e}")
        return [], False


def load_memories(conn: sqlite3.Connection, hours: int) -> List[Dict]:
    """Backward-compatible wrapper returning only the loaded memory list."""
    memories, _authoritative = load_memories_authoritative(conn, hours)
    return memories


def _detect_timestamp_format(conn: sqlite3.Connection, table: str) -> str:
    """Detect if a table uses ISO strings or integer milliseconds for timestamps."""
    if table not in _ALLOWED_TABLES:
        raise ValueError(f"Invalid table name: {table}")
    try:
        cursor = conn.execute(  # noqa: S608
            f"SELECT timestamp FROM {table} WHERE timestamp IS NOT NULL LIMIT 1"
        )
        row = cursor.fetchone()
        if row and row[0]:
            sample = row[0]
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
    Also handles older memory_turns-style schemas from legacy installs.

    Args:
        conn: Database connection
        hours: Number of hours to look back

    Returns:
        List of memory dictionaries normalized to standard format
    """
    since_iso = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    since_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - (
        hours * 3600 * 1000
    )

    # Try episodes table (ISO format)
    try:
        cursor = conn.execute(
            """
            SELECT id, content, timestamp, source, properties_json
            FROM episodes
            WHERE timestamp >= ?
            ORDER BY timestamp DESC
            LIMIT ?
        """,
            (since_iso, MAX_MEMORIES),
        )
        rows = cursor.fetchall()
        cols = [d[0] for d in (cursor.description or [])]
        if rows:
            return _normalize_turns(rows, cols)
    except sqlite3.OperationalError:
        pass

    # Try memory_turns table (legacy format with integer milliseconds)
    try:
        cursor = conn.execute(
            """
            SELECT id, turn_id, input_node_id, contemplation_node_id, output_node_id,
                   timestamp, affect_json
            FROM memory_turns
            WHERE CAST(timestamp AS INTEGER) >= ?
            ORDER BY timestamp DESC
            LIMIT ?
        """,
            (since_ms, MAX_MEMORIES),
        )
        rows = cursor.fetchall()
        cols = [d[0] for d in (cursor.description or [])]
        if rows:
            return _normalize_ladybug_turns(conn, rows, cols)
    except sqlite3.OperationalError:
        pass

    return []


def _normalize_turns(rows, cols) -> List[Dict]:
    """Normalize traditional episode rows using cursor metadata for sqlean compatibility."""
    # Map column names to indices
    col_idx = {name: i for i, name in enumerate(cols)}

    result = []
    for row in rows:
        content = row[col_idx.get("content", 1)] or ""
        if len(content) < 10:
            continue
        props = {}
        try:
            props_json = row[col_idx.get("properties_json", 4)]
            props = json.loads(props_json or "{}")
        except (json.JSONDecodeError, TypeError):
            pass
        affect = props.get("affect", {})
        dominant_emotion = None
        if affect:
            dominant_emotion = max(affect.items(), key=lambda x: x[1])[0]
        result.append(
            {
                "id": row[col_idx.get("id", 0)],
                "text": content,
                "summary": content[:120],
                "who": props.get("who", row[col_idx.get("source", 3)] or ""),
                "timestamp": row[col_idx.get("timestamp", 2)],
                "importance": props.get("importance", 0.5),
                "affect": affect,
                "dominant_emotion": dominant_emotion,
                "participants": [props["who"]]
                if props.get("who") and props["who"] != "self"
                else [],
            }
        )
    return result


def _normalize_ladybug_turns(conn: sqlite3.Connection, rows, cols) -> List[Dict]:
    """Normalize legacy memory_turns rows by fetching associated nodes."""
    col_idx = {name: i for i, name in enumerate(cols)}

    result = []
    for r in rows:
        # Get the contemplation/output node text
        contemplation_idx = col_idx.get("contemplation_node_id", 3)
        output_idx = col_idx.get("output_node_id", 4)
        input_idx = col_idx.get("input_node_id", 2)
        node_id = r[contemplation_idx] or r[output_idx] or r[input_idx]
        if not node_id:
            continue

        try:
            node_cursor = conn.execute(
                "SELECT text, who, affect_json, fe_score FROM memory_nodes WHERE id = ?",
                (node_id,),
            )
            node_cols = [d[0] for d in (node_cursor.description or [])]
            node_row = node_cursor.fetchone()

            if not node_row:
                continue

            # Map node columns
            node_col_idx = {name: i for i, name in enumerate(node_cols)}
            text = node_row[node_col_idx.get("text", 0)]
            if not text or len(text) < 10:
                continue

            affect = {}
            try:
                affect_json = node_row[node_col_idx.get("affect_json", 2)]
                affect = json.loads(affect_json or "{}")
            except (json.JSONDecodeError, TypeError):
                pass

            dominant_emotion = None
            if affect:
                dominant_emotion = max(affect.items(), key=lambda x: x[1])[0]

            result.append(
                {
                    "id": r[col_idx.get("id", 0)],
                    "text": text,
                    "summary": text[:120],
                    "who": node_row[node_col_idx.get("who", 1)] or "",
                    "timestamp": r[col_idx.get("timestamp", 5)],
                    "importance": node_row[node_col_idx.get("fe_score", 3)] or 0.5,
                    "affect": affect,
                    "dominant_emotion": dominant_emotion,
                    "participants": [],
                }
            )
        except Exception:
            continue

    return result
