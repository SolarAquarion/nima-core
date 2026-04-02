#!/usr/bin/env python3
"""
NIMA 2.0 Phase 4 — MemCell Extractor
======================================
LLM-based structured memory extraction.

Transforms raw conversation text into structured MemCells:
  core_fact       — one sentence distillation
  entities        — people, projects, concepts mentioned
  topic           — domain category
  affect_signal   — emotional tone: neutral | positive | negative | intense
  importance_hint — 0.0–1.0 estimated importance
  memory_type     — episodic | semantic | procedural | profile | skill | case | synthesis
  relationships   — [{from, to, relation}] for auto graph-edge creation

Pipeline:
  capture → raw text → MemCellExtractor (async/batched) → enriched MemCell
  → unified SQLite memory graph edges auto-created from relationships

Real-time extraction: importance_hint > 0.8
Batched extraction:   run during dream consolidation for everything else

Usage:
    extractor = MemCellExtractor()

    # Single extraction (async)
    cell = await extractor.extract("David fixed the AtlasDB crash by deleting corrupt records")
    print(cell.core_fact)

    # Batch extraction (async)
    cells = await extractor.extract_batch(memory_texts)

    # Sync fallback (for non-async contexts)
    cell = extractor.extract_sync(text)

Author: NIMA 2.0 Phase 4
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# MemCell dataclass
# ---------------------------------------------------------------------------

VALID_MEMORY_TYPES = frozenset(
    {"episodic", "semantic", "procedural", "profile", "skill", "case", "synthesis"}
)

VALID_AFFECT_SIGNALS = frozenset({"neutral", "positive", "negative", "intense"})


@dataclass
class MemoryKernel:
    """Structured memory cell produced by MemCellExtractor."""

    core_fact: str
    entities: List[str] = field(default_factory=list)
    topic: str = "general"
    affect_signal: str = "neutral"
    importance_hint: float = 0.5
    memory_type: str = "episodic"
    relationships: List[Dict[str, str]] = field(default_factory=list)

    # Source metadata
    source_text: str = ""
    extraction_timestamp: int = field(default_factory=lambda: int(time.time()))
    extraction_method: str = "llm"  # "llm" | "heuristic" | "passthrough"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "core_fact": self.core_fact,
            "entities": self.entities,
            "topic": self.topic,
            "affect_signal": self.affect_signal,
            "importance_hint": self.importance_hint,
            "memory_type": self.memory_type,
            "relationships": self.relationships,
            "source_text": self.source_text[:200],
            "extraction_timestamp": self.extraction_timestamp,
            "extraction_method": self.extraction_method,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MemoryKernel":
        return cls(
            core_fact=d.get("core_fact", ""),
            entities=d.get("entities", []),
            topic=d.get("topic", "general"),
            affect_signal=d.get("affect_signal", "neutral"),
            importance_hint=float(d.get("importance_hint", 0.5)),
            memory_type=d.get("memory_type", "episodic"),
            relationships=d.get("relationships", []),
            source_text=d.get("source_text", ""),
            extraction_timestamp=d.get("extraction_timestamp", int(time.time())),
            extraction_method=d.get("extraction_method", "llm"),
        )


# ---------------------------------------------------------------------------
# Extraction prompt
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = (
    "You are a memory extraction system for an AI agent named Nova. "
    "Extract structured facts from conversation text. Be concise and precise. "
    "Always return valid JSON — no markdown, no code fences, nothing else."
)

_EXTRACTION_PROMPT_TEMPLATE = """From this conversation segment, extract a structured memory.

Text:
{text}

Return a JSON object with exactly these fields:
{{
  "core_fact": "<one sentence distillation — the single most important thing>",
  "entities": ["<person/project/concept names mentioned — max 8>"],
  "topic": "<domain category: e.g. software, personal, system, project, health, finance>",
  "affect_signal": "<one of: neutral | positive | negative | intense>",
  "importance_hint": <float 0.0-1.0>,
  "memory_type": "<one of: episodic | semantic | procedural | profile | skill | case | synthesis>",
  "relationships": [
    {{"from": "<entity A>", "to": "<entity B>", "relation": "<relation type>"}}
  ]
}}

Guidelines:
- core_fact: distill to a single declarative sentence
- importance_hint: 0.9+ for decisions, bugs fixed, major events; 0.5 for routine; 0.2 for small talk
- memory_type: episodic=what happened, semantic=fact/knowledge, procedural=how-to, profile=about a person, skill=agent capability, case=situation+outcome, synthesis=cross-domain insight
- relationships: only include clearly stated connections (person works on project, tool solved problem, etc.)
- Return ONLY the JSON object, no explanation"""


# ---------------------------------------------------------------------------
# MemCellExtractor
# ---------------------------------------------------------------------------


class MemoryKernelExtractor:
    """
    LLM-based structured memory extraction.

    Uses Anthropic API (claude-haiku-4-5) by default for cost efficiency.
    Falls back to heuristic extraction if LLM is unavailable.

    Real-time: importance_hint > HIGH_IMPORTANCE_THRESHOLD
    Batched:   everything else, during dream consolidation
    """

    HIGH_IMPORTANCE_THRESHOLD = 0.8
    BATCH_SIZE = 10
    LLM_TIMEOUT_SECS = 20
    MAX_TEXT_LENGTH = 2000  # Characters sent to LLM

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "claude-haiku-4-5-20251001",
        db_path: Optional[str] = None,
    ) -> None:
        """
        Args:
            api_key:  Anthropic API key. Resolved via doppler or env if not provided.
            model:    Claude model to use for extraction.
            db_path:  Path to nima.db for storing extracted fields.
        """
        self._model = model
        self._api_key = api_key or self._resolve_api_key()
        self._db_path = str(Path(db_path) if db_path else NIMA_DB_PATH)
        self._available = bool(self._api_key)
        if not self._available:
            logger.warning(
                "[memcell] No Anthropic API key — falling back to heuristic extraction"
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def extract(self, text: str) -> MemoryKernel:
        """
        Extract a MemCell from text asynchronously.

        Uses LLM if available, else heuristic fallback.
        """
        if not text or not text.strip():
            return self._passthrough_cell(text)
        truncated = text[: self.MAX_TEXT_LENGTH]
        if self._available:
            try:
                return await asyncio.get_running_loop().run_in_executor(
                    None, self._llm_extract_sync, truncated
                )
            except Exception as exc:
                logger.warning(
                    "[memcell] LLM extraction failed, using heuristic: %s", exc
                )
        return self._heuristic_extract(text)

    async def extract_batch(self, texts: List[str]) -> List[MemoryKernel]:
        """
        Extract MemCells for a batch of texts concurrently.

        Splits into chunks of BATCH_SIZE and runs concurrently.
        """
        results: List[MemoryKernel] = []
        for i in range(0, len(texts), self.BATCH_SIZE):
            chunk = texts[i : i + self.BATCH_SIZE]
            cells = await asyncio.gather(
                *[self.extract(t) for t in chunk],
                return_exceptions=True,
            )
            for cell in cells:
                if isinstance(cell, BaseException):
                    logger.warning("[memcell] batch item failed: %s", cell)
                    results.append(self._heuristic_extract(""))
                else:
                    results.append(cell)
        return results

    def extract_sync(self, text: str) -> MemoryKernel:
        """Synchronous extraction for non-async contexts."""
        if not text or not text.strip():
            return self._passthrough_cell(text)
        truncated = text[: self.MAX_TEXT_LENGTH]
        if self._available:
            try:
                return self._llm_extract_sync(truncated)
            except Exception as exc:
                logger.warning(
                    "[memcell] LLM extraction failed, using heuristic: %s", exc
                )
        return self._heuristic_extract(text)

    def should_extract_realtime(self, importance_hint: float) -> bool:
        """Returns True if importance warrants real-time (not batched) extraction."""
        return importance_hint >= self.HIGH_IMPORTANCE_THRESHOLD

    # ------------------------------------------------------------------
    # DB persistence helpers
    # ------------------------------------------------------------------

    def persist_to_db(self, memory_id: int, cell: MemoryKernel) -> bool:
        """
        Write extracted MemCell fields to memory_nodes columns.
        Requires Phase 4 migration (columns must exist).

        Returns True on success.
        """
        conn = None
        try:
            conn = get_unified_conn(self._db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """UPDATE memory_nodes SET
                   core_fact = ?,
                   entities = ?,
                   topic = ?,
                   affect_signal = ?,
                   importance_hint = ?,
                   memory_type = ?,
                   relationships = ?,
                   extraction_status = ?
                   WHERE id = ?""",
                (
                    cell.core_fact,
                    json.dumps(cell.entities),
                    cell.topic,
                    cell.affect_signal,
                    cell.importance_hint,
                    cell.memory_type,
                    json.dumps(cell.relationships),
                    "done",
                    memory_id,
                ),
            )
            conn.commit()
            return True
        except Exception as exc:
            logger.warning(
                "[memcell] persist_to_db failed for id=%d: %s", memory_id, exc
            )
            return False
        finally:
            if conn is not None:
                conn.close()

    def create_graph_edges_from_cell(self, memory_id: int, cell: MemoryKernel) -> int:
        """
        Auto-create graph edges from cell.relationships array.

        Each relationship {from, to, relation} becomes an entity pair + edge in
        the memory_edges table. Returns number of edges created.
        """
        if not cell.relationships:
            return 0

        created = 0
        try:
            conn = get_unified_conn(self._db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys = ON")
            now_ts = int(time.time() * 1000)

            for rel in cell.relationships:
                from_name = rel.get("from", "").strip()[:100]
                to_name = rel.get("to", "").strip()[:100]
                relation = rel.get("relation", "related_to").strip()[:50]

                if not from_name or not to_name:
                    continue

                # Upsert entities
                for name in (from_name, to_name):
                    conn.execute(
                        "INSERT OR IGNORE INTO memory_nodes "
                        "(timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) "
                        "VALUES (?, 'semantic', ?, ?, 'system', '{}', 'memcell', '', ?, 0.5)",
                        (
                            now_ts,
                            f"Entity: {name}",
                            name[:80],
                            f"entity_{hashlib.md5(name.encode()).hexdigest()[:8]}",
                        ),
                    )

                # Look up entity IDs by text content (entities stored as semantic nodes)
                from_row = conn.execute(
                    "SELECT id FROM memory_nodes WHERE layer='semantic' AND summary=? ORDER BY id DESC LIMIT 1",
                    (from_name[:80],),
                ).fetchone()
                to_row = conn.execute(
                    "SELECT id FROM memory_nodes WHERE layer='semantic' AND summary=? ORDER BY id DESC LIMIT 1",
                    (to_name[:80],),
                ).fetchone()

                if from_row and to_row:
                    conn.execute(
                        "INSERT OR IGNORE INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, ?, ?)",
                        (from_row[0], to_row[0], relation, 0.7),
                    )
                    created += 1

            conn.commit()
            conn.close()
        except Exception as exc:
            logger.warning("[memcell] create_graph_edges failed: %s", exc)

        return created

    def get_pending_memories(self, limit: int = 100) -> List[Dict[str, Any]]:
        """
        Return memory_nodes rows where extraction_status = 'pending'.
        Used by dream consolidation for batched extraction.
        """
        results = []
        try:
            conn = get_unified_conn(self._db_path)
            rows = conn.execute(
                "SELECT id, text, fe_score FROM memory_nodes "
                "WHERE COALESCE(extraction_status, ?) = ? AND text IS NOT NULL AND text != '' "
                "ORDER BY timestamp DESC LIMIT ?",
                ("pending", "pending", limit),
            ).fetchall()
            conn.close()
            results = [{"id": r[0], "text": r[1], "fe_score": r[2]} for r in rows]
        except Exception as exc:
            logger.debug("[memcell] get_pending_memories: %s", exc)
        return results

    # ------------------------------------------------------------------
    # Internal: LLM extraction
    # ------------------------------------------------------------------

    def _llm_extract_sync(self, text: str) -> MemoryKernel:
        """Call Anthropic API synchronously and parse response."""
        import urllib.request

        prompt = _EXTRACTION_PROMPT_TEMPLATE.format(text=text)
        payload = json.dumps(
            {
                "model": self._model,
                "max_tokens": 400,
                "system": _SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode()

        api_key = self._api_key or ""
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=payload,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=self.LLM_TIMEOUT_SECS) as resp:
            data = json.loads(resp.read().decode())

        raw_text = data["content"][0]["text"].strip()
        return self._parse_llm_response(raw_text, text)

    def _parse_llm_response(self, raw: str, source_text: str) -> MemoryKernel:
        """Parse LLM JSON output into a MemCell, with validation."""
        # Strip markdown code fences if present
        clean = raw
        if clean.startswith("```"):
            lines = clean.split("\n")
            clean = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        try:
            d = json.loads(clean)
        except json.JSONDecodeError:
            # Try extracting first {...} block
            import re

            m = re.search(r"\{.*\}", clean, re.DOTALL)
            if m:
                try:
                    d = json.loads(m.group())
                except json.JSONDecodeError:
                    return self._heuristic_extract(source_text)
            else:
                return self._heuristic_extract(source_text)

        # Validate and sanitize
        memory_type = d.get("memory_type", "episodic")
        if memory_type not in VALID_MEMORY_TYPES:
            memory_type = "episodic"

        affect_signal = d.get("affect_signal", "neutral")
        if affect_signal not in VALID_AFFECT_SIGNALS:
            affect_signal = "neutral"

        importance = float(d.get("importance_hint", 0.5))
        importance = max(0.0, min(1.0, importance))

        entities = d.get("entities", [])
        if not isinstance(entities, list):
            entities = []
        entities = [str(e)[:80] for e in entities[:8]]

        relationships = d.get("relationships", [])
        if not isinstance(relationships, list):
            relationships = []
        valid_rels = []
        for r in relationships[:10]:
            if isinstance(r, dict) and r.get("from") and r.get("to"):
                valid_rels.append(
                    {
                        "from": str(r["from"])[:80],
                        "to": str(r["to"])[:80],
                        "relation": str(r.get("relation", "related_to"))[:50],
                    }
                )

        return MemoryKernel(
            core_fact=str(d.get("core_fact", source_text[:100])),
            entities=entities,
            topic=str(d.get("topic", "general"))[:50],
            affect_signal=affect_signal,
            importance_hint=importance,
            memory_type=memory_type,
            relationships=valid_rels,
            source_text=source_text,
            extraction_method="llm",
        )

    # ------------------------------------------------------------------
    # Internal: heuristic fallback
    # ------------------------------------------------------------------

    def _heuristic_extract(self, text: str) -> MemoryKernel:
        """
        Fast heuristic extraction when LLM is unavailable.
        Uses keyword matching for affect/type detection and text truncation for core_fact.
        """
        text = text or ""
        core_fact = text[:120].replace("\n", " ").strip()
        if not core_fact:
            core_fact = "(no text)"

        # Simple affect detection
        text_lower = text.lower()
        affect_signal = "neutral"
        if any(w in text_lower for w in ("error", "fail", "crash", "broken", "bug")):
            affect_signal = "negative"
        elif any(
            w in text_lower for w in ("fixed", "solved", "great", "success", "done")
        ):
            affect_signal = "positive"
        elif any(w in text_lower for w in ("urgent", "critical", "emergency", "alert")):
            affect_signal = "intense"

        # Simple type detection
        memory_type = "episodic"
        if any(w in text_lower for w in ("how to", "steps:", "procedure:", "guide:")):
            memory_type = "procedural"
        elif any(
            w in text_lower
            for w in ("david", "melissa", "phil", "prefers", "always", "never")
        ):
            memory_type = "profile"
        elif any(
            w in text_lower
            for w in ("fixed", "resolved", "tried", "worked", "confidence")
        ):
            memory_type = "case"

        # Rough importance
        importance = 0.4
        if any(
            w in text_lower
            for w in ("important", "critical", "must", "never", "always", "remember")
        ):
            importance = 0.75

        return MemoryKernel(
            core_fact=core_fact,
            entities=[],
            topic="general",
            affect_signal=affect_signal,
            importance_hint=importance,
            memory_type=memory_type,
            relationships=[],
            source_text=text,
            extraction_method="heuristic",
        )

    def _passthrough_cell(self, text: str) -> MemoryKernel:
        return MemoryKernel(
            core_fact="(empty input)",
            source_text=text or "",
            extraction_method="passthrough",
        )

    # ------------------------------------------------------------------
    # Internal: API key resolution
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_api_key() -> Optional[str]:
        """Resolve Anthropic API key: env → doppler → None."""
        key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if key:
            return key
        try:
            result = subprocess.run(
                ["doppler", "secrets", "get", "ANTHROPIC_API_KEY", "--plain"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass
        return None
