#!/usr/bin/env python3
"""
NIMA Generic Agent Hook
=======================
Drop-in memory hook for any coding-agent CLI that can shell out on
turn end (OpenCode, Cursor, Aider, Zed, custom agents, ...).

Mirrors scripts/nima_claude_hook.py but parametric on agent id and
transcript format so a single installer can wire multiple agents
into Lilu's (or any user's) NIMA memory store.

Required env vars:
  NIMA_AGENT_ID   Author id stamped onto assistant turns
                  (e.g. "opencode@lilu-mbp"). This is what appears in
                  memory_nodes.who so retrieval can tell agents apart.
  NIMA_BOT_NAME   Memory owner / namespace (e.g. "lilu"). Falls back
                  to $USER.
  NIMA_API_URL    NIMA /memorize base URL (default http://localhost:8766)

Transcript formats supported:
  --format generic   (default) Newline-delimited JSON; each record has
                     role ("user"|"assistant"|...) and content (string
                     or Claude-style content block array).
  --format claude-code  Claude Code transcript JSONL (alias for generic).
  --format opencode  OpenCode transcript JSONL (same shape as generic).

Usage:
  NIMA_AGENT_ID="opencode@$(hostname -s)" \\
  NIMA_BOT_NAME=lilu \\
  python3 scripts/nima_agent_hook.py memorize --format opencode \\
      --session-id "$OPENCODE_SESSION_ID" \\
      < "$OPENCODE_TRANSCRIPT_PATH"

Exit code is always 0 so a hook failure never blocks the parent agent.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List

BASE_URL = os.environ.get("NIMA_API_URL", "http://localhost:8766")
USER_ID = os.environ.get("NIMA_BOT_NAME", os.environ.get("USER", "user"))
AGENT_ID = os.environ.get("NIMA_AGENT_ID")
TIMEOUT = 4  # seconds — keep hook fast; agents may block on completion


def _post(endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{BASE_URL}{endpoint}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read())


def _extract_text(content: Any) -> str:
    """Flatten Claude-style content-block arrays to plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            b.get("text", "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        return " ".join(p for p in parts if p)
    return str(content)


def _parse_transcript(raw: str, fmt: str) -> List[Dict[str, Any]]:
    """Parse a JSONL transcript into a list of dicts.

    All supported formats use the same envelope right now (newline-
    delimited JSON with role+content). The ``fmt`` switch exists so
    per-agent quirks can be added without changing call sites.
    """
    _ = fmt  # placeholder for future per-format parsing
    entries: List[Dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def _last_pair(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pull the last user/assistant pair out of a transcript.

    Guard is symmetric — each role caps at one captured message —
    so the assistant entry we see first (reverse iteration) cannot
    mask the user entry that comes before it.
    """
    messages: List[Dict[str, Any]] = []
    for entry in reversed(entries):
        role = entry.get("role") or entry.get("type") or ""
        content = _extract_text(
            entry.get("content") or entry.get("message") or ""
        )
        if not content.strip():
            continue
        already_user = any(m["role"] == "user" for m in messages)
        already_assistant = any(m["role"] == "assistant" for m in messages)

        if role in ("user", "human") and not already_user:
            messages.insert(0, {"role": "user", "content": content, "who": USER_ID})
        elif role in ("assistant", "bot", "agent") and not already_assistant:
            msg: Dict[str, Any] = {"role": "assistant", "content": content}
            if AGENT_ID:
                msg["who"] = AGENT_ID
            messages.insert(0, msg)

        if len(messages) >= 2:
            break
    return messages


def cmd_memorize(args: argparse.Namespace) -> None:
    if not AGENT_ID:
        print(
            "[NIMA] NIMA_AGENT_ID is not set — refusing to memorize without an "
            "agent id so authorship is not lost. Set NIMA_AGENT_ID to a stable "
            "identifier for this agent (e.g. 'opencode@host').",
            file=sys.stderr,
        )
        return

    raw = sys.stdin.read()
    if not raw.strip():
        return

    entries = _parse_transcript(raw, args.format)
    messages = _last_pair(entries)
    if not messages:
        return

    session_id = args.session_id or f"{AGENT_ID}:unknown"
    payload = {
        "messages": messages,
        "userId": USER_ID,
        "sessionKey": session_id,
    }

    try:
        _post("/memorize", payload)
    except (urllib.error.URLError, OSError) as exc:
        print(
            f"[NIMA] memory server not reachable ({exc}); skipping memorize",
            file=sys.stderr,
        )
    except Exception as exc:  # noqa: BLE001 — hook never blocks parent
        print(f"[NIMA] memorize error: {exc}", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="nima_agent_hook",
        description="Generic memory hook for any coding agent CLI.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_mem = sub.add_parser("memorize", help="Persist last turn to NIMA.")
    p_mem.add_argument(
        "--format",
        default="generic",
        choices=["generic", "claude-code", "opencode"],
        help="Transcript format (default: generic).",
    )
    p_mem.add_argument(
        "--session-id",
        default=None,
        help="Session identifier from the invoking agent.",
    )

    # argparse raises SystemExit on --help / bad args. Let it propagate
    # WITHOUT the exit-0 override below so "--help" keeps its usage
    # output and bad CLI usage surfaces a real non-zero exit (the
    # invoking agent shell harness shows it to the operator).
    # Everything after parse_args is wrapped so runtime errors in
    # cmd_memorize can never leak a non-zero exit back to the parent.
    try:
        args = parser.parse_args()
    except SystemExit:
        raise
    try:
        if args.cmd == "memorize":
            cmd_memorize(args)
    except Exception as exc:  # noqa: BLE001 — never block parent
        print(f"[NIMA] hook error: {exc}", file=sys.stderr)
    finally:
        sys.exit(0)


if __name__ == "__main__":
    main()
