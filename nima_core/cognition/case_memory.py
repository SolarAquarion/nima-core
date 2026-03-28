#!/usr/bin/env python3
"""
NIMA 2.0 Phase 6 — Case Memory
================================
"Last time X happened, I did Y and it worked."

Case memories encode situation+action+outcome+confidence — the
agent_case type from EverMemOS. They fire when a matching situation
is detected in retrieval, providing actionable precedent.

Schema:
  situation   — description of the triggering context
  action      — what was done (or what should be done)
  outcome     — what happened as a result
  confidence  — 0.0–1.0 how reliable this case is
  domain      — optional topic domain (e.g., "databases", "deployment")
  memory_type — always "case"

Usage:
    cm = CaseMemory()

    # Store a case
    case_id = cm.store(
        situation="AtlasDB crashes on startup",
        action="Delete corrupt records, regenerate Prisma client",
        outcome="Server started successfully",
        confidence=0.95,
        domain="databases",
    )

    # Query relevant cases for a situation
    cases = cm.query("AtlasDB is crashing again", top_k=3)

Author: NIMA 2.0 Phase 6
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_CASE_MEMORY_DDL = """
CREATE TABLE IF NOT EXISTS case_memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    situation   TEXT NOT NULL,
    action      TEXT NOT NULL,
    outcome     TEXT NOT NULL,
    confidence  REAL NOT NULL DEFAULT 0.7,
    domain      TEXT DEFAULT 'general',
    memory_type TEXT NOT NULL DEFAULT 'case',
    use_count   INTEGER NOT NULL DEFAULT 0,
    last_used   INTEGER,
    created_at  INTEGER NOT NULL,
    source_memory_id INTEGER
);

CREATE INDEX IF NOT EXISTS idx_cm_domain ON case_memories(domain);
CREATE INDEX IF NOT EXISTS idx_cm_confidence ON case_memories(confidence DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS case_memories_fts
    USING fts5(situation, action, outcome, content='case_memories', content_rowid='id');

CREATE TRIGGER IF NOT EXISTS cm_fts_insert AFTER INSERT ON case_memories BEGIN
    INSERT INTO case_memories_fts(rowid, situation, action, outcome)
    VALUES (new.id, new.situation, new.action, new.outcome);
END;

CREATE TRIGGER IF NOT EXISTS cm_fts_update AFTER UPDATE ON case_memories BEGIN
    INSERT INTO case_memories_fts(case_memories_fts, rowid, situation, action, outcome)
    VALUES ('delete', old.id, old.situation, old.action, old.outcome);
    INSERT INTO case_memories_fts(rowid, situation, action, outcome)
    VALUES (new.id, new.situation, new.action, new.outcome);
END;

CREATE TRIGGER IF NOT EXISTS cm_fts_delete AFTER DELETE ON case_memories BEGIN
    INSERT INTO case_memories_fts(case_memories_fts, rowid, situation, action, outcome)
    VALUES ('delete', old.id, old.situation, old.action, old.outcome);
END;
"""


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------

@dataclass
class Case:
    situation: str
    action: str
    outcome: str
    confidence: float = 0.7
    domain: str = "general"
    id: Optional[int] = None
    use_count: int = 0
    last_used: Optional[int] = None
    created_at: int = field(default_factory=lambda: int(time.time()))
    source_memory_id: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "situation": self.situation,
            "action": self.action,
            "outcome": self.outcome,
            "confidence": self.confidence,
            "domain": self.domain,
            "use_count": self.use_count,
            "memory_type": "case",
        }

    def format_for_context(self) -> str:
        """Human-readable case for context injection."""
        conf_pct = int(self.confidence * 100)
        return (
            f"[CASE] Situation: {self.situation}\n"
            f"  Action: {self.action}\n"
            f"  Outcome: {self.outcome}\n"
            f"  Confidence: {conf_pct}% (used {self.use_count}x)"
        )


# ---------------------------------------------------------------------------
# CaseMemory
# ---------------------------------------------------------------------------

class CaseMemory:
    """
    Stores and retrieves case memories: situation → action → outcome.

    Retrieval uses FTS5 keyword matching on situation text, boosted by
    confidence and recency. Integrates with RRF retriever as a ranked signal.
    """

    MIN_CONFIDENCE = 0.5  # Below this, case is not returned

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._db_path = db_path or os.environ.get(
            "NIMA_DB_PATH", str(Path.home() / ".nima" / "memory" / "nima.db")
        )
        self._ensure_schema()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def store(
        self,
        situation: str,
        action: str,
        outcome: str,
        confidence: float = 0.7,
        domain: str = "general",
        source_memory_id: Optional[int] = None,
    ) -> int:
        """
        Store a new case memory. Returns the new row ID.

        Args:
            situation:        Description of the triggering situation.
            action:           What was done (or what should be done next time).
            outcome:          What resulted from the action.
            confidence:       Reliability score 0.0–1.0.
            domain:           Topic domain (optional, for filtered retrieval).
            source_memory_id: Linked memory_node id (optional).
        """
        confidence = max(0.0, min(1.0, confidence))
        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT INTO case_memories
                   (situation, action, outcome, confidence, domain, created_at, source_memory_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    situation[:500],
                    action[:500],
                    outcome[:500],
                    confidence,
                    domain[:50],
                    int(time.time()),
                    source_memory_id,
                ),
            )
            conn.commit()
            logger.debug("[case_memory] stored case id=%d domain=%s conf=%.2f", cur.lastrowid, domain, confidence)
            return cur.lastrowid
        finally:
            conn.close()

    def query(
        self,
        situation_text: str,
        top_k: int = 5,
        domain: Optional[str] = None,
        min_confidence: float = 0.5,
    ) -> List[Case]:
        """
        Retrieve cases relevant to a given situation.

        Uses FTS5 keyword matching, filtered by domain and confidence,
        then sorted by confidence descending.

        Args:
            situation_text: Description of the current situation.
            top_k:          Max cases to return.
            domain:         Optional domain filter.
            min_confidence: Minimum confidence threshold.

        Returns:
            List of Case objects, best first.
        """
        if not situation_text:
            return []

        conn = self._connect()
        try:
            # Sanitize FTS5 query: strip special chars
            fts_query = _sanitize_fts_query(situation_text[:200])

            if fts_query:
                if domain:
                    rows = conn.execute(
                        """SELECT cm.id, cm.situation, cm.action, cm.outcome,
                                  cm.confidence, cm.domain, cm.use_count, cm.last_used,
                                  cm.created_at, cm.source_memory_id
                           FROM case_memories cm
                           JOIN case_memories_fts fts ON cm.id = fts.rowid
                           WHERE fts.situation MATCH ?
                             AND cm.domain = ?
                             AND cm.confidence >= ?
                           ORDER BY cm.confidence DESC, rank
                           LIMIT ?""",
                        (fts_query, domain, min_confidence, top_k),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """SELECT cm.id, cm.situation, cm.action, cm.outcome,
                                  cm.confidence, cm.domain, cm.use_count, cm.last_used,
                                  cm.created_at, cm.source_memory_id
                           FROM case_memories cm
                           JOIN case_memories_fts fts ON cm.id = fts.rowid
                           WHERE fts.situation MATCH ?
                             AND cm.confidence >= ?
                           ORDER BY cm.confidence DESC, rank
                           LIMIT ?""",
                        (fts_query, min_confidence, top_k),
                    ).fetchall()
            else:
                # Fallback: scan by confidence when FTS query is empty
                rows = conn.execute(
                    """SELECT id, situation, action, outcome, confidence, domain,
                              use_count, last_used, created_at, source_memory_id
                       FROM case_memories WHERE confidence >= ? ORDER BY confidence DESC LIMIT ?""",
                    (min_confidence, top_k),
                ).fetchall()

            cases = [_row_to_case(r) for r in rows]

            # Update use_count for retrieved cases
            if cases:
                ids = [c.id for c in cases if c.id]
                conn.executemany(
                    "UPDATE case_memories SET use_count = use_count + 1, last_used = ? WHERE id = ?",
                    [(int(time.time()), cid) for cid in ids],
                )
                conn.commit()

            return cases

        except Exception as exc:
            logger.warning("[case_memory] query failed: %s", exc)
            return []
        finally:
            conn.close()

    def get_by_id(self, case_id: int) -> Optional[Case]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, situation, action, outcome, confidence, domain, use_count, last_used, created_at, source_memory_id FROM case_memories WHERE id = ?",
                (case_id,),
            ).fetchone()
            return _row_to_case(row) if row else None
        finally:
            conn.close()

    def update_confidence(self, case_id: int, new_confidence: float) -> bool:
        """Adjust confidence after observing a new outcome."""
        new_confidence = max(0.0, min(1.0, new_confidence))
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE case_memories SET confidence = ? WHERE id = ?",
                (new_confidence, case_id),
            )
            conn.commit()
            return True
        except Exception as exc:
            logger.warning("[case_memory] update_confidence failed: %s", exc)
            return False
        finally:
            conn.close()

    def get_ranked_ids(self, situation_text: str, top_k: int = 20) -> List[int]:
        """Return case IDs ranked by relevance — for use as RRF input signal."""
        cases = self.query(situation_text, top_k=top_k)
        return [c.id for c in cases if c.id]

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        try:
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = self._connect()
            conn.executescript(_CASE_MEMORY_DDL)
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.warning("[case_memory] _ensure_schema: %s", exc)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _row_to_case(row: tuple) -> Case:
    return Case(
        id=row[0],
        situation=row[1],
        action=row[2],
        outcome=row[3],
        confidence=row[4],
        domain=row[5],
        use_count=row[6],
        last_used=row[7],
        created_at=row[8],
        source_memory_id=row[9],
    )


def _sanitize_fts_query(text: str) -> str:
    """Sanitize text for FTS5 MATCH query — remove special chars."""
    import re
    # Remove FTS5 special chars
    clean = re.sub(r'["\'\*\:\(\)\^\~\!\-]', " ", text)
    clean = re.sub(r'\s+', " ", clean).strip()
    # FTS5 requires tokens, not empty string
    tokens = [t for t in clean.split() if len(t) >= 2]
    if not tokens:
        return ""
    # Use OR for broad matching
    return " OR ".join(tokens[:10])
