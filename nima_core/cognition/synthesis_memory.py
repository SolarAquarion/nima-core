#!/usr/bin/env python3
"""
NIMA 2.0 Phase 6 — Synthesis Memory
======================================
Cross-domain insight connections: "insight + domains + who sparked it + importance"

Synthesis memories capture non-obvious connections between domains —
the kind of insight that doesn't fit episodic, semantic, or case memory.
They're Nova's unique "aha moments" accumulated over time.

Schema:
  insight       — the synthesized insight (one clear sentence)
  domains       — list of domains this crosses (e.g., ["AI", "psychology", "code"])
  sparked_by    — who or what triggered this insight (person or event)
  importance    — 0.0–1.0 how significant this synthesis is
  memory_type   — always "synthesis"

Usage:
    sm = SynthesisMemory()

    insight_id = sm.store(
        insight="Hebbian learning in neural nets mirrors how Nova builds memory associations",
        domains=["neuroscience", "ML", "NIMA"],
        sparked_by="David",
        importance=0.85,
    )

    insights = sm.query("NIMA memory associations", top_k=3)

Author: NIMA 2.0 Phase 6
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_SYNTHESIS_DDL = """
CREATE TABLE IF NOT EXISTS synthesis_memories (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    insight       TEXT NOT NULL,
    domains       TEXT NOT NULL DEFAULT '[]',
    sparked_by    TEXT,
    importance    REAL NOT NULL DEFAULT 0.7,
    memory_type   TEXT NOT NULL DEFAULT 'synthesis',
    use_count     INTEGER NOT NULL DEFAULT 0,
    last_used     INTEGER,
    created_at    INTEGER NOT NULL,
    source_memory_ids TEXT DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_sm_importance ON synthesis_memories(importance DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS synthesis_memories_fts
    USING fts5(insight, sparked_by, content='synthesis_memories', content_rowid='id');

CREATE TRIGGER IF NOT EXISTS sm_fts_insert AFTER INSERT ON synthesis_memories BEGIN
    INSERT INTO synthesis_memories_fts(rowid, insight, sparked_by)
    VALUES (new.id, new.insight, new.sparked_by);
END;

CREATE TRIGGER IF NOT EXISTS sm_fts_update AFTER UPDATE ON synthesis_memories BEGIN
    INSERT INTO synthesis_memories_fts(synthesis_memories_fts, rowid, insight, sparked_by)
    VALUES ('delete', old.id, old.insight, old.sparked_by);
    INSERT INTO synthesis_memories_fts(rowid, insight, sparked_by)
    VALUES (new.id, new.insight, new.sparked_by);
END;

CREATE TRIGGER IF NOT EXISTS sm_fts_delete AFTER DELETE ON synthesis_memories BEGIN
    INSERT INTO synthesis_memories_fts(synthesis_memories_fts, rowid, insight, sparked_by)
    VALUES ('delete', old.id, old.insight, old.sparked_by);
END;
"""


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------


@dataclass
class Synthesis:
    insight: str
    domains: List[str] = field(default_factory=list)
    sparked_by: Optional[str] = None
    importance: float = 0.7
    id: Optional[int] = None
    use_count: int = 0
    last_used: Optional[int] = None
    created_at: int = field(default_factory=lambda: int(time.time()))
    source_memory_ids: List[int] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "insight": self.insight,
            "domains": self.domains,
            "sparked_by": self.sparked_by,
            "importance": self.importance,
            "use_count": self.use_count,
            "memory_type": "synthesis",
        }

    def format_for_context(self) -> str:
        """Human-readable synthesis for context injection."""
        domains_str = ", ".join(self.domains) if self.domains else "general"
        sparked = f" (sparked by {self.sparked_by})" if self.sparked_by else ""
        imp_pct = int(self.importance * 100)
        return (
            f"[SYNTHESIS] {self.insight}\n"
            f"  Domains: {domains_str}{sparked}\n"
            f"  Importance: {imp_pct}%"
        )


# ---------------------------------------------------------------------------
# SynthesisMemory
# ---------------------------------------------------------------------------


class SynthesisMemory:
    """
    Stores and retrieves synthesis memories: cross-domain insight connections.

    Unlike episodic or case memories, synthesis memories are Nova-unique —
    they capture insight connections that span multiple knowledge domains.
    They boost retrieval for novel/exploratory queries.
    """

    MIN_IMPORTANCE = 0.4

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._db_path = str(Path(db_path) if db_path else NIMA_DB_PATH)
        self._ensure_schema()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def store(
        self,
        insight: str,
        domains: Optional[List[str]] = None,
        sparked_by: Optional[str] = None,
        importance: float = 0.7,
        source_memory_ids: Optional[List[int]] = None,
    ) -> int:
        """
        Store a synthesis memory. Returns the new row ID.

        Args:
            insight:          The synthesized insight sentence.
            domains:          Domains this insight crosses.
            sparked_by:       Who or what triggered this insight.
            importance:       Significance 0.0–1.0.
            source_memory_ids: Linked memory_node IDs that led to this insight.
        """
        importance = max(0.0, min(1.0, importance))
        domains_json = json.dumps(domains or [])
        source_json = json.dumps(source_memory_ids or [])

        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT INTO synthesis_memories
                   (insight, domains, sparked_by, importance, created_at, source_memory_ids)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    insight[:800],
                    domains_json,
                    sparked_by[:100] if sparked_by else None,
                    importance,
                    int(time.time()),
                    source_json,
                ),
            )
            conn.commit()
            logger.debug(
                "[synthesis] stored id=%d importance=%.2f domains=%s",
                cur.lastrowid,
                importance,
                domains or [],
            )
            return cur.lastrowid
        finally:
            conn.close()

    def query(
        self,
        query_text: str,
        top_k: int = 5,
        domain: Optional[str] = None,
        min_importance: float = 0.4,
    ) -> List[Synthesis]:
        """
        Retrieve synthesis memories relevant to a query.

        Uses FTS5 on insight text, filtered by domain (JSON array contains)
        and minimum importance, sorted by importance descending.

        Args:
            query_text:     The query to search insights for.
            top_k:          Max results to return.
            domain:         Optional domain filter.
            min_importance: Minimum importance threshold.

        Returns:
            List of Synthesis objects, most important first.
        """
        if not query_text:
            return []

        conn = self._connect()
        try:
            fts_query = _sanitize_fts_query(query_text[:200])

            if fts_query:
                rows = conn.execute(
                    """SELECT sm.id, sm.insight, sm.domains, sm.sparked_by,
                              sm.importance, sm.use_count, sm.last_used,
                              sm.created_at, sm.source_memory_ids
                       FROM synthesis_memories sm
                       JOIN synthesis_memories_fts fts ON sm.id = fts.rowid
                       WHERE fts.insight MATCH ?
                         AND sm.importance >= ?
                       ORDER BY sm.importance DESC, rank
                       LIMIT ?""",
                    (
                        fts_query,
                        min_importance,
                        top_k * 2,
                    ),  # over-fetch for domain filter
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT id, insight, domains, sparked_by, importance,
                              use_count, last_used, created_at, source_memory_ids
                       FROM synthesis_memories WHERE importance >= ? ORDER BY importance DESC LIMIT ?""",
                    (min_importance, top_k * 2),
                ).fetchall()

            syntheses = [_row_to_synthesis(r) for r in rows]

            # Apply domain filter client-side (domains is JSON array in column)
            if domain:
                syntheses = [s for s in syntheses if domain in s.domains]

            syntheses = syntheses[:top_k]

            # Update use_count
            if syntheses:
                ids = [s.id for s in syntheses if s.id]
                conn.executemany(
                    "UPDATE synthesis_memories SET use_count = use_count + 1, last_used = ? WHERE id = ?",
                    [(int(time.time()), sid) for sid in ids],
                )
                conn.commit()

            return syntheses

        except Exception as exc:
            logger.warning("[synthesis] query failed: %s", exc)
            return []
        finally:
            conn.close()

    def get_by_id(self, synthesis_id: int) -> Optional[Synthesis]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, insight, domains, sparked_by, importance, use_count, last_used, created_at, source_memory_ids FROM synthesis_memories WHERE id = ?",
                (synthesis_id,),
            ).fetchone()
            return _row_to_synthesis(row) if row else None
        finally:
            conn.close()

    def get_ranked_ids(self, query_text: str, top_k: int = 20) -> List[int]:
        """Return synthesis IDs ranked by relevance — for use as RRF input signal."""
        syntheses = self.query(query_text, top_k=top_k)
        return [s.id for s in syntheses if s.id]

    def get_all_domains(self) -> List[str]:
        """Return all unique domains across stored synthesis memories."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT DISTINCT domains FROM synthesis_memories"
            ).fetchall()
            domains: set = set()
            for row in rows:
                try:
                    d = json.loads(row[0])
                    if isinstance(d, list):
                        domains.update(d)
                except Exception:
                    pass
            return sorted(domains)
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        try:
            conn = self._connect()
            conn.executescript(_SYNTHESIS_DDL)
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.warning("[synthesis] _ensure_schema: %s", exc)

    def _connect(self):
        conn = get_unified_conn(self._db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _row_to_synthesis(row: tuple) -> Synthesis:
    domains = []
    try:
        domains = json.loads(row[2] or "[]")
    except Exception:
        pass
    source_ids = []
    try:
        source_ids = json.loads(row[8] or "[]")
    except Exception:
        pass
    return Synthesis(
        id=row[0],
        insight=row[1],
        domains=domains,
        sparked_by=row[3],
        importance=row[4],
        use_count=row[5],
        last_used=row[6],
        created_at=row[7],
        source_memory_ids=source_ids,
    )


def _sanitize_fts_query(text: str) -> str:
    """Sanitize text for FTS5 MATCH query."""
    import re

    clean = re.sub(r'["\'\*\:\(\)\^\~\!\-]', " ", text)
    clean = re.sub(r"\s+", " ", clean).strip()
    tokens = [t for t in clean.split() if len(t) >= 2]
    if not tokens:
        return ""
    return " OR ".join(tokens[:10])
