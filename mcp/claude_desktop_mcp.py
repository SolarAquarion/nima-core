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
  NIMA_API_URL - NIMA API endpoint (default: http://127.0.0.1:8766)
  NIMA_BOT_NAME - User ID for memories (default: $USER)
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
DEFAULT_USER = os.environ.get("NIMA_BOT_NAME", os.environ.get("USER", "user"))
AGENT_ID = os.environ.get("NIMA_AGENT_ID", "claude-desktop")
TIMEOUT = 10


def _post(endpoint: str, payload: dict) -> dict:
    """Make POST request to NIMA API."""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{BASE_URL}{endpoint}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read())


def _get(endpoint: str) -> dict:
    """Make GET request to NIMA API."""
    req = urllib.request.Request(f"{BASE_URL}{endpoint}", method="GET")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read())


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
                                "description": "Who is storing this memory"
                            },
                            "memoryType": {
                                "type": "string",
                                "enum": ["episodic", "semantic", "procedural", "insight", "decision"],
                                "default": "episodic",
                                "description": "Type of memory: episodic (event), semantic (fact), procedural (how-to), insight (discovery), decision (choice made)"
                            },
                            "sessionKey": {
                                "type": "string",
                                "description": "Optional session identifier"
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
    """Store memory to NIMA."""
    text = params.get("text", "")
    role = params.get("role", "assistant")
    memory_type = params.get("memoryType", "episodic")
    session_key = params.get("sessionKey", "claude-desktop")
    
    who = DEFAULT_USER if role == "user" else AGENT_ID
    
    try:
        result = _post(
            "/memorize",
            {
                "messages": [{
                    "role": role,
                    "content": text,
                    "who": who
                }],
                "userId": DEFAULT_USER,
                "sessionKey": session_key,
                "memoryType": memory_type
            }
        )
        return {
            "content": [{
                "type": "text",
                "text": "✓ Stored to NIMA memory"
            }],
            "isError": False
        }
    except Exception as exc:
        return {
            "content": [{
                "type": "text",
                "text": f"✗ Failed to store memory: {exc}"
            }],
            "isError": True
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
    """Read one framed MCP message from stdin (Content-Length transport)."""
    headers: dict = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        name, _, value = line.decode("utf-8").partition(":")
        headers[name.lower().strip()] = value.strip()

    length = int(headers.get("content-length", "0"))
    if length <= 0:
        raise ValueError("Missing or zero Content-Length header")
    body = sys.stdin.buffer.read(length)
    return json.loads(body.decode("utf-8"))


def _write_message(message: dict) -> None:
    """Write one framed MCP message to stdout."""
    body = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
    sys.stdout.buffer.write(body)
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
