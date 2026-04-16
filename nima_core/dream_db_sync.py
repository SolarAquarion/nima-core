#!/usr/bin/env python3
"""
Dream Database Sync
===================
Persists dream consolidation outputs (insights, patterns, dream runs)
to SQLite so they're searchable and queryable.

The dream engine writes to JSON files. This module reads those outputs
and syncs them into the database.

Can be called:
  1. After each dream cycle (from dream_consolidation.py)
  2. Standalone to backfill historical dream data
  3. From cron for periodic sync

Part of nima-core — Living Memory Ecology
"""

import json
import sqlite3
import logging
from pathlib import Path
from datetime import datetime
from typing import Dict, List

logger = logging.getLogger("nima.dream_db_sync")


# --- Config (from nima_core.config) ---
from nima_core.config import (  # noqa: E402
    NIMA_BOT_NAME,
    NIMA_DB_PATH,
    NIMA_DREAMS_DIR,
    NIMA_HOME as _CFG_NIMA_HOME,
    NIMA_MEMORY_DIR as _CFG_MEMORY_DIR,
    OPENCLAW_WORKSPACE,
)

NIMA_HOME = str(_CFG_NIMA_HOME)
NIMA_WORKSPACE = str(OPENCLAW_WORKSPACE)
BOT_NAME = NIMA_BOT_NAME

# Data paths
DREAMS_DIR = NIMA_DREAMS_DIR
if not DREAMS_DIR.name:
    # Try common locations
    for candidate in [
        Path(NIMA_WORKSPACE) / "nima_core" / "storage" / "data" / "dreams",
        Path(NIMA_HOME) / "dreams",
        Path(NIMA_WORKSPACE) / "data" / "dreams",
    ]:
        if candidate.exists():
            DREAMS_DIR = candidate
            break
    else:
        DREAMS_DIR = Path(NIMA_HOME) / "dreams"

INSIGHTS_FILE = DREAMS_DIR / "insights.json"
PATTERNS_FILE = DREAMS_DIR / "patterns.json"
DREAM_LOG_FILE = DREAMS_DIR / "dream_log.json"

SQLITE_DB = NIMA_DB_PATH

# Memory/pruner state files
MEMORY_DIR = _CFG_MEMORY_DIR
SUPPRESSION_REGISTRY = MEMORY_DIR / "suppression_registry.json"
PRUNER_LOG = MEMORY_DIR / "pruner_log.json"
LUCID_STATE = MEMORY_DIR / "lucid_moments_state.json"


def _get_sqlite_conn():
    """Get SQLite connection, creating parent dirs and DB file if needed."""
    SQLITE_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(SQLITE_DB))
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


# ==============================================================================
# SQLite Sync Functions
# ==============================================================================


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS nima_insights (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            content TEXT NOT NULL,
            confidence REAL DEFAULT 0.5,
            sources TEXT DEFAULT '[]',
            domains TEXT DEFAULT '[]',
            timestamp TEXT NOT NULL,
            importance REAL DEFAULT 0.5,
            bot_name TEXT DEFAULT '',
            validated INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS nima_patterns (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            occurrences INTEGER DEFAULT 1,
            domains TEXT DEFAULT '[]',
            examples TEXT DEFAULT '[]',
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            strength REAL DEFAULT 0.5,
            bot_name TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS nima_dream_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            hours REAL DEFAULT 24,
            memories_processed INTEGER DEFAULT 0,
            patterns_found INTEGER DEFAULT 0,
            insights_generated INTEGER DEFAULT 0,
            top_domains TEXT DEFAULT '[]',
            dominant_emotion TEXT DEFAULT '',
            narrative TEXT DEFAULT '',
            bot_name TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS nima_suppressed_memories (
            memory_id TEXT PRIMARY KEY,
            suppressed_at TEXT DEFAULT '',
            reason TEXT DEFAULT 'distilled',
            distillate TEXT DEFAULT '',
            expires TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS nima_pruner_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            suppressed INTEGER DEFAULT 0,
            distilled INTEGER DEFAULT 0,
            total_registry_size INTEGER DEFAULT 0,
            bot_name TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS nima_lucid_moments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id INTEGER UNIQUE,
            surfaced_at TEXT DEFAULT '',
            bot_name TEXT DEFAULT ''
        );
    """)
    conn.commit()


def sync_insights_to_sqlite(conn: sqlite3.Connection, insights: List[Dict]) -> int:
    """Sync insights to SQLite nima_insights table."""
    count = 0
    for ins in insights:
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO nima_insights 
                (id, type, content, confidence, sources, domains, timestamp, importance, bot_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    ins.get("id", ""),
                    ins.get("type", ""),
                    ins.get("content", ""),
                    ins.get("confidence", 0.5),
                    json.dumps(ins.get("sources", [])),
                    json.dumps(ins.get("domains", [])),
                    ins.get("timestamp", datetime.now().isoformat()),
                    ins.get("importance", 0.5),
                    BOT_NAME,
                ),
            )
            count += 1
        except sqlite3.Error as e:
            logger.error(f"SQLite insight insert failed: {e}")
    conn.commit()
    return count


def sync_patterns_to_sqlite(conn: sqlite3.Connection, patterns: List[Dict]) -> int:
    """Sync patterns to SQLite nima_patterns table."""
    count = 0
    for pat in patterns:
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO nima_patterns
                (id, name, description, occurrences, domains, examples, 
                 first_seen, last_seen, strength, bot_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    pat.get("id", ""),
                    pat.get("name", ""),
                    pat.get("description", ""),
                    pat.get("occurrences", 1),
                    json.dumps(pat.get("domains", [])),
                    json.dumps(pat.get("examples", [])),
                    pat.get("first_seen", datetime.now().isoformat()),
                    pat.get("last_seen", datetime.now().isoformat()),
                    pat.get("strength", 0.5),
                    BOT_NAME,
                ),
            )
            count += 1
        except sqlite3.Error as e:
            logger.error(f"SQLite pattern insert failed: {e}")
    conn.commit()
    return count


def sync_dream_runs_to_sqlite(conn: sqlite3.Connection, sessions: List[Dict]) -> int:
    """Sync dream run logs to SQLite nima_dream_runs table."""
    count = 0
    for sess in sessions:
        try:
            if not isinstance(sess, dict):
                try:
                    sess = vars(sess)
                except TypeError:
                    sess = {k: getattr(sess, k, None) for k in getattr(sess, "_fields", [])} or dict(sess)
            session_id = sess.get("id", "")
            existing = conn.execute(
                "SELECT id FROM nima_dream_runs WHERE session_id = ?", (session_id,)
            ).fetchone()
            if existing:
                continue

            conn.execute(
                """
                INSERT INTO nima_dream_runs
                (session_id, started_at, ended_at, hours, memories_processed,
                 patterns_found, insights_generated, top_domains, dominant_emotion,
                 narrative, bot_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    session_id,
                    sess.get("started_at", ""),
                    sess.get("ended_at", ""),
                    sess.get("hours", 0),
                    sess.get("memories_processed", 0),
                    sess.get("patterns_found", 0),
                    sess.get("insights_generated", 0),
                    json.dumps(sess.get("top_domains", [])),
                    sess.get("dominant_emotion", ""),
                    sess.get("summary", sess.get("narrative", "")),
                    BOT_NAME,
                ),
            )
            count += 1
        except sqlite3.Error as e:
            logger.error(f"SQLite dream run insert failed: {e}")
    conn.commit()
    return count


def sync_pruner_to_sqlite(conn: sqlite3.Connection) -> Dict:
    """Sync suppression registry and pruner logs to SQLite."""
    results = {"suppressed": 0, "pruner_runs": 0, "lucid_moments": 0}

    # Sync suppression registry
    if SUPPRESSION_REGISTRY.exists():
        try:
            registry = json.loads(SUPPRESSION_REGISTRY.read_text())
            for mem_id, info in registry.items():
                if isinstance(info, dict):
                    try:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO nima_suppressed_memories
                            (memory_id, suppressed_at, reason, distillate, expires)
                            VALUES (?, ?, ?, ?, ?)
                        """,
                            (
                                str(mem_id),
                                info.get("suppressed_at", ""),
                                info.get("reason", ""),
                                info.get("distillate", "")[:500],
                                info.get("expires", ""),
                            ),
                        )
                        results["suppressed"] += 1
                    except (sqlite3.Error, ValueError):
                        pass
            conn.commit()
        except (json.JSONDecodeError, IOError):
            pass

    # Sync pruner log
    if PRUNER_LOG.exists():
        try:
            logs = json.loads(PRUNER_LOG.read_text())
            if isinstance(logs, list):
                for log in logs:
                    ts = log.get("timestamp", "")
                    existing = conn.execute(
                        "SELECT id FROM nima_pruner_runs WHERE timestamp = ?", (ts,)
                    ).fetchone()
                    if not existing:
                        conn.execute(
                            """
                            INSERT INTO nima_pruner_runs 
                            (timestamp, suppressed, distilled, total_registry_size, bot_name)
                            VALUES (?, ?, ?, ?, ?)
                        """,
                            (
                                ts,
                                log.get("suppressed", 0),
                                log.get("distilled", 0),
                                log.get("candidates", 0),
                                BOT_NAME,
                            ),
                        )
                        results["pruner_runs"] += 1
                conn.commit()
        except (json.JSONDecodeError, IOError):
            pass

    # Sync lucid moments
    if LUCID_STATE.exists():
        try:
            state = json.loads(LUCID_STATE.read_text())
            surfaced_ids = state.get("surfaced_ids", [])
            last_surfaced = state.get("last_surfaced_at", "")
            for mid in surfaced_ids:
                existing = conn.execute(
                    "SELECT id FROM nima_lucid_moments WHERE memory_id = ?", (mid,)
                ).fetchone()
                if not existing:
                    conn.execute(
                        """
                        INSERT INTO nima_lucid_moments 
                        (memory_id, surfaced_at, bot_name)
                        VALUES (?, ?, ?)
                    """,
                        (mid, last_surfaced, BOT_NAME),
                    )
                    results["lucid_moments"] += 1
            conn.commit()
        except (json.JSONDecodeError, IOError):
            pass

    return results


# ==============================================================================
# Main Orchestrator
# ==============================================================================


def sync_all(verbose: bool = True) -> Dict:
    """
    Full sync: read JSON files + dream narratives → write to both databases.

    Returns dict with counts of synced items per database.
    """
    results = {
        "sqlite": {
            "insights": 0,
            "patterns": 0,
            "dream_runs": 0,
            "suppressed": 0,
            "pruner_runs": 0,
            "lucid_moments": 0,
        },
    }

    # Load source data
    insights = []
    if INSIGHTS_FILE.exists():
        try:
            data = json.loads(INSIGHTS_FILE.read_text())
            insights = data if isinstance(data, list) else data.get("insights", [])
        except (json.JSONDecodeError, IOError):
            pass

    patterns = []
    if PATTERNS_FILE.exists():
        try:
            data = json.loads(PATTERNS_FILE.read_text())
            patterns = data if isinstance(data, list) else data.get("patterns", [])
        except (json.JSONDecodeError, IOError):
            pass

    sessions = []
    if DREAM_LOG_FILE.exists():
        try:
            data = json.loads(DREAM_LOG_FILE.read_text())
            sessions = data if isinstance(data, list) else data.get("sessions", [])
        except (json.JSONDecodeError, IOError):
            pass

    dream_files = sorted(DREAMS_DIR.glob("*.md")) if DREAMS_DIR.exists() else []

    if verbose:
        print(
            f"📊 Source data: {len(insights)} insights, {len(patterns)} patterns, "
            f"{len(sessions)} dream runs, {len(dream_files)} dream narratives"
        )

    # Sync to SQLite
    sqlite_conn = _get_sqlite_conn()
    if sqlite_conn:
        try:
            ensure_tables(sqlite_conn)
            results["sqlite"]["insights"] = sync_insights_to_sqlite(
                sqlite_conn, insights
            )
            results["sqlite"]["patterns"] = sync_patterns_to_sqlite(
                sqlite_conn, patterns
            )
            results["sqlite"]["dream_runs"] = sync_dream_runs_to_sqlite(
                sqlite_conn, sessions
            )
            pruner_results = sync_pruner_to_sqlite(sqlite_conn)
            results["sqlite"].update(pruner_results)

            if verbose:
                s = results["sqlite"]
                print(
                    f"✅ SQLite: {s['insights']} insights, {s['patterns']} patterns, "
                    f"{s['dream_runs']} dream runs, {s['suppressed']} suppressed, "
                    f"{s['lucid_moments']} lucid moments"
                )
        finally:
            sqlite_conn.close()
    elif verbose:
        logger.info("⚠️ SQLite not available")

    # Auto-commit memory changes after sync completes
    try:
        from nima_core.memory_git import commit_memory

        commit_memory(
            "dream",
            f"Synced {results['sqlite']['insights']} insights, {results['sqlite']['patterns']} patterns to databases",
        )
    except (OSError, RuntimeError) as e:
        logger.debug("Sync operation failed silently: %s", e)
    return results


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Sync dream outputs to databases")
    parser.add_argument("--quiet", "-q", action="store_true")
    args = parser.parse_args()
    results = sync_all(verbose=not args.quiet)
    if not args.quiet:
        logger.info("\n🌙 Dream DB sync complete")
