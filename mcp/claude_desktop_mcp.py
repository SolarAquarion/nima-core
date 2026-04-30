#!/usr/bin/env python3
"""
NIMA MCP Server for Claude Desktop
==================================

MCP (Model Context Protocol) server for Claude Desktop app.
Provides tools for memory storage and retrieval.

Tools:
  - nima_recall: Query NIMA for relevant memories
  - nima_memorize: Store conversation insights to NIMA
  - nima_status: Check NIMA API health

Setup:
  1. Add to Claude Desktop config (see docs/CLAUDE_DESKTOP_MCP.md)
  2. Restart Claude Desktop
  3. Use system prompt to instruct Claude to call tools

Environment:
  NIMA_API_URL    - NIMA API endpoint (default: http://127.0.0.1:8766)
  NIMA_BOT_NAME   - Memory namespace owner (default: $USER). Used as
                    `userId` on /memorize and /retrieve so Claude
                    Desktop's writes land in the same pool as the rest
                    of this operator's bot/agent traffic.
  NIMA_HUMAN_WHO  - Canonical human author stamped on user-role rows.
                    NEVER falls back to NIMA_BOT_NAME — that would
                    attribute the human's prompts to the bot, breaking
                    retrieval-by-author. Defaults to "human" if unset.
  NIMA_AGENT_ID   - Author stamped on assistant-role rows
                    (default: "claude-desktop").
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
import urllib.error
from typing import Any, Dict, List, Optional

# Configuration
BASE_URL = os.environ.get("NIMA_API_URL", "http://127.0.0.1:8766")
_parsed = urllib.parse.urlparse(BASE_URL)
if _parsed.scheme not in ("http", "https"):
    print(f"[nima-mcp] Invalid NIMA_API_URL scheme '{_parsed.scheme}': must be http or https", file=sys.stderr)
    sys.exit(1)
# Memory namespace owner — drives `userId` on memorize/retrieve.
DEFAULT_USER = os.environ.get("NIMA_BOT_NAME", os.environ.get("USER", "user"))
# Canonical human-author identity. The bot's name MUST NEVER be the
# fallback for the human's `who` column; mirrors the resolution shape
# nima-codex-hooks and nima-claude-code-hooks already use.
HUMAN_WHO = os.environ.get("NIMA_HUMAN_WHO", "human")
AGENT_ID = os.environ.get("NIMA_AGENT_ID", "claude-desktop")
TIMEOUT = 10


def _execute_request(req: urllib.request.Request, endpoint: str) -> dict:
    """Run a prepared urllib request and surface API error bodies.

    Both helpers below delegate here. urllib's bare HTTPError
    stringifies to just `HTTP Error 422` with no body — useless for
    debugging — so we read the response body (capped at 500 chars)
    and bake it into the raised RuntimeError so the tool result
    surfaces the actual Pydantic validation failure or schema
    mismatch downstream.
    """
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        raise RuntimeError(
            f"HTTP {exc.code} from {endpoint}: {body or exc.reason}"
        ) from exc


def _post(endpoint: str, payload: dict) -> dict:
    """POST `payload` to the NIMA API. Returns the JSON response."""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{BASE_URL}{endpoint}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return _execute_request(req, endpoint)


def _get(endpoint: str) -> dict:
    """GET an endpoint from the NIMA API. Returns the JSON response."""
    req = urllib.request.Request(f"{BASE_URL}{endpoint}", method="GET")
    return _execute_request(req, endpoint)


def handle_initialize(request_id: Any) -> dict:
    """MCP initialize response."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {
                "name": "nima-memory",
                "version": "2.0.0"
            }
        }
    }


def handle_tools_list(request_id: Any) -> dict:
    """Return available MCP tools."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "tools": [
                {
                    "name": "nima_memorize",
                    "description": "Store a conversation insight, decision, or fact to NIMA memory. Use AFTER providing useful information.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "text": {
                                "type": "string",
                                "description": "The insight, decision, or fact to store"
                            },
                            "role": {
                                "type": "string",
                                "enum": ["user", "assistant"],
                                "default": "assistant",
                                "description": "Who is storing this memory: 'user' for human turns, 'assistant' for Claude's own"
                            },
                            "memoryType": {
                                "type": "string",
                                "description": "Advisory tag for the operator's mental model (e.g., 'decision', 'insight', 'bugfix'). NIMA infers memory_type at ingest from the text itself, so this field is informational only — pass whatever fits, no fixed enum."
                            },
                            "sessionKey": {
                                "type": "string",
                                "description": "Optional session identifier. Pass the same value across a back-and-forth turn so input + output rows stay linked."
                            },
                            "conversationId": {
                                "type": "string",
                                "description": "Optional stable conversation id. Used by NIMA's boundary-detection buffer so a multi-turn topic flushes together; not the dedup key. (Dedup is `(namespace, hour-bucket, text)`.) Pass the same value across the same chat to keep its boundary buffer coherent."
                            }
                        },
                        "required": ["text"]
                    }
                },
                {
                    "name": "nima_recall",
                    "description": "Query NIMA memory for relevant context. Use BEFORE responding to get relevant background.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "What to search for (e.g., 'auth system', 'bug fix', 'architecture decision')"
                            },
                            "topK": {
                                "type": "number",
                                "default": 5,
                                "description": "Number of memories to retrieve"
                            },
                            "method": {
                                "type": "string",
                                "enum": ["hebbian_rrf", "vsa", "hybrid"],
                                "default": "hebbian_rrf",
                                "description": "Retrieval method"
                            }
                        },
                        "required": ["query"]
                    }
                },
                {
                    "name": "nima_status",
                    "description": "Check if NIMA memory system is available",
                    "inputSchema": {
                        "type": "object",
                        "properties": {}
                    }
                }
            ]
        }
    }


def handle_nima_memorize(params: dict) -> dict:
    """Store memory to NIMA.

    Author resolution:
      - role='user'      → who = HUMAN_WHO   (NIMA_HUMAN_WHO env, NEVER the bot name)
      - role='assistant' → who = AGENT_ID    (NIMA_AGENT_ID env, default 'claude-desktop')

    `memoryType` is accepted for compatibility with the schema's hint
    field but the API doesn't read it — type is inferred from the text
    at ingest. We don't forward it to /memorize so we don't pollute
    the request with a no-op key (and to avoid a future 422 if the
    server flips to extra='forbid').
    """
    text = params.get("text", "")
    raw_role = params.get("role", "assistant")
    # Reject typos before they leak into the DB. /memorize stores `role`
    # as a free-form string and downstream code branches only on the
    # canonical pair, so an unknown value would silently default to
    # the assistant `who`.
    if raw_role not in ("user", "assistant"):
        return {
            "content": [{
                "type": "text",
                "text": (
                    f"✗ Invalid role {raw_role!r}: must be 'user' or "
                    "'assistant'."
                ),
            }],
            "isError": True,
        }
    role = raw_role
    session_key = params.get("sessionKey") or "claude-desktop"
    # Don't synthesize conversationId from the default sessionKey —
    # that collapses every chat into one boundary-buffer bucket and
    # made unrelated turns share the same flush window. Only use the
    # session_key as a conversationId hint when the caller explicitly
    # passed one (i.e. they opted into linking the two ids).
    raw_session_key = params.get("sessionKey")
    raw_conv_id = params.get("conversationId")
    conversation_id = raw_conv_id or (raw_session_key if raw_session_key else None)

    who = HUMAN_WHO if role == "user" else AGENT_ID

    payload = {
        "messages": [{
            "role": role,
            "content": text,
            "who": who,
        }],
        "userId": DEFAULT_USER,
        "sessionKey": session_key,
    }
    if conversation_id:
        payload["conversationId"] = conversation_id

    try:
        _post("/memorize", payload)
        return {
            "content": [{
                "type": "text",
                "text": f"✓ Stored to NIMA memory (who={who}, role={role})",
            }],
            "isError": False,
        }
    except Exception as exc:
        return {
            "content": [{
                "type": "text",
                "text": f"✗ Failed to store memory: {exc}",
            }],
            "isError": True,
        }


def handle_nima_recall(params: dict) -> dict:
    """Retrieve memories from NIMA."""
    query = params.get("query", "")
    top_k = params.get("topK", 5)
    method = params.get("method", "hebbian_rrf")
    
    try:
        result = _post(
            "/retrieve",
            {
                "query": query,
                "userId": DEFAULT_USER,
                "topK": top_k,
                "method": method
            }
        )
        
        memories = result.get("memories") or result.get("results") or []
        
        if not memories:
            return {
                "content": [{
                    "type": "text",
                    "text": "No relevant memories found."
                }],
                "isError": False
            }
        
        lines = [f"Found {len(memories)} relevant memories:"]
        for i, m in enumerate(memories, 1):
            text = (m.get("content") or m.get("text") or "").strip()[:150]
            mtype = m.get("memory_type") or m.get("type") or "memory"
            score = m.get("score") or m.get("relevance")
            score_str = f" [{score:.2f}]" if isinstance(score, (int, float)) else ""
            who = m.get("who", "unknown")
            lines.append(f"{i}. [{mtype}]{score_str} ({who}): {text}")
        
        return {
            "content": [{
                "type": "text",
                "text": "\n".join(lines)
            }],
            "isError": False
        }
    except Exception as exc:
        return {
            "content": [{
                "type": "text",
                "text": f"✗ Failed to recall: {exc}"
            }],
            "isError": True
        }


def handle_nima_status(params: dict) -> dict:
    """Check NIMA API health."""
    try:
        result = _get("/health")
        return {
            "content": [{
                "type": "text",
                "text": f"✓ NIMA API: {result.get('status', 'unknown')}\nVersion: {result.get('version', 'unknown')}"
            }],
            "isError": False
        }
    except Exception as exc:
        return {
            "content": [{
                "type": "text",
                "text": f"✗ NIMA API not reachable: {exc}\nMake sure NIMA is running on {BASE_URL}"
            }],
            "isError": True
        }


def handle_tools_call(request: dict) -> dict:
    """Handle tool invocations."""
    request_id = request.get("id")
    params = request.get("params", {})
    tool_name = params.get("name", "")
    tool_params = params.get("arguments", {})
    
    if tool_name == "nima_memorize":
        result = handle_nima_memorize(tool_params)
    elif tool_name == "nima_recall":
        result = handle_nima_recall(tool_params)
    elif tool_name == "nima_status":
        result = handle_nima_status(tool_params)
    else:
        result = {
            "content": [{"type": "text", "text": f"Unknown tool: {tool_name}"}],
            "isError": True
        }
    
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": result
    }


_NOTIFICATION_METHODS = {"initialized", "notifications/initialized", "notifications/cancelled"}


def _read_message() -> Optional[dict]:
    """Read one NDJSON message from stdin (MCP stdio transport).

    MCP stdio transport is newline-delimited JSON — one JSON object per line,
    no Content-Length headers. See MCP spec protocolVersion 2024-11-05.
    """
    line = sys.stdin.buffer.readline()
    if not line:
        return None
    return json.loads(line.decode("utf-8"))


def _write_message(message: dict) -> None:
    """Write one NDJSON message to stdout (MCP stdio transport)."""
    sys.stdout.buffer.write((json.dumps(message) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def main():
    """MCP server over stdio."""
    print(f"[nima-mcp] Server starting on {BASE_URL}...", file=sys.stderr)

    while True:
        try:
            request = _read_message()
            if request is None:
                break

            method = request.get("method", "")
            request_id = request.get("id")

            if method in _NOTIFICATION_METHODS:
                # Notifications must not receive a response.
                continue

            if method == "initialize":
                response = handle_initialize(request_id)
            elif method == "tools/list":
                response = handle_tools_list(request_id)
            elif method == "tools/call":
                response = handle_tools_call(request)
            else:
                # Only send an error when the message has an id (i.e. it's a
                # request, not a notification).
                if request_id is None:
                    continue
                response = {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            _write_message(response)

        except json.JSONDecodeError as exc:
            print(f"[nima-mcp] Invalid JSON: {exc}", file=sys.stderr)
        except Exception as exc:
            print(f"[nima-mcp] Error: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
