#!/usr/bin/env python3
"""
NIMA 2.0 Phase 5 — Profile Manager
=====================================
Automatic, LLM-driven user profile that evolves from conversations.
Kills manual USER.md editing.

Profile schema:
  user_id           — "nova", "david", etc.
  version           — increments on every update
  facts             — [{fact, confidence, first_seen, last_confirmed, source_memory_ids}]
  preferences       — {communication_style, active_hours, projects, ...}
  relationship_graph — {"Melissa": "wife, co-decision-maker", ...}

Pipeline:
  memorize → ProfileManager.maybe_update(messages, user_id)
            → LLM filters "profile-worthy" content (not every message)
            → Incremental merge: new facts update existing, no duplicates
            → Version bump, persist to unified nima.db

Usage:
    pm = ProfileManager()

    # Check and update profile from a conversation
    updated = await pm.maybe_update(messages, user_id="nova")

    # Load profile (used by GET /profile)
    profile = pm.load(user_id="nova")

    # Get compressed summary for context injection
    summary = pm.get_summary(user_id="nova")

Author: NIMA 2.0 Phase 5
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.unified_db import get_unified_conn

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DB schema
# ---------------------------------------------------------------------------

_PROFILES_DDL = """
CREATE TABLE IF NOT EXISTS user_profiles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    version     INTEGER NOT NULL DEFAULT 1,
    profile_json TEXT NOT NULL DEFAULT '{}',
    updated_at  TEXT NOT NULL,
    UNIQUE(user_id)
);

CREATE TABLE IF NOT EXISTS profile_facts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         TEXT NOT NULL,
    fact            TEXT NOT NULL,
    confidence      REAL NOT NULL DEFAULT 0.6,
    first_seen      TEXT NOT NULL,
    last_confirmed  TEXT NOT NULL,
    source_memory_ids TEXT DEFAULT '[]',
    FOREIGN KEY(user_id) REFERENCES user_profiles(user_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_pf_user_id ON profile_facts(user_id);
CREATE INDEX IF NOT EXISTS idx_up_user_id ON user_profiles(user_id);
"""

# ---------------------------------------------------------------------------
# LLM prompts
# ---------------------------------------------------------------------------

_PROFILE_SYSTEM = (
    "You are a profile extraction system for an AI agent. "
    "Extract only stable, long-term profile information — NOT task details or one-off events. "
    "Only extract information you are highly confident about. "
    "Return valid JSON only — no markdown, no explanation."
)

_PROFILE_EXTRACT_PROMPT = """Review this conversation and extract any stable profile facts about the user.

ONLY extract:
- Personal details (name, family, location)
- Consistent preferences or working style
- Long-term projects or roles
- Relationship information (colleagues, family)
- Communication preferences

Do NOT extract:
- Temporary tasks, bugs, or one-off events
- Information with confidence < 0.7

Conversation:
{conversation}

Return JSON:
{{
  "has_profile_content": true/false,
  "facts": [
    {{"fact": "<concise fact>", "confidence": <0.7-1.0>, "category": "<personal|work|preference|relationship>"}}
  ],
  "preferences": {{
    "<key>": "<value>"
  }},
  "relationships": {{
    "<name>": "<role/description>"
  }}
}}

If no profile-worthy content is found, return {{"has_profile_content": false, "facts": [], "preferences": {{}}, "relationships": {{}}}}"""

_DEDUP_SYSTEM = (
    "You are merging profile facts. Remove duplicates and contradictions, keeping the most recent/confident version. "
    "Return valid JSON only."
)

_DEDUP_PROMPT = """Merge these profile facts for user '{user_id}'. Remove duplicates, keep highest confidence version of conflicting facts.

Existing facts:
{existing}

New facts:
{new}

Return the merged list as JSON:
{{
  "facts": [
    {{"fact": "<fact>", "confidence": <float>}}
  ]
}}"""


# ---------------------------------------------------------------------------
# Profile dataclass
# ---------------------------------------------------------------------------


@dataclass
class UserProfile:
    user_id: str
    version: int = 1
    facts: List[Dict[str, Any]] = field(default_factory=list)
    preferences: Dict[str, Any] = field(default_factory=dict)
    relationship_graph: Dict[str, str] = field(default_factory=dict)
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "version": self.version,
            "facts": self.facts,
            "preferences": self.preferences,
            "relationship_graph": self.relationship_graph,
            "updated_at": self.updated_at,
        }

    def get_summary(self, max_facts: int = 5) -> str:
        """Compressed profile summary for context injection."""
        if not self.facts and not self.preferences and not self.relationship_graph:
            return ""

        lines = [f"## User Profile: {self.user_id}"]

        if self.facts:
            top_facts = sorted(
                self.facts, key=lambda f: f.get("confidence", 0), reverse=True
            )
            for fact in top_facts[:max_facts]:
                lines.append(f"- {fact['fact']}")

        if self.preferences:
            prefs = ", ".join(
                f"{k}: {v}" for k, v in list(self.preferences.items())[:3]
            )
            lines.append(f"Preferences: {prefs}")

        if self.relationship_graph:
            rels = ", ".join(
                f"{k} ({v})" for k, v in list(self.relationship_graph.items())[:3]
            )
            lines.append(f"Relationships: {rels}")

        return "\n".join(lines)


# ---------------------------------------------------------------------------
# ProfileManager
# ---------------------------------------------------------------------------


class ProfileManager:
    """
    Automatic evolving user profile manager.

    On every memorize call, checks if the conversation contains profile-worthy
    content. If so, extracts and merges into the stored profile.

    Confidence threshold: 0.6 (facts below this are not stored)
    Update frequency: every conversation (fast path skips LLM if no signals)
    """

    CONFIDENCE_THRESHOLD = 0.6
    FAST_SKIP_THRESHOLD = 20  # Characters — skip LLM for very short messages

    def __init__(
        self,
        db_path: Optional[str] = None,
        api_key: Optional[str] = None,
        model: str = "claude-haiku-4-5-20251001",
    ) -> None:
        self._db_path = str(Path(db_path) if db_path else NIMA_DB_PATH)
        self._model = model
        self._api_key = api_key or self._resolve_api_key()
        self._available = bool(self._api_key)
        self._ensure_db()

        if not self._available:
            logger.warning(
                "[profile_mgr] No Anthropic API key — profile extraction disabled"
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def maybe_update(
        self,
        messages: List[Dict[str, Any]],
        user_id: str,
        memory_ids: Optional[List[int]] = None,
    ) -> bool:
        """
        Check conversation for profile-worthy content and update if found.

        Returns True if the profile was updated.
        Called from the memorize pipeline (fire-and-forget).
        """
        if not self._available:
            return False
        if not messages:
            return False

        conversation_text = _format_conversation(messages)
        if len(conversation_text) < self.FAST_SKIP_THRESHOLD:
            return False

        # Quick heuristic filter: skip conversations with no profile signals
        if not _has_profile_signals(conversation_text):
            return False

        try:
            extracted = await asyncio.get_running_loop().run_in_executor(
                None, self._llm_extract_sync, conversation_text
            )
        except Exception as exc:
            logger.warning("[profile_mgr] extraction failed: %s", exc)
            return False

        if not extracted.get("has_profile_content"):
            return False

        return self._merge_and_persist(user_id, extracted, memory_ids or [])

    def load(self, user_id: str) -> UserProfile:
        """Load the current profile for a user. Returns empty profile if not found."""
        try:
            conn = self._connect()
            row = conn.execute(
                "SELECT profile_json, version, updated_at FROM user_profiles WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            conn.close()

            if not row:
                return UserProfile(user_id=user_id)

            data = json.loads(row[0])
            return UserProfile(
                user_id=user_id,
                version=row[1],
                facts=data.get("facts", []),
                preferences=data.get("preferences", {}),
                relationship_graph=data.get("relationship_graph", {}),
                updated_at=row[2],
            )
        except Exception as exc:
            logger.warning("[profile_mgr] load failed for %s: %s", user_id, exc)
            return UserProfile(user_id=user_id)

    def get_summary(self, user_id: str, max_facts: int = 5) -> str:
        """Get compressed profile summary for context injection."""
        return self.load(user_id).get_summary(max_facts=max_facts)

    def seed_from_user_md(self, user_md_path: str, user_id: str = "nova") -> bool:
        """
        Seed the profile from an existing USER.md file.
        Parses markdown structure into facts/preferences.
        Only seeds if no profile exists yet.
        """
        path = Path(user_md_path)
        if not path.exists():
            logger.warning("[profile_mgr] USER.md not found: %s", user_md_path)
            return False

        existing = self.load(user_id)
        if existing.facts:
            logger.info(
                "[profile_mgr] Profile already seeded for %s — skipping", user_id
            )
            return False

        try:
            content = path.read_text(encoding="utf-8")
            facts = _parse_user_md(content)
            now = datetime.now(timezone.utc).isoformat()
            profile_data = {
                "facts": [
                    {
                        "fact": f,
                        "confidence": 0.9,
                        "first_seen": now,
                        "last_confirmed": now,
                    }
                    for f in facts
                ],
                "preferences": {},
                "relationship_graph": {},
            }
            self._save_profile(user_id, profile_data, version=1)
            logger.info(
                "[profile_mgr] Seeded profile for %s with %d facts from USER.md",
                user_id,
                len(facts),
            )
            return True
        except Exception as exc:
            logger.warning("[profile_mgr] seed_from_user_md failed: %s", exc)
            return False

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _ensure_db(self) -> None:
        try:
            conn = self._connect()
            conn.executescript(_PROFILES_DDL)
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.warning("[profile_mgr] _ensure_db failed: %s", exc)

    def _connect(self):
        conn = get_unified_conn(self._db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _llm_extract_sync(self, conversation: str) -> Dict[str, Any]:
        """Call Anthropic API to extract profile content."""
        import urllib.request

        prompt = _PROFILE_EXTRACT_PROMPT.format(conversation=conversation[:3000])
        payload = json.dumps(
            {
                "model": self._model,
                "max_tokens": 600,
                "system": _PROFILE_SYSTEM,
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
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())

        raw = data["content"][0]["text"].strip()
        # Strip markdown fences
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        return json.loads(raw)

    def _merge_and_persist(
        self,
        user_id: str,
        extracted: Dict[str, Any],
        memory_ids: List[int],
    ) -> bool:
        """Merge extracted profile data into existing profile and save."""
        existing = self.load(user_id)
        today = datetime.now(timezone.utc).date().isoformat()

        # Merge facts — simple dedup by normalized fact text
        existing_facts_set = {f["fact"].lower().strip() for f in existing.facts}
        new_facts = []
        for f in extracted.get("facts", []):
            if f.get("confidence", 0) < self.CONFIDENCE_THRESHOLD:
                continue
            fact_text = f.get("fact", "").strip()
            if not fact_text:
                continue
            if fact_text.lower() in existing_facts_set:
                # Update last_confirmed on existing
                for ef in existing.facts:
                    if ef["fact"].lower() == fact_text.lower():
                        ef["last_confirmed"] = today
                        ef["confidence"] = max(
                            ef.get("confidence", 0.6), f.get("confidence", 0.6)
                        )
                        if memory_ids:
                            existing_ids = ef.get("source_memory_ids", [])
                            ef["source_memory_ids"] = list(
                                set(existing_ids + memory_ids)
                            )
            else:
                new_facts.append(
                    {
                        "fact": fact_text,
                        "confidence": f.get("confidence", 0.6),
                        "first_seen": today,
                        "last_confirmed": today,
                        "source_memory_ids": memory_ids,
                    }
                )

        all_facts = existing.facts + new_facts

        # Merge preferences
        prefs = dict(existing.preferences)
        for k, v in extracted.get("preferences", {}).items():
            prefs[k] = v

        # Merge relationship graph
        rels = dict(existing.relationship_graph)
        for k, v in extracted.get("relationships", {}).items():
            rels[k] = v

        profile_data = {
            "facts": all_facts,
            "preferences": prefs,
            "relationship_graph": rels,
        }

        return self._save_profile(user_id, profile_data, version=existing.version + 1)

    def _save_profile(
        self, user_id: str, profile_data: Dict[str, Any], version: int = 1
    ) -> bool:
        """Upsert profile to DB."""
        try:
            now = datetime.now(timezone.utc).isoformat()
            conn = self._connect()
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """INSERT INTO user_profiles (user_id, version, profile_json, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                   version=excluded.version,
                   profile_json=excluded.profile_json,
                   updated_at=excluded.updated_at""",
                (user_id, version, json.dumps(profile_data), now),
            )
            conn.commit()
            conn.close()
            logger.debug("[profile_mgr] saved profile for %s v%d", user_id, version)
            return True
        except Exception as exc:
            logger.warning("[profile_mgr] _save_profile failed: %s", exc)
            return False

    @staticmethod
    def _resolve_api_key() -> Optional[str]:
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_PROFILE_SIGNAL_WORDS = frozenset(
    {
        "david",
        "melissa",
        "phil",
        "nova",
        "lilu",
        "prefer",
        "prefers",
        "always",
        "never",
        "usually",
        "my ",
        "i am",
        "i'm",
        "i have",
        "i work",
        "i use",
        "wife",
        "husband",
        "child",
        "family",
        "project",
        "years",
        "old",
        "birthday",
    }
)


def _has_profile_signals(text: str) -> bool:
    """Fast heuristic: does this text plausibly contain profile information?"""
    text_lower = text.lower()
    return any(signal in text_lower for signal in _PROFILE_SIGNAL_WORDS)


def _format_conversation(messages: List[Dict[str, Any]]) -> str:
    """Format messages list into a readable conversation string."""
    lines = []
    for m in messages:
        role = m.get("role", "unknown")
        content = m.get("content", "")
        if isinstance(content, list):
            content = " ".join(
                b.get("text", "")
                for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            )
        lines.append(f"{role.upper()}: {str(content)[:500]}")
    return "\n".join(lines)


def _parse_user_md(content: str) -> List[str]:
    """
    Parse USER.md markdown into a flat list of fact strings.
    Extracts bullet points and notable lines.
    """
    facts = []
    for line in content.split("\n"):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Bullet points
        if line.startswith(("- ", "* ", "+ ")):
            fact = line[2:].strip()
            if len(fact) > 10:
                facts.append(fact)
        # Key: Value lines
        elif ":" in line and not line.startswith("```"):
            parts = line.split(":", 1)
            if len(parts[0].split()) <= 4:  # Short key
                fact = line.strip()
                if len(fact) > 10:
                    facts.append(fact)
    return facts[:50]  # Cap at 50 seed facts
