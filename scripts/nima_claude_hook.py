#!/usr/bin/env python3
# ⚠️  DEPRECATED — use nima-claude-code-hooks/ instead.
#
# This file implements an older single-script Claude Code hook. It references
# the non-existent AssistantResponse hook event and uses older session JSONL paths.
#
# The canonical implementation is:
#   nima-claude-code-hooks/nima_session.py    (SessionStart)
#   nima-claude-code-hooks/nima_prefetch.py   (UserPromptSubmit)
#   nima-claude-code-hooks/nima_memorize.py   (Stop)
#
# See docs/GATEWAY_SETUP.md §8 for setup instructions.
#
# This file is kept for backward compatibility only.
# -------------------------------------------------------------------

"""
NIMA Claude Code Hook
=====================
Wires NIMA memory into Claude Code's hook system.

Supports Claude Code hooks:
  UserPromptSubmit  — retrieves memories before prompt
  AssistantResponse — saves after each response (per-turn)
  Stop              — saves on exit (backup)

Handles both transcript formats:
  Old: ~/.claude/transcripts/*.jsonl
  New: ~/.claude/projects/<cwd-hash>/<session>.jsonl

Usage:
  python3 nima_claude_hook.py retrieve  # For UserPromptSubmit
  python3 nima_claude_hook.py memorize  # For AssistantResponse/Stop
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from glob import glob

BASE_URL = os.environ.get("NIMA_API_URL", "http://localhost:8766")
TOP_K = int(os.environ.get("NIMA_HOOK_TOP_K", "5"))
USER_ID = os.environ.get("NIMA_BOT_NAME", os.environ.get("USER", "user"))
AGENT_ID = os.environ.get("NIMA_AGENT_ID", "claude-code")
TIMEOUT = 4

DEBUG = os.environ.get("NIMA_HOOK_DEBUG", "").lower() in ("1", "true", "yes")


def _log(msg: str) -> None:
    if DEBUG:
        print(f"[NIMA-DEBUG] {msg}", file=sys.stderr)


def _flatten_content(content) -> str:
    """Flatten various content formats to string."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                # Handle content blocks
                if item.get("type") == "text":
                    parts.append(item.get("text", ""))
                elif "content" in item:
                    parts.append(_flatten_content(item["content"]))
        return " ".join(parts)
    return str(content)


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


def _find_transcript_by_session(session_id: str) -> Path | None:
    """Find transcript matching the session ID."""
    if not session_id or session_id == "claude-code":
        return None
    
    # Search in projects directory for matching session
    projects_path = Path.home() / ".claude" / "projects"
    if projects_path.exists():
        for project_dir in projects_path.iterdir():
            if project_dir.is_dir():
                for jsonl_file in project_dir.glob("*.jsonl"):
                    try:
                        with open(jsonl_file) as f:
                            first_line = f.readline()
                            data = json.loads(first_line)
                            if data.get("sessionId") == session_id:
                                return jsonl_file
                    except (json.JSONDecodeError, IOError):
                        continue
    return None


def _find_latest_transcript() -> Path | None:
    """Find the most recent Claude transcript."""
    search_paths = [
        Path.home() / ".claude" / "transcripts" / "*.jsonl",
        Path.home() / ".claude" / "projects" / "*" / "*.jsonl",
    ]
    
    all_files = []
    for pattern in search_paths:
        all_files.extend(glob(str(pattern)))
    
    if not all_files:
        return None
    
    return Path(max(all_files, key=os.path.getmtime))


def _extract_messages_from_transcript(transcript_path: Path) -> list:
    """Extract user/assistant messages from transcript."""
    messages = []
    
    try:
        with open(transcript_path, encoding="utf-8") as f:
            entries = []
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

        for entry in reversed(entries):
            entry_type = entry.get("type", "")
            role = entry.get("role", "")
            
            # Skip non-message entries
            if entry_type in ("file-history-snapshot", "attachment", "permission-mode", "skill_listing"):
                continue
            
            # Get content from various formats
            content = ""
            if "content" in entry:
                content = _flatten_content(entry["content"])
            elif "message" in entry:
                msg = entry["message"]
                if isinstance(msg, dict):
                    content = _flatten_content(msg.get("content", ""))
                else:
                    content = str(msg)
            
            # Detect user/assistant
            is_user = (
                role in ("user", "human") or
                entry_type == "user" or
                entry.get("userType") == "external"
            )
            
            is_assistant = (
                role in ("assistant", "bot") or
                entry_type == "assistant" or
                entry_type == "output"
            )
            
            if is_user and len(messages) < 2 and not any(m["role"] == "user" for m in messages):
                messages.insert(0, {"role": "user", "content": content, "who": USER_ID})
            elif is_assistant and len(messages) < 2 and not any(m["role"] == "assistant" for m in messages):
                messages.insert(0, {"role": "assistant", "content": content, "who": AGENT_ID})
            
            if len(messages) >= 2:
                break
                
    except Exception as exc:
        _log(f"Transcript read error: {exc}")
    
    return messages


def cmd_retrieve(hook_payload: dict) -> None:
    """Retrieve relevant memories for context injection."""
    prompt = hook_payload.get("prompt", "")
    if not prompt or len(prompt.strip()) < 10:
        return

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
    except Exception as exc:
        _log(f"retrieve error: {exc}")
        return

    memories = result.get("memories") or result.get("results") or []
    if not memories:
        return

    lines = ["<nima_memory>", f"Relevant memories (top {len(memories)}):"]
    for i, m in enumerate(memories, 1):
        text = (m.get("content") or m.get("text") or "").strip()[:200]
        mtype = m.get("memory_type") or m.get("type") or "memory"
        score = m.get("score") or m.get("relevance")
        score_str = f" [{score:.2f}]" if isinstance(score, (int, float)) else ""
        if text:
            lines.append(f"{i}. [{mtype}]{score_str} {text}")
    lines.append("</nima_memory>")

    print("\n".join(lines))


def cmd_memorize(hook_payload: dict) -> None:
    """Save conversation to memory."""
    session_id = hook_payload.get("session_id") or hook_payload.get("sessionId") or hook_payload.get("id") or "claude-code"
    messages = []
    
    _log(f"Memorizing session: {session_id}")
    
    # Try direct payload first
    response_content = hook_payload.get("response") or hook_payload.get("content")
    user_prompt = hook_payload.get("prompt") or hook_payload.get("user_prompt")
    
    if response_content and user_prompt:
        messages.append({"role": "user", "content": str(user_prompt), "who": USER_ID})
        messages.append({"role": "assistant", "content": str(response_content), "who": AGENT_ID})
        _log("Got messages from direct payload")
    
    # Try transcript file
    if not messages:
        transcript_path = None
        
        # Method 1: Explicit path in payload
        if "transcript_path" in hook_payload:
            transcript_path = Path(hook_payload["transcript_path"])
        elif "transcriptPath" in hook_payload:
            transcript_path = Path(hook_payload["transcriptPath"])
        
        # Method 2: Find by session ID
        if not transcript_path or not transcript_path.exists():
            transcript_path = _find_transcript_by_session(session_id)
        
        # Method 3: Find by cwd (fallback)
        if not transcript_path and "cwd" in hook_payload:
            cwd = hook_payload["cwd"]
            cwd_hash = cwd.replace("/", "-").replace("\\", "-")
            project_path = Path.home() / ".claude" / "projects" / cwd_hash
            if project_path.exists():
                jsonl_files = list(project_path.glob("*.jsonl"))
                if jsonl_files:
                    transcript_path = max(jsonl_files, key=os.path.getmtime)
        
        # Method 4: Most recent (last resort)
        if not transcript_path or not transcript_path.exists():
            transcript_path = _find_latest_transcript()
        
        if transcript_path and transcript_path.exists():
            _log(f"Reading transcript: {transcript_path}")
            messages = _extract_messages_from_transcript(transcript_path)
    
    if not messages:
        _log("No messages to memorize")
        return

    _log(f"Storing {len(messages)} messages")
    
    try:
        _post(
            "/memorize",
            {
                "messages": messages,
                "userId": USER_ID,
                "sessionKey": session_id,
            },
        )
        _log("Memorize success")
    except Exception as exc:
        _log(f"memorize error: {exc}")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("retrieve", "memorize"):
        print("Usage: nima_claude_hook.py <retrieve|memorize>", file=sys.stderr)
        sys.exit(0)

    try:
        raw = sys.stdin.read()
        hook_payload = json.loads(raw) if raw.strip() else {}
        _log(f"Received: {raw[:200]}...")
    except json.JSONDecodeError:
        hook_payload = {}

    if sys.argv[1] == "retrieve":
        cmd_retrieve(hook_payload)
    else:
        cmd_memorize(hook_payload)

    sys.exit(0)


if __name__ == "__main__":
    main()
