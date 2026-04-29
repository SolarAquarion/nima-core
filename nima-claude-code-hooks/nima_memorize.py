#!/usr/bin/env python3
"""NIMA memorize hook — Stop.

Fires when Claude Code finishes responding. Reads the session JSONL to
extract the last user prompt and Claude's away_summary, then persists
both turns to NIMA under the claude-code namespace.

Stdin: {"session_id": "...", "stop_hook_active": false}
Stdout: silent (no injection needed)
"""

from __future__ import annotations

import json
import os
import sys
import time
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


def _project_slug(cwd: str) -> str:
    """Convert an absolute path to Claude Code's project directory slug."""
    return cwd.replace("/", "-").replace(".", "-")


def _read_session_jsonl(session_id: str, cwd: str) -> List[Dict[str, Any]]:
    slug = _project_slug(cwd)
    jsonl_path = Path.home() / ".claude" / "projects" / slug / f"{session_id}.jsonl"
    if not jsonl_path.exists():
        return []
    entries = []
    try:
        for line in jsonl_path.read_text().splitlines():
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    return entries


def _extract_turn(entries: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Return (last_user_prompt, last_assistant_summary) from JSONL entries."""
    last_prompt = ""
    last_summary = ""
    for entry in entries:
        if entry.get("type") == "last-prompt":
            last_prompt = entry.get("lastPrompt", "").strip()
        if (entry.get("type") == "system"
                and entry.get("subtype") == "away_summary"):
            last_summary = entry.get("content", "").strip()
    return last_prompt, last_summary


def _memorize(messages: List[Dict[str, Any]], user_id: str, session_id: str, cwd: str) -> None:
    payload = json.dumps({
        "messages": messages,
        "userId": user_id,
        "sessionKey": session_id,
        "conversationId": session_id,
        "boundaryDetection": False,
        "sessionEnded": False,  # Stop fires per-response, not at session end
        "workspacePath": cwd,  # drives lobe detection in _store_turn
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

    session_id = data.get("session_id", "").strip()
    if not session_id:
        sys.exit(0)

    cwd = os.getcwd()
    entries = _read_session_jsonl(session_id, cwd)
    if not entries:
        sys.exit(0)

    user_prompt, assistant_summary = _extract_turn(entries)
    if not user_prompt and not assistant_summary:
        sys.exit(0)

    user_id = _env("NIMA_CLAUDE_CODE_USER_ID", "claude-code")
    user_who = _env("NIMA_CLAUDE_CODE_HUMAN_WHO", "human")
    agent_who = _env("NIMA_CLAUDE_CODE_AGENT_WHO", "claude-code")

    messages = []
    if user_prompt:
        messages.append({"role": "user", "content": user_prompt, "who": user_who})
    if assistant_summary:
        messages.append({"role": "assistant", "content": assistant_summary, "who": agent_who})

    if messages:
        _memorize(messages, user_id, session_id, cwd)


if __name__ == "__main__":
    main()
