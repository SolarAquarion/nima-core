"""
NIMA Hive Mind — Proposal #7: Memory Entanglement
==================================================
Share memory context across agents and capture their results back to SQLite.

Two core functions:
1. Context injection  — before spawning a sub-agent, inject relevant memories
2. Result capture     — after a sub-agent finishes, persist its output as memory

Usage:
    from nima_core.hive_mind import HiveMind

    hive = HiveMind(db_path="~/.nima/memory/nima.db")

    # 1. Build enriched task for sub-agent
    enriched_task = hive.build_agent_context(
        task="Research transformer attention mechanisms",
        agent_name="researcher",
    )

    # 2. Spawn agent with enriched_task (your framework of choice)
    result = my_spawn_agent(enriched_task)

    # 3. Capture result back to memory
    hive.capture_agent_result(
        agent_label="researcher",
        result_summary=result[:500],
        model="gpt-4o",
        importance=0.8,
    )
"""

import json
import logging
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import get_db_path

logger = logging.getLogger(__name__)


# ── Stop words for keyword extraction ─────────────────────────────────────────

_STOPWORDS = {
    "i",
    "me",
    "my",
    "we",
    "our",
    "you",
    "your",
    "he",
    "him",
    "his",
    "she",
    "her",
    "it",
    "its",
    "they",
    "them",
    "their",
    "what",
    "which",
    "who",
    "this",
    "that",
    "these",
    "those",
    "am",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "being",
    "have",
    "has",
    "had",
    "do",
    "does",
    "did",
    "a",
    "an",
    "the",
    "and",
    "but",
    "if",
    "or",
    "as",
    "at",
    "by",
    "for",
    "with",
    "into",
    "to",
    "from",
    "in",
    "on",
    "up",
    "not",
    "so",
    "can",
    "will",
    "just",
    "build",
    "please",
    "task",
    "test",
    "also",
    "some",
    "all",
    "then",
    "than",
}


def _extract_keywords(text: str, top_n: int = 5) -> List[str]:
    words = re.findall(r"\w+", text.lower())
    filtered = [w for w in words if w not in _STOPWORDS and len(w) > 2]
    counts: Dict[str, int] = {}
    for w in filtered:
        counts[w] = counts.get(w, 0) + 1
    return [
        k for k, _ in sorted(counts.items(), key=lambda x: x[1], reverse=True)[:top_n]
    ]


class HiveMind:
    """
    Memory Entanglement — inject memory context into sub-agents and capture results.

    This is the foundational layer for multi-agent memory sharing:
    any agent can query relevant memories before starting and persist
    its output back to the shared memory store.
    """

    def __init__(
        self,
        db_path: Optional[str] = None,
        agent_name: str = "orchestrator",
        max_context_memories: int = 8,
        memory_types_to_query: Optional[List[str]] = None,
    ):
        """
        Args:
            db_path:                 SQLite DB path. If None, uses default NIMA_DB_PATH.
            agent_name:              Name of the orchestrating agent (used in capture).
            max_context_memories:    Max memories to inject per task.
            memory_types_to_query:   Memory layers to search. Defaults to
                                     ["contemplation", "episodic", "semantic", "legacy_vsa"].
        """
        self.db_path = str(Path(db_path).expanduser()) if db_path else None
        self.agent_name = agent_name
        self.max_context_memories = max_context_memories
        self.memory_types_to_query = memory_types_to_query or [
            "contemplation",
            "episodic",
            "semantic",
            "legacy_vsa",
        ]

    # ── Context Injection ─────────────────────────────────────────────────────

    def query_memories(self, keywords: List[str], top_k: int = 10) -> List[Dict]:
        """Query SQLite for memories relevant to the given keywords."""
        from nima_core.config import NIMA_DB_PATH

        sqlite_path = self.db_path or str(NIMA_DB_PATH)
        if not os.path.exists(sqlite_path):
            logger.warning("DB not found: %s", sqlite_path)
            return []

        memories: List[Dict] = []
        seen_ids: set = set()

        try:
            conn = sqlite3.connect(sqlite_path)
            for kw in keywords[:3]:
                # Sanitize keyword for SQLite FTS5
                kw_safe = kw.replace("'", "").replace('"', "")[:50]
                if not kw_safe:
                    continue
                try:
                    rows = conn.execute(
                        """SELECT id, text, summary, who, timestamp
                           FROM memory_nodes
                           WHERE id IN (
                               SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?
                           ) LIMIT 5""",
                        (kw_safe,),
                    ).fetchall()
                    for row in rows:
                        rid = int(row[0])
                        if rid in seen_ids:
                            continue
                        seen_ids.add(rid)
                        memories.append(
                            {
                                "id": rid,
                                "text": str(row[1] or ""),
                                "summary": str(row[2] or ""),
                                "who": str(row[3] or ""),
                                "timestamp": float(row[4] or 0)
                                if row[4]
                                else 0,
                                "importance": 0.5,
                                "layer": "unknown",
                            }
                        )
                except sqlite3.Error as e:
                    logger.debug(
                        "SQLite FTS query failed for '%s': %s", kw_safe, e
                    )
                    continue
            conn.close()
        except Exception as e:
            logger.warning("SQLite query failed: %s", e)

        # Sort by importance + recency
        memories.sort(key=lambda m: (m["importance"], m["timestamp"]), reverse=True)
        return memories[:top_k]

    def format_context_block(self, memories: List[Dict]) -> str:
        """Format a list of memory dicts into an injectable context block."""
        if not memories:
            return ""

        lines = ["## HIVE CONTEXT (from shared memory)", ""]
        for m in memories:
            ts = m.get("timestamp", 0)
            if ts:
                try:
                    date = datetime.fromtimestamp(float(ts) / 1000).strftime("%Y-%m-%d")
                except (ValueError, OSError, OverflowError) as e:
                    logger.debug("Timestamp conversion failed: %s", e)
                    date = "?"
            else:
                date = "?"
            text = m.get("summary") or m.get("text", "")[:200]
            who = m.get("who", "")
            who_str = f" [{who}]" if who and who not in ("self", "unknown", "") else ""
            lines.append(f"• [{date}]{who_str} {text}")

        lines.append("")
        return "\n".join(lines)

    def build_agent_context(
        self,
        task: str,
        agent_name: Optional[str] = None,
        max_memories: Optional[int] = None,
    ) -> str:
        """
        Build an enriched task string with memory context prepended.

        Args:
            task:         The task/prompt for the sub-agent.
            agent_name:   Override the agent label in the context header.
            max_memories: Override max context memories.

        Returns:
            The task string with a HIVE CONTEXT block prepended (or just
            the original task if no relevant memories found).
        """
        keywords = _extract_keywords(task, top_n=5)
        if not keywords:
            return task

        max_k = max_memories or self.max_context_memories
        memories = self.query_memories(keywords, top_k=max_k)
        context_block = self.format_context_block(memories)

        if not context_block:
            return task

        agent_label = agent_name or self.agent_name
        header = f"## HIVE CONTEXT for {agent_label}\n\n"
        return header + context_block + "## YOUR TASK\n\n" + task

    # ── Result Capture ────────────────────────────────────────────────────────

    def capture_agent_result(
        self,
        agent_label: str,
        result_summary: str,
        model: str = "unknown",
        importance: float = 0.7,
        layer: str = "episodic",
        extra: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Persist a sub-agent's result back to SQLite as a memory.

        Delegates to the module-level capture_agent_result function.

        Args:
            agent_label:     Name/label of the agent that produced the result.
            result_summary:  Summary of what the agent produced (≤500 chars recommended).
            model:           Model used by the agent.
            importance:      Memory importance (0–1).
            layer:           Memory layer to store in.
            extra:           Optional extra fields to include in the text.

        Returns:
            True if stored successfully, False otherwise.
        """
        text = (
            f"[Agent result: {agent_label}] [{model}] "
            f"[{datetime.now().strftime('%Y-%m-%d %H:%M')}] " + result_summary[:800]
        )
        if extra:
            text += " | " + json.dumps(extra)[:200]

        from nima_core.hive_mind import capture_agent_result as _capture

        return _capture(agent_label, text, model, db_path=self.db_path)


# ── Standalone Hive Utilities (Proposal 07: Memory Entanglement) ──────────────


def capture_agent_result(
    agent_label: str,
    result_summary: str,
    model_used: str,
    db_path: Optional[str] = None,
) -> bool:
    """Persist an agent result summary into NIMA memory.

    Note: ``model_used`` is accepted for API compatibility but intentionally
    not stored — model provenance is considered internal metadata and is not
    persisted to the shared hive memory store.
    """
    import time

    _ = model_used  # intentionally not stored — see docstring
    sqlite_db_path = db_path or get_db_path()

    if not os.path.exists(str(sqlite_db_path)):
        return False

    now_ms = int(time.time() * 1000)
    content = result_summary[:2000]

    try:
        with sqlite3.connect(str(sqlite_db_path)) as conn:
            conn.execute(
                """
                INSERT INTO memory_nodes
                (timestamp, layer, text, summary, who, fe_score, strength, is_ghost)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_ms,
                    "output",
                    content,
                    result_summary[:200],
                    f"agent:{agent_label}",
                    0.7,
                    1.0,
                    0,
                ),
            )
        return True
    except Exception as e:
        logger.error(f"capture_agent_result failed: {e}")
        return False


def get_swarm_status(db_path: Optional[str] = None, hours: int = 24) -> dict:

    import time

    sqlite_db_path = db_path or get_db_path()

    # Validate hours parameter
    try:
        hours_validated = int(hours)
        if hours_validated < 0 or hours_validated > 8760:  # Max 1 year
            raise ValueError(f"hours must be between 0 and 8760, got {hours_validated}")
    except (ValueError, TypeError) as e:
        return {"error": f"Invalid hours parameter: {e}", "count": 0}

    # Calculate cutoff timestamp - validated integer math is safe
    cutoff_ms = int((time.time() - hours_validated * 3600) * 1000)

    # Additional safety: ensure cutoff_ms is a valid positive integer
    if cutoff_ms < 0:
        cutoff_ms = 0

    if not os.path.exists(str(sqlite_db_path)):
        return {"count": 0, "agent_labels": [], "recent_activity": []}

    try:
        with sqlite3.connect(str(sqlite_db_path)) as conn:
            rows = conn.execute(
                """
                SELECT who, timestamp
                FROM memory_nodes
                WHERE timestamp > ? AND who LIKE ?
                ORDER BY timestamp DESC
                """,
                (cutoff_ms, "agent:%"),
            ).fetchall()

        results = []
        for who, ts in rows:
            who_str = str(who or "")
            results.append(
                {
                    "who": who_str,
                    "source_agent": who_str.replace("agent:", "", 1),
                    "timestamp": ts,
                }
            )
        agents = sorted(set(r["who"] for r in results))

        return {
            "count": len(results),
            "agent_labels": agents,
            "recent_activity": results[:10],
        }
    except Exception as e:
        logger.error(f"Failed to get swarm status from SQLite: {e}")
        return {"count": 0, "agent_labels": [], "recent_activity": []}


__all__ = ["HiveMind", "capture_agent_result", "get_swarm_status"]


def _swarm_cli():
    """CLI: nima-swarm — show swarm status or capture a test result."""
    import argparse
    import json as _json

    parser = argparse.ArgumentParser(description="NIMA Swarm Status (Proposal 07)")
    parser.add_argument("--hours", type=int, default=24, help="Lookback hours")
    parser.add_argument(
        "--capture",
        nargs=3,
        metavar=("AGENT", "SUMMARY", "MODEL"),
        help="Capture agent result: agent summary model",
    )
    parser.add_argument("--db", default=None, help="Path to SQLite DB")
    args = parser.parse_args()

    if args.capture:
        agent, summary, model = args.capture
        capture_agent_result(agent, summary, model, db_path=args.db)
    else:
        status = get_swarm_status(db_path=args.db, hours=args.hours)
        logger.info(_json.dumps(status, indent=2, default=str))
