#!/usr/bin/env python3
"""NIMA session hook — SessionStart (Codex CLI).

Fires when a Codex CLI session begins. Health-checks the NIMA API and
emits a brief status line so the operator knows NIMA is active.

Stdin: Codex hook payload (JSON), e.g. {"hook_event_name": "SessionStart",
       "session_id": "...", "cwd": "..."}
Stdout: status line (shown as session-start context)
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, Optional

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


def _health() -> Optional[dict]:
    req = urllib.request.Request(
        f"{_base_url()}/health",
        headers={"Content-Type": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read())
    except Exception:
        return None


def main() -> None:
    user_id = _env("NIMA_CODEX_USER_ID", "codex")
    health = _health()
    if health:
        status = "ok" if health.get("ok") else "degraded"
        version = health.get("version", "?")
        bot = _env("NIMA_BOT_NAME", "bot")
        pool = _env("NIMA_POOL_LABEL", f"{bot}+{user_id}")
        print(
            f"[NIMA] active — v{version} status={status} "
            f"userId={user_id} pool={pool} url={_base_url()}"
        )
    else:
        print(f"[NIMA] offline — {_base_url()} unreachable. Memory disabled for this session.")


if __name__ == "__main__":
    main()
