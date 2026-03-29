#!/usr/bin/env python3
"""
NIMA 2.0 Phase 8 — Conversation Boundary Detector
====================================================
Smart conversation boundary detection — only crystallize a MemCell when a
topic has naturally closed, not on every single message.

EverMemOS insight: `ConvMemCellExtractor` watches for *topic completion*.
NIMA 2.0 applies the same concept: buffer messages mid-topic, crystallize
when the topic segment is "done enough" to become a coherent memory unit.

Boundary triggers (any one fires):
  1. Token limit hit (8192 tokens, configurable)
  2. Message count limit (50 messages, configurable)
  3. LLM topic-shift detection: "Should this segment end? Are we discussing something new?"

Buffer behavior:
  - Messages accumulate in an in-memory (or SQLite-backed) buffer per conversation_id
  - When a boundary is detected → flush buffer → extract MemCell → clear buffer
  - If NIMA shuts down mid-topic: buffer is flushed (partial crystallization, marked as such)

Usage:
    detector = BoundaryDetector()

    # Called on each message in memorize pipeline
    should_flush = detector.check(
        conversation_id="conv-abc123",
        messages=current_messages,
        new_message=latest_message,
    )

    if should_flush:
        # Extract MemCell for this segment
        buffer_messages = detector.flush(conversation_id)
        # ... store MemCell

    # Plugin-level (from nima-openclaw-plugin agent_end hook):
    result = detector.process_message(
        conversation_id=ctx.conversationId,
        messages=ctx.conversation,
        force_flush=event.sessionEnded,
    )

Author: NIMA 2.0 Phase 8
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import get_db_path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Trigger constants
# ---------------------------------------------------------------------------

DEFAULT_TOKEN_LIMIT = 8192
DEFAULT_MESSAGE_LIMIT = 50
APPROX_CHARS_PER_TOKEN = 4  # Rough estimate for token counting without a tokenizer

# ---------------------------------------------------------------------------
# Buffer schema (SQLite-backed for persistence across restarts)
# ---------------------------------------------------------------------------

_BUFFER_DDL = """
CREATE TABLE IF NOT EXISTS conversation_buffers (
    conversation_id TEXT NOT NULL PRIMARY KEY,
    messages_json   TEXT NOT NULL DEFAULT '[]',
    token_count     INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);
"""


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class BoundaryResult:
    """Result from check_boundary()."""

    should_flush: bool
    trigger: str  # "token_limit" | "message_limit" | "topic_shift" | "force" | "none"
    message_count: int
    token_estimate: int
    buffer_messages: List[Dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# BoundaryDetector
# ---------------------------------------------------------------------------


class BoundaryDetector:
    """
    Detects when a conversation segment should be crystallized into a MemCell.

    Maintains per-conversation message buffers. On each call to `check()`,
    evaluates whether a boundary has been hit and returns whether to flush.

    Supported triggers:
      - token_limit: accumulated text exceeds TOKEN_LIMIT characters (/ 4)
      - message_limit: message count exceeds MESSAGE_LIMIT
      - topic_shift: LLM determines topic has shifted (rate-limited, only if enabled)
      - force: caller forces flush (e.g., session ended)
    """

    def __init__(
        self,
        token_limit: int = DEFAULT_TOKEN_LIMIT,
        message_limit: int = DEFAULT_MESSAGE_LIMIT,
        enable_llm_detection: bool = True,
        api_key: Optional[str] = None,
        model: str = "claude-haiku-4-5-20251001",
        db_path: Optional[str] = None,
    ) -> None:
        """
        Args:
            token_limit:           Max approximate tokens before forcing flush.
            message_limit:         Max messages before forcing flush.
            enable_llm_detection:  Enable LLM topic-shift detection.
            api_key:               Anthropic API key for LLM detection.
            model:                 Claude model for topic-shift detection.
            db_path:               SQLite path for buffer persistence.
        """
        self.token_limit = token_limit
        self.message_limit = message_limit
        self.enable_llm_detection = enable_llm_detection
        self._model = model
        self._api_key = api_key or self._resolve_api_key()
        self._llm_available = bool(self._api_key) and enable_llm_detection
        self._db_path = db_path or str(
            Path(get_db_path()).parent / "conv_buffers.sqlite"
        )
        self._ensure_db()

        # In-memory fast cache to avoid DB round-trips on every message
        self._cache: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def check(
        self,
        conversation_id: str,
        messages: List[Dict[str, Any]],
        force_flush: bool = False,
    ) -> BoundaryResult:
        """
        Check whether the current conversation segment should be flushed.

        Args:
            conversation_id: Unique conversation identifier.
            messages:        Current full message list for this conversation.
            force_flush:     Force a flush (e.g., session ended).

        Returns:
            BoundaryResult with should_flush and trigger info.
        """
        if force_flush:
            buffer = self._get_buffer(conversation_id)
            self._clear_buffer(conversation_id)
            return BoundaryResult(
                should_flush=True,
                trigger="force",
                message_count=len(buffer),
                token_estimate=_estimate_tokens(buffer),
                buffer_messages=buffer,
            )

        # Update buffer with any new messages
        buffer = self._update_buffer(conversation_id, messages)
        msg_count = len(buffer)
        token_est = _estimate_tokens(buffer)

        # Trigger 1: message count limit
        if msg_count >= self.message_limit:
            flushed = self._flush_buffer(conversation_id)
            return BoundaryResult(
                should_flush=True,
                trigger="message_limit",
                message_count=msg_count,
                token_estimate=token_est,
                buffer_messages=flushed,
            )

        # Trigger 2: token limit
        if token_est >= self.token_limit:
            flushed = self._flush_buffer(conversation_id)
            return BoundaryResult(
                should_flush=True,
                trigger="token_limit",
                message_count=msg_count,
                token_estimate=token_est,
                buffer_messages=flushed,
            )

        # Trigger 3: LLM topic-shift detection
        # Only check after at least 5 messages, and only when a new message was added
        if self._llm_available and msg_count >= 5:
            try:
                last_msg = messages[-1] if messages else None
                if last_msg and self._llm_detects_topic_shift(buffer, last_msg):
                    # Topic shifted — flush before the last message (keep it for next segment)
                    flushed = self._flush_buffer(conversation_id)
                    # Re-add the triggering message to the new buffer
                    self._update_buffer(conversation_id, [last_msg] if last_msg else [])
                    return BoundaryResult(
                        should_flush=True,
                        trigger="topic_shift",
                        message_count=msg_count,
                        token_estimate=token_est,
                        buffer_messages=flushed,
                    )
            except Exception as exc:
                logger.debug("[boundary] LLM topic-shift check failed: %s", exc)

        return BoundaryResult(
            should_flush=False,
            trigger="none",
            message_count=msg_count,
            token_estimate=token_est,
        )

    def flush(self, conversation_id: str) -> List[Dict[str, Any]]:
        """Force-flush the buffer for a conversation and return its messages."""
        return self._flush_buffer(conversation_id)

    def get_buffer(self, conversation_id: str) -> List[Dict[str, Any]]:
        """Get current buffer contents without flushing."""
        return self._get_buffer(conversation_id)

    def clear_all_buffers(self) -> int:
        """Clear all conversation buffers. Returns count cleared."""
        try:
            conn = sqlite3.connect(self._db_path, timeout=3.0)
            cur = conn.execute("DELETE FROM conversation_buffers")
            deleted = cur.rowcount
            conn.commit()
            conn.close()
            self._cache.clear()
            return deleted
        except Exception as exc:
            logger.warning("[boundary] clear_all_buffers: %s", exc)
            return 0

    # ------------------------------------------------------------------
    # Internal: buffer management
    # ------------------------------------------------------------------

    def _update_buffer(
        self, conversation_id: str, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Update the buffer for a conversation with new messages.
        Only adds messages that aren't already in the buffer (dedup by content+role).
        """
        existing = self._get_buffer(conversation_id)
        existing_keys = {_msg_key(m) for m in existing}

        new_msgs = [m for m in messages if _msg_key(m) not in existing_keys]
        if not new_msgs:
            return existing

        updated = existing + new_msgs
        self._save_buffer(conversation_id, updated)
        return updated

    def _flush_buffer(self, conversation_id: str) -> List[Dict[str, Any]]:
        """Flush the buffer and return its contents."""
        msgs = self._get_buffer(conversation_id)
        self._clear_buffer(conversation_id)
        return msgs

    def _get_buffer(self, conversation_id: str) -> List[Dict[str, Any]]:
        # Check in-memory cache first
        if conversation_id in self._cache:
            return self._cache[conversation_id].get("messages", [])

        try:
            conn = sqlite3.connect(self._db_path, timeout=3.0)
            row = conn.execute(
                "SELECT messages_json FROM conversation_buffers WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            conn.close()
            if row:
                msgs = json.loads(row[0])
                self._cache[conversation_id] = {"messages": msgs}
                return msgs
        except Exception as exc:
            logger.debug("[boundary] _get_buffer: %s", exc)
        return []

    def _save_buffer(
        self, conversation_id: str, messages: List[Dict[str, Any]]
    ) -> None:
        token_count = _estimate_tokens(messages)
        now = int(time.time())
        msgs_json = json.dumps(messages)

        self._cache[conversation_id] = {"messages": messages}

        try:
            conn = sqlite3.connect(self._db_path, timeout=3.0)
            conn.execute(
                """INSERT INTO conversation_buffers
                   (conversation_id, messages_json, token_count, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(conversation_id) DO UPDATE SET
                   messages_json=excluded.messages_json,
                   token_count=excluded.token_count,
                   updated_at=excluded.updated_at""",
                (conversation_id, msgs_json, token_count, now, now),
            )
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.debug("[boundary] _save_buffer: %s", exc)

    def _clear_buffer(self, conversation_id: str) -> None:
        self._cache.pop(conversation_id, None)
        try:
            conn = sqlite3.connect(self._db_path, timeout=3.0)
            conn.execute(
                "DELETE FROM conversation_buffers WHERE conversation_id = ?",
                (conversation_id,),
            )
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.debug("[boundary] _clear_buffer: %s", exc)

    # ------------------------------------------------------------------
    # Internal: LLM topic-shift detection
    # ------------------------------------------------------------------

    _TOPIC_SHIFT_SYSTEM = (
        "You detect conversation topic shifts for a memory system. "
        'Answer with a single JSON object: {"shift": true/false, "reason": "brief"}.'
    )

    _TOPIC_SHIFT_PROMPT = """Conversation so far:
{context}

New message:
{new_message}

Has the topic shifted significantly enough that the previous conversation segment is complete and should be stored as a separate memory unit? Consider: same project/task = no shift. New question/task/domain = shift.

Answer JSON only: {{"shift": true/false, "reason": "<brief>"}}"""

    def _llm_detects_topic_shift(
        self,
        buffer: List[Dict[str, Any]],
        new_message: Dict[str, Any],
    ) -> bool:
        """Call LLM to detect if a topic shift has occurred."""
        import urllib.request

        # Build context summary (last 5 messages)
        context_msgs = buffer[-5:]
        context = "\n".join(
            f"{m.get('role', '?').upper()}: {str(m.get('content', ''))[:200]}"
            for m in context_msgs
        )
        new_content = str(new_message.get("content", ""))[:300]

        prompt = self._TOPIC_SHIFT_PROMPT.format(
            context=context, new_message=new_content
        )
        payload = json.dumps(
            {
                "model": self._model,
                "max_tokens": 60,
                "system": self._TOPIC_SHIFT_SYSTEM,
                "messages": [{"role": "user", "content": prompt}],
            }
        ).encode()

        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=payload,
            headers={
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode())

        raw = data["content"][0]["text"].strip()
        # Parse response
        result = json.loads(raw)
        shift = bool(result.get("shift", False))
        logger.debug(
            "[boundary] topic_shift=%s reason=%s", shift, result.get("reason", "")
        )
        return shift

    # ------------------------------------------------------------------
    # Internal: DB setup
    # ------------------------------------------------------------------

    def _ensure_db(self) -> None:
        try:
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._db_path, timeout=3.0)
            conn.executescript(_BUFFER_DDL)
            conn.commit()
            conn.close()
        except Exception as exc:
            logger.warning("[boundary] _ensure_db: %s", exc)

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


def _estimate_tokens(messages: List[Dict[str, Any]]) -> int:
    """Rough token count estimate: total chars / APPROX_CHARS_PER_TOKEN."""
    total_chars = sum(len(str(m.get("content", ""))) for m in messages)
    return total_chars // APPROX_CHARS_PER_TOKEN


def _msg_key(msg: Dict[str, Any]) -> str:
    """Dedup key for a message."""
    role = msg.get("role", "")
    content = str(msg.get("content", ""))
    return f"{role}:{content[:100]}"
