"""Regression tests for scripts/nima_agent_hook.py (generic multi-agent hook).

The generic hook is the reusable plumbing that lets OpenCode, Cursor,
Aider, and other coding-agent CLIs write into the same memory store as
Claude Code. Each agent installs a tiny wrapper that sets
NIMA_AGENT_ID + NIMA_BOT_NAME and pipes its transcript into this
script. The tests here lock the two contracts that make the design
work end-to-end:

  1. Assistant turns are stamped with NIMA_AGENT_ID so retrieval can
     distinguish agents (the whole point of the multi-agent spec).
  2. The hook refuses to memorize when NIMA_AGENT_ID is unset — silent
     drift to an unattributed author would defeat the feature.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "nima_agent_hook.py"


def _load_hook_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "nima_agent_hook_under_test", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.pop("nima_agent_hook_under_test", None)
    spec.loader.exec_module(module)
    return module


def _transcript_bytes(user: str, assistant: str) -> str:
    return "\n".join([
        json.dumps({"role": "user", "content": user}),
        json.dumps({"role": "assistant", "content": assistant}),
    ])


def _invoke_memorize(
    monkeypatch,
    hook: Any,
    transcript_text: str,
    session_id: str = "sess-1",
    fmt: str = "generic",
) -> List[Dict[str, Any]]:
    """Feed a transcript through cmd_memorize and return captured POSTs."""
    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(
        hook,
        "_post",
        lambda ep, pl: captured.append({"endpoint": ep, "payload": pl}) or {"ok": True},
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(transcript_text))
    args = argparse.Namespace(
        cmd="memorize", format=fmt, session_id=session_id
    )
    hook.cmd_memorize(args)
    return captured


def test_assistant_who_stamped_with_nima_agent_id(monkeypatch) -> None:
    monkeypatch.setenv("NIMA_AGENT_ID", "opencode@lilu-mbp")
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")
    hook = _load_hook_module()

    captured = _invoke_memorize(
        monkeypatch, hook, _transcript_bytes("refactor the auth module", "done"),
        session_id="opencode:abc",
    )

    assert captured, "expected one POST to /memorize"
    payload = captured[0]["payload"]
    assert payload["userId"] == "lilu"
    assert payload["sessionKey"] == "opencode:abc"

    by_role = {m["role"]: m for m in payload["messages"]}
    assert by_role["user"]["who"] == "lilu"
    assert by_role["assistant"]["who"] == "opencode@lilu-mbp"


def test_memorize_refuses_without_agent_id(monkeypatch, capsys) -> None:
    """Silent drift to unattributed authorship defeats the spec — refuse."""
    monkeypatch.delenv("NIMA_AGENT_ID", raising=False)
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")
    hook = _load_hook_module()

    captured = _invoke_memorize(
        monkeypatch, hook, _transcript_bytes("hi", "hello"),
    )

    assert captured == [], "must not POST without an agent id"
    err = capsys.readouterr().err
    assert "NIMA_AGENT_ID is not set" in err


def test_empty_stdin_is_noop(monkeypatch) -> None:
    monkeypatch.setenv("NIMA_AGENT_ID", "opencode")
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")
    hook = _load_hook_module()

    captured = _invoke_memorize(monkeypatch, hook, "")
    assert captured == []


def test_content_block_array_flattened(monkeypatch) -> None:
    """Claude-style content block arrays must be flattened to plain text."""
    monkeypatch.setenv("NIMA_AGENT_ID", "cursor@host")
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")
    hook = _load_hook_module()

    transcript = "\n".join([
        json.dumps({
            "role": "assistant",
            "content": [
                {"type": "text", "text": "first"},
                {"type": "text", "text": "second"},
            ],
        }),
        json.dumps({"role": "user", "content": "ask"}),
    ])
    captured = _invoke_memorize(monkeypatch, hook, transcript)

    assistant = next(
        m for m in captured[0]["payload"]["messages"] if m["role"] == "assistant"
    )
    assert assistant["content"] == "first second"
    assert assistant["who"] == "cursor@host"


def test_user_turn_not_dropped_when_assistant_is_last(monkeypatch) -> None:
    """Symmetric guard regression: iterating in reverse must still
    collect the user turn once the assistant is captured."""
    monkeypatch.setenv("NIMA_AGENT_ID", "opencode")
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")
    hook = _load_hook_module()

    captured = _invoke_memorize(
        monkeypatch, hook, _transcript_bytes("what time is it?", "3pm"),
    )

    roles = [m["role"] for m in captured[0]["payload"]["messages"]]
    assert "user" in roles, "user turn must be preserved"
    assert "assistant" in roles, "assistant turn must be preserved"


def test_default_session_id_when_none_supplied(monkeypatch) -> None:
    monkeypatch.setenv("NIMA_AGENT_ID", "aider")
    monkeypatch.setenv("NIMA_BOT_NAME", "lilu")
    hook = _load_hook_module()

    captured = _invoke_memorize(
        monkeypatch, hook, _transcript_bytes("q", "a"), session_id=None,
    )

    assert captured[0]["payload"]["sessionKey"].startswith("aider:")
