#!/usr/bin/env python3
"""NIMA memorize hook — Stop (Codex CLI).

Fires when Codex CLI finishes responding. Reads the session rollout JSONL
to extract the last user prompt and the last assistant message, then
persists both turns to NIMA under the codex namespace.

Stdin: Codex hook payload (JSON), e.g. {"hook_event_name": "Stop",
       "session_id": "...", "cwd": "..."}
Stdout: silent (no injection needed)

Codex rollout schema (~/.codex/sessions/YYYY/MM/DD/rollout-<ts>-<id>.jsonl):
    {"type":"session_meta","payload":{"id":"<uuid>","cwd":"...",...}}
    {"type":"response_item","payload":{"type":"message","role":"user|assistant|developer",
       "content":[{"type":"input_text|output_text|text","text":"..."}]}}
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_ENV_CACHE: Optional[Dict[str, str]] = None


def _env(key: str, default: str = "") -> str:
    global _ENV_CACHE
    if _ENV_CACHE is None:
        _ENV_CACHE = {}
        env_path = Path.home() / ".nima" / ".env"
        try:
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    _ENV_CACHE[k.strip()] = v.strip().strip("'\"")
        except Exception:
            pass
    return os.environ.get(key, _ENV_CACHE.get(key, default))


def _base_url() -> str:
    return _env("NIMA_API_URL", f"http://127.0.0.1:{_env('NIMA_API_PORT', '8766')}").rstrip("/")


def _find_rollout(session_id: str) -> Optional[Path]:
    """Locate the rollout JSONL for a session by globbing the codex sessions tree.

    The session_id is embedded in the filename: rollout-<timestamp>-<session_id>.jsonl
    Codex organizes rollouts under ~/.codex/sessions/YYYY/MM/DD/. Stop hooks
    almost always fire for sessions that started in the last day or two, so we
    glob the recent date subdirs first and only fall back to a full rglob if
    nothing matches — keeps the hook O(recent files) instead of O(history).
    """
    from datetime import date, timedelta

    sessions_dir = Path.home() / ".codex" / "sessions"
    if not sessions_dir.exists():
        return None
    pattern = f"rollout-*-{session_id}.jsonl"
    today = date.today()
    for delta in range(8):  # today + last 7 days
        d = today - timedelta(days=delta)
        day_dir = sessions_dir / f"{d.year:04d}" / f"{d.month:02d}" / f"{d.day:02d}"
        if day_dir.is_dir():
            for match in day_dir.glob(pattern):
                return match
    matches = list(sessions_dir.rglob(pattern))
    return matches[0] if matches else None


def _read_rollout(path: Path) -> List[Dict[str, Any]]:
    entries = []
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except Exception:
                pass
    except Exception:
        pass
    return entries


def _extract_text(content: Any) -> str:
    """Flatten a Codex content array into a single text string."""
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if not isinstance(item, dict):
            continue
        # accept input_text (user), output_text (assistant), and plain "text"
        text = item.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text)
    return "\n".join(parts).strip()


def _extract_turn(entries: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Return (last_user_message, last_assistant_message) from rollout entries.

    Skips role=developer (system prompts).
    """
    last_user = ""
    last_assistant = ""
    for entry in entries:
        if entry.get("type") != "response_item":
            continue
        payload = entry.get("payload") or {}
        if payload.get("type") != "message":
            continue
        role = payload.get("role")
        text = _extract_text(payload.get("content"))
        if not text:
            continue
        if role == "user":
            last_user = text
        elif role == "assistant":
            last_assistant = text
    return last_user, last_assistant


def _memorize(messages: List[Dict[str, Any]], user_id: str, session_id: str, cwd: str) -> None:
    payload = json.dumps({
        "messages": messages,
        "userId": user_id,
        "sessionKey": session_id,
        "conversationId": session_id,
        "boundaryDetection": False,
        "sessionEnded": False,  # Stop fires per-response, not at session end
        "workspacePath": cwd,
    }).encode()
    req = urllib.request.Request(
        f"{_base_url()}/memorize",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as _:
            pass
    except Exception:
        pass


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {}

    session_id = (data.get("session_id") or data.get("sessionId") or "").strip()
    if not session_id:
        sys.exit(0)

    rollout = _find_rollout(session_id)
    if rollout is None:
        sys.exit(0)

    entries = _read_rollout(rollout)
    if not entries:
        sys.exit(0)

    user_text, assistant_text = _extract_turn(entries)
    if not user_text and not assistant_text:
        sys.exit(0)

    cwd = (data.get("cwd") or os.getcwd()).strip()
    user_id = _env("NIMA_CODEX_USER_ID", "codex")
    # Resolve canonical human attribution. Order of preference:
    #   1. NIMA_CODEX_HUMAN_WHO  — codex-specific override (rare)
    #   2. NIMA_HUMAN_WHO        — canonical human identity (post-PR
    #      #355; all hook integrations should converge on this)
    #   3. "human"               — generic placeholder; never the bot
    #
    # Pre-fix this defaulted to NIMA_BOT_NAME, which stamped every
    # Codex user prompt with the bot's name (e.g. who="lilu") and
    # broke retrieval-by-author. The bot must NEVER be the fallback
    # for a human-author column. Mirrors nima-claude-code-hooks's
    # resolution shape.
    #
    # Note: an explicitly-empty env value (e.g. `export
    # NIMA_CODEX_HUMAN_WHO=""`) must NOT win the fallback chain —
    # otherwise we'd write `who=""` and break retrieval-by-author
    # the same way we were trying to fix. Walk the chain manually
    # and only accept a non-empty stripped value at each level.
    user_who = ""
    for key in ("NIMA_CODEX_HUMAN_WHO", "NIMA_HUMAN_WHO"):
        candidate = _env(key, "").strip()
        if candidate:
            user_who = candidate
            break
    if not user_who:
        user_who = "human"
    agent_who = _env("NIMA_CODEX_AGENT_WHO", "").strip() or "codex"

    messages = []
    if user_text:
        messages.append({"role": "user", "content": user_text, "who": user_who})
    if assistant_text:
        messages.append({"role": "assistant", "content": assistant_text, "who": agent_who})

    if messages:
        _memorize(messages, user_id, session_id, cwd)


if __name__ == "__main__":
    main()
