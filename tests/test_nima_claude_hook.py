"""Regression tests for scripts/nima_claude_hook.py multi-agent `who` wiring.

Verifies that the hook records per-agent authorship on assistant turns
(`who=NIMA_AGENT_ID`, default "claude-code") while keeping user turns
authored by the human (`who=NIMA_BOT_NAME`). This is load-bearing for
multi-agent memory capture — without it, retrieval cannot distinguish
memories authored by Claude Code from memories authored by other
coding agents or spawned subagents.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "nima_claude_hook.py"


def _load_hook_module(monkeypatch) -> Any:
    """Fresh-load the hook module under test-scoped env vars.

    We reload on every test because the hook reads env vars at import
    time into module-level constants (USER_ID, AGENT_ID). monkeypatch
    teardown alone would leave the previously-bound values in place.
    """
    spec = importlib.util.spec_from_file_location(
        "nima_claude_hook_under_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Isolate from any prior import in this process
    sys.modules.pop("nima_claude_hook_under_test", None)
    spec.loader.exec_module(module)
    return module


def _write_transcript(tmp_path: Path, user_text: str, assistant_text: str) -> Path:
    """Write a Claude-Code-style JSONL transcript with one turn."""
    transcript = tmp_path / "transcript.jsonl"
    lines = [
        json.dumps({"role": "user", "content": user_text}),
        json.dumps({"role": "assistant", "content": assistant_text}),
    ]
    transcript.write_text("\n".join(lines), encoding="utf-8")
    return transcript


def test_assistant_turn_gets_who_from_nima_agent_id(
    tmp_path: Path, monkeypatch
) -> None:
    """Assistant messages should be authored by NIMA_AGENT_ID."""
    monkeypatch.setenv("NIMA_AGENT_ID", "claude-code@test-host")
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")

    hook = _load_hook_module(monkeypatch)

    captured: List[Dict[str, Any]] = []

    def fake_post(endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        captured.append({"endpoint": endpoint, "payload": payload})
        return {"ok": True, "stored": True}

    monkeypatch.setattr(hook, "_post", fake_post)

    transcript = _write_transcript(tmp_path, "hello", "hi there")
    hook.cmd_memorize({
        "transcript_path": str(transcript),
        "session_id": "test-session-1",
    })

    assert captured, "expected exactly one POST to /memorize"
    assert captured[0]["endpoint"] == "/memorize"

    messages = captured[0]["payload"]["messages"]
    by_role = {m["role"]: m for m in messages}
    assert by_role["user"]["who"] == "lilu"
    assert by_role["assistant"]["who"] == "claude-code@test-host"


def test_agent_id_defaults_to_claude_code(tmp_path: Path, monkeypatch) -> None:
    """Without NIMA_AGENT_ID set, AGENT_ID falls back to 'claude-code'."""
    monkeypatch.delenv("NIMA_AGENT_ID", raising=False)
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")

    hook = _load_hook_module(monkeypatch)

    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        hook,
        "_post",
        lambda ep, pl: captured.append({"endpoint": ep, "payload": pl}) or {"ok": True},
    )

    transcript = _write_transcript(tmp_path, "q", "a")
    hook.cmd_memorize({
        "transcript_path": str(transcript),
        "session_id": "test-session-2",
    })

    messages = captured[0]["payload"]["messages"]
    assistant = next(m for m in messages if m["role"] == "assistant")
    assert assistant["who"] == "claude-code"


def test_user_turn_who_stays_user_id(tmp_path: Path, monkeypatch) -> None:
    """User turns must still be authored by the human, not the agent.

    Guard against the symmetric bug: if someone accidentally applies
    AGENT_ID to the user branch, retrieval would lose the distinction
    between the human's input and the agent's reply.
    """
    monkeypatch.setenv("NIMA_AGENT_ID", "some-agent")
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")

    hook = _load_hook_module(monkeypatch)

    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        hook,
        "_post",
        lambda ep, pl: captured.append({"endpoint": ep, "payload": pl}) or {"ok": True},
    )

    transcript = _write_transcript(tmp_path, "hi", "hello")
    hook.cmd_memorize({
        "transcript_path": str(transcript),
        "session_id": "test-session-3",
    })

    messages = captured[0]["payload"]["messages"]
    user = next(m for m in messages if m["role"] == "user")
    assert user["who"] == "lilu"
    assert user["who"] != "some-agent"
