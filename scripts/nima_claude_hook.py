#!/usr/bin/env python3
"""
NIMA Claude Code Hook
=====================
Wires NIMA memory into Claude Code's hook system.

Two hook events are supported:

  UserPromptSubmit  — retrieve relevant memories and inject them as context
                      before Claude sees the user's prompt.

  Stop              — persist the conversation turn to NIMA memory after
                      Claude finishes responding.

Usage (add to ~/.claude/settings.json):

  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [{ "type": "command",
                    "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py retrieve" }] }
    ],
    "Stop": [
      { "hooks": [{ "type": "command",
                    "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py memorize" }] }
    ]
  }

The hook reads JSON from stdin (Claude Code hook payload) and writes to stdout.
Errors are logged to stderr and never block Claude Code (exit 0 always).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("NIMA_API_URL", "http://localhost:8766")
TOP_K = int(os.environ.get("NIMA_HOOK_TOP_K", "5"))
USER_ID = os.environ.get("NIMA_BOT_NAME", os.environ.get("USER", "user"))
TIMEOUT = 4  # seconds — must be fast; Claude Code waits on UserPromptSubmit hooks


def _post(endpoint: str, payload: dict) -> dict:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{BASE_URL}{endpoint}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read())


def cmd_retrieve(hook_payload: dict) -> None:
    """
    UserPromptSubmit handler.

    Retrieves memories relevant to the user's prompt and prints them to stdout.
    Claude Code injects this stdout as additional context before the model call.
    """
    prompt = hook_payload.get("prompt", "")
    if not prompt or len(prompt.strip()) < 10:
        return  # too short to be useful — don't slow down the call

    try:
        result = _post(
            "/retrieve",
            {
                "query": prompt,
                "userId": USER_ID,
                "topK": TOP_K,
                "method": "hebbian_rrf",
            },
        )
    except (urllib.error.URLError, OSError) as exc:
        print(f"[NIMA] memory server not reachable ({exc}); skipping recall", file=sys.stderr)
        return
    except Exception as exc:
        print(f"[NIMA] retrieve error: {exc}", file=sys.stderr)
        return

    memories = result.get("memories") or result.get("results") or []
    if not memories:
        return

    lines = ["<nima_memory>", f"Relevant memories (top {len(memories)}):"]
    for i, m in enumerate(memories, 1):
        text = (m.get("content") or m.get("text") or "").strip()
        mtype = m.get("memory_type") or m.get("type") or "memory"
        score = m.get("score") or m.get("relevance")
        score_str = f" [{score:.2f}]" if isinstance(score, (int, float)) else ""
        if text:
            lines.append(f"{i}. [{mtype}]{score_str} {text}")
    lines.append("</nima_memory>")

    print("\n".join(lines))


def cmd_memorize(hook_payload: dict) -> None:
    """
    Stop handler.

    Reads the transcript path from the hook payload, extracts the last
    user+assistant turn, and sends it to NIMA /memorize.
    """
    transcript_path = hook_payload.get("transcript_path") or hook_payload.get("transcriptPath")
    session_id = hook_payload.get("session_id") or hook_payload.get("sessionId") or "claude-code"

    messages = []
    if transcript_path and Path(transcript_path).exists():
        try:
            # Claude Code transcript: newline-delimited JSON
            raw = Path(transcript_path).read_text(encoding="utf-8").strip()
            entries = []
            for line in raw.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

            # Extract the last user/assistant pair
            for entry in reversed(entries):
                role = entry.get("role") or entry.get("type")
                content = entry.get("content") or entry.get("message") or ""
                if isinstance(content, list):
                    # Claude Code uses content blocks
                    text_parts = [
                        b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text"
                    ]
                    content = " ".join(text_parts)
                if role in ("user", "human") and not messages:
                    messages.insert(0, {"role": "user", "content": str(content), "who": USER_ID})
                elif role in ("assistant", "bot") and len(messages) < 2:
                    messages.insert(0, {"role": "assistant", "content": str(content)})
                if len(messages) >= 2:
                    break
        except Exception as exc:
            print(f"[NIMA] transcript read error: {exc}", file=sys.stderr)

    if not messages:
        return

    try:
        _post(
            "/memorize",
            {
                "messages": messages,
                "userId": USER_ID,
                "sessionKey": session_id,
            },
        )
    except (urllib.error.URLError, OSError) as exc:
        print(f"[NIMA] memory server not reachable ({exc}); skipping memorize", file=sys.stderr)
    except Exception as exc:
        print(f"[NIMA] memorize error: {exc}", file=sys.stderr)


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("retrieve", "memorize"):
        print("Usage: nima_claude_hook.py <retrieve|memorize>", file=sys.stderr)
        sys.exit(0)  # never block Claude Code

    try:
        raw = sys.stdin.read()
        hook_payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        hook_payload = {}

    if sys.argv[1] == "retrieve":
        cmd_retrieve(hook_payload)
    else:
        cmd_memorize(hook_payload)

    sys.exit(0)  # always exit 0 — memory failures must never block Claude Code


if __name__ == "__main__":
    main()
