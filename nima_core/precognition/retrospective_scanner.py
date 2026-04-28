"""RetrospectiveScanner — LLM-driven follow-up extraction from recent memories.

Queries memory_nodes for recent episodic memories, batches them through an LLM
prompt, parses the JSON response, applies a recency boost to urgency scores,
deduplicates by subject, and returns a list of follow-up item dicts ready for
storage via FollowUpStore.

Usage:
    from nima_core.precognition.retrospective_scanner import RetrospectiveScanner

    scanner = RetrospectiveScanner(db_path=Path("~/.nima/memory/nima.db"))
    items = scanner.scan()
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from contextlib import closing

from nima_core.llm_client import llm_complete
from nima_core.storage.open import open_nima_db

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "You are a memory analysis assistant. "
    "Identify unresolved tasks, open questions, and pending follow-ups "
    "from the provided memory excerpts. "
    "Return ONLY a JSON array — no prose, no markdown fences."
)

_USER_TEMPLATE = """\
Review the following memory excerpts and identify items that require follow-up.
For each item return a JSON object with keys:
  "type"         : "task" | "project" | "person" | "issue" | "decision"
  "subject"      : concise label (max 80 chars)
  "summary"      : one-sentence explanation of what is unresolved
  "last_seen_days": approximate days since last mentioned (integer)
  "urgency"      : float 0.0–1.0 (higher = more urgent)
  "memory_ids"   : list of memory id strings that support this item

Memories (id | days_ago | content):
{memories_block}

Return a JSON array. If nothing requires follow-up, return [].
"""



class RetrospectiveScanner:
    """Scan recent episodic memories and extract follow-up items via LLM."""

    def __init__(
        self,
        db_path: Path,
        lookback_days: int = 14,
        batch_size: int = 40,
        max_tokens: int = 2048,
    ) -> None:
        self.db_path = Path(db_path)
        self.lookback_days = lookback_days
        self.batch_size = batch_size
        self.max_tokens = max_tokens

    # ── Public API ────────────────────────────────────────────────────────────

    def scan(self) -> List[Dict[str, Any]]:
        """Run the scan and return a list of follow-up item dicts.

        Each dict has keys: id, type, subject, summary, last_seen_ms,
        urgency, memory_ids, scanned_at_ms.
        Returns [] on error or when no memories found.
        """
        memories = self._fetch_memories()
        if not memories:
            return []

        raw_items: List[Dict[str, Any]] = []
        for batch in self._batches(memories):
            raw_items.extend(self._call_llm(batch))

        return self._postprocess(raw_items)

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _fetch_memories(self) -> List[Dict[str, Any]]:
        """Query memory_nodes for recent non-ghost episodic memories."""
        cutoff_ms = int(time.time() * 1000) - (self.lookback_days * 86_400_000)
        try:
            with closing(open_nima_db(self.db_path)) as conn:
                rows = conn.execute(
                    """SELECT id, text, timestamp
                       FROM memory_nodes
                       WHERE is_ghost = 0 AND timestamp >= ?
                       ORDER BY timestamp DESC
                       LIMIT ?""",
                    (cutoff_ms, self.batch_size * 10),
                ).fetchall()
        except Exception as exc:
            logger.warning("RetrospectiveScanner: memory fetch failed: %s", exc)
            return []

        now_ms = int(time.time() * 1000)
        result = []
        for row in rows:
            mem_id, text, ts = row
            days_ago = max(0, round((now_ms - (ts or 0)) / 86_400_000))
            result.append({"id": str(mem_id), "content": text or "", "days_ago": days_ago})
        return result

    def _batches(self, memories: List[Dict[str, Any]]):
        """Yield memory lists of at most batch_size."""
        for i in range(0, len(memories), self.batch_size):
            yield memories[i : i + self.batch_size]

    def _call_llm(self, batch: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Format a batch, call the LLM, and parse the JSON response."""
        lines = [
            f"{m['id']} | {m['days_ago']}d | {m['content'][:200]}"
            for m in batch
        ]
        prompt = _USER_TEMPLATE.format(memories_block="\n".join(lines))
        try:
            raw = llm_complete(prompt, system=_SYSTEM_PROMPT, max_tokens=self.max_tokens, timeout=60)
        except Exception as exc:
            logger.warning("RetrospectiveScanner: LLM call failed: %s", exc)
            return []
        if not raw:
            logger.warning("RetrospectiveScanner: LLM returned no response (model unavailable?)")
            return []
        return self._parse_response(raw)

    def _parse_response(self, response: str) -> List[Dict[str, Any]]:
        """Parse JSON array from LLM response, returning [] on failure."""
        text = (response or "").strip()
        # Strip markdown fences if present
        if text.startswith("```"):
            lines = text.splitlines()
            text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError) as exc:
            logger.warning("RetrospectiveScanner: failed to parse LLM JSON: %s", exc)
            return []
        if not isinstance(parsed, list):
            logger.warning("RetrospectiveScanner: LLM returned non-list JSON")
            return []
        return [item for item in parsed if isinstance(item, dict)]

    def _dedup(self, items: list) -> list:
        """Keep highest-urgency item per normalized subject."""
        best: dict = {}
        for item in items:
            key = item.get("subject", "").strip().lower()
            if not key:
                continue
            if key not in best or float(item.get("urgency", 0)) > float(best[key].get("urgency", 0)):
                best[key] = item
        return list(best.values())

    def _recency_boost(self, item: dict) -> dict:
        """Apply recency boost and enforce urgency floor of 0.3."""
        age = int(item.get("last_seen_days", self.lookback_days))
        if age <= 3:
            boost = 0.15
        elif age <= 7:
            boost = 0.05
        else:
            boost = 0.0
        item["urgency"] = min(1.0, max(0.3, float(item.get("urgency", 0.5)) + boost))
        return item

    def _postprocess(self, raw_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Deduplicate by highest urgency, apply recency boost, add required fields, sort DESC."""
        now_ms = int(time.time() * 1000)

        # Dedup keeping highest-urgency item per subject
        deduped = self._dedup(raw_items)

        result = []
        for item in deduped:
            subject = str(item.get("subject", "")).strip()
            if not subject:
                continue

            days = int(item.get("last_seen_days", 0))
            last_seen_ms = now_ms - (days * 86_400_000)

            # Apply recency boost and urgency floor
            item = self._recency_boost(item)

            memory_ids: List[str] = [
                str(mid) for mid in item.get("memory_ids", [])
            ]

            result.append({
                "id": str(uuid.uuid4()),
                "type": str(item.get("type", "task")),
                "subject": subject,
                "summary": str(item.get("summary", "")),
                "last_seen_ms": last_seen_ms,
                "urgency": round(float(item["urgency"]), 4),
                "memory_ids": memory_ids,
                "scanned_at_ms": now_ms,
            })

        # Sort by urgency descending
        result.sort(key=lambda x: x["urgency"], reverse=True)
        return result


__all__ = ["RetrospectiveScanner"]
