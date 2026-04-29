#!/usr/bin/env python3
"""NIMA prefetch hook — UserPromptSubmit (Codex CLI).

Fires on every user message. Retrieves relevant memories from the shared
<bot>+codex pool (where <bot> is NIMA_BOT_NAME) and injects them as
context before Codex processes.

Stdin: Codex hook payload (JSON), e.g. {"hook_event_name": "UserPromptSubmit",
       "session_id": "...", "prompt": "user message"}
Stdout: <nima_memory> block (injected as session context)
"""

from __future__ import annotations

import html
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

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


def _retrieve(query: str, user_id: str, top_k: int = 7) -> List[Dict[str, Any]]:
    payload = json.dumps({
        "query": query,
        "userId": user_id,
        "topK": top_k,
        "method": "hebbian_rrf",
    }).encode()
    req = urllib.request.Request(
        f"{_base_url()}/retrieve",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read())
            return data.get("memories") or data.get("results") or []
    except Exception:
        return []


def _escape(s: str) -> str:
    return html.escape(s, quote=False)


def _format(memories: List[Dict[str, Any]]) -> str:
    lines = ["<nima_memory>", f"Relevant memories (top {len(memories)}):"]
    for i, m in enumerate(memories, 1):
        text = _escape((m.get("text") or m.get("content") or "").strip()[:300])
        who = _escape(m.get("who", ""))
        ns = m.get("namespace", "")
        score = m.get("score") or m.get("rrf_score") or 0
        try:
            score_str = f" [{float(score):.2f}]"
        except (TypeError, ValueError):
            score_str = ""
        author = _escape(f"{ns}/{who}" if ns and who and ns != who else (who or ns or "?"))
        lines.append(f"{i}. [{author}]{score_str} {text}")
    lines.append("</nima_memory>")
    return "\n".join(lines)


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {}

    prompt = (data.get("prompt") or data.get("user_prompt") or "").strip()
    if not prompt:
        sys.exit(0)

    user_id = _env("NIMA_CODEX_USER_ID", "codex")
    memories = _retrieve(prompt, user_id)
    if memories:
        print(_format(memories))


if __name__ == "__main__":
    main()
