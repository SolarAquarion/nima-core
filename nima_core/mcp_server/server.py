"""NIMA MCP Server Implementation.

Implements Model Context Protocol server for NIMA memory access.
Uses the official MCP Python SDK (mcp package).
"""

# pyright: reportMissingImports=false

from __future__ import annotations

import asyncio
import json
import logging
from typing import Dict, List, Optional, Any, cast

import httpx
from pydantic.networks import AnyUrl
from mcp.server import Server  # type: ignore[import-not-found]
from mcp.server.stdio import stdio_server  # type: ignore[import-not-found]
from mcp.types import (
    Resource,
    Tool,
    TextContent,
    Prompt,
    GetPromptResult,
    PromptMessage,
    PromptArgument,
)  # type: ignore[import-not-found]


logger = logging.getLogger(__name__)

DEFAULT_NIMA_API_URL = "http://localhost:8766"


class NimaMCPClient:
    """HTTP client for NIMA API.

    All methods are thin HTTP wrappers around the NIMA FastAPI server at
    nima_core/api/server.py. Direct SQLite access is forbidden here —
    every call must route through the API so namespace enforcement,
    retrieval, and capture logic live in exactly one place.
    """

    def __init__(self, base_url: str = DEFAULT_NIMA_API_URL):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=10.0)

    async def recall(
        self,
        query: str,
        user_id: str,
        top_k: int = 7,
    ) -> Dict[str, Any]:
        """Call POST /retrieve. Returns the full response dict (memories + metadata)."""
        response = await self.client.post(
            f"{self.base_url}/retrieve",
            json={"query": query, "topK": top_k, "userId": user_id},
        )
        response.raise_for_status()
        return response.json()

    async def memorize(
        self,
        text: str,
        user_id: str,
        workspace_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Call POST /memorize. Wraps a single text blob into a MessageItem."""
        response = await self.client.post(
            f"{self.base_url}/memorize",
            json={
                "messages": [{"role": "user", "content": text, "who": user_id}],
                "userId": user_id,
                "workspacePath": workspace_path,
            },
        )
        response.raise_for_status()
        return response.json()

    async def health(self) -> Dict[str, Any]:
        """Call GET /health. Returns the liveness payload."""
        response = await self.client.get(f"{self.base_url}/health")
        response.raise_for_status()
        return response.json()

    async def forget(self, memory_id: int, user_id: str) -> Dict[str, Any]:
        """Call DELETE /memory/{memory_id}?namespace=<user_id>."""
        response = await self.client.delete(
            f"{self.base_url}/memory/{memory_id}",
            params={"namespace": user_id},
        )
        response.raise_for_status()
        return response.json()

    async def get_profile(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Get user profile (used by the profile:// resource, not an MCP tool)."""
        try:
            response = await self.client.get(
                f"{self.base_url}/profile/{user_id}",
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"Profile fetch failed: {e}")
            return None

    async def close(self):
        await self.client.aclose()


class NimaMCPServer:
    """NIMA MCP Server."""

    def __init__(self, nima_api_url: str = DEFAULT_NIMA_API_URL):
        self.nima_client = NimaMCPClient(nima_api_url)
        self.server = Server("nima-memory")
        self._setup_handlers()

    def _setup_handlers(self):
        """Setup MCP protocol handlers."""

        @self.server.list_resources()
        async def list_resources() -> List[Resource]:
            """List available MCP resources.

            PR1 exposes only HTTP-routed resources. The legacy
            memory:// resources were removed because they read
            SQLite directly, bypassing namespace enforcement at the
            API boundary.
            """
            return [
                Resource(
                    uri=cast(AnyUrl, "profile://{user_id}"),
                    name="User Profile",
                    description="Get user profile information via /profile",
                    mimeType="application/json",
                ),
            ]

        @self.server.read_resource()
        async def read_resource(uri: AnyUrl) -> str:
            """Read an MCP resource.

            Only `profile://` is supported. The old `memory://query`
            and `memory://entity/*` resources were removed because
            they read SQLite directly, which sidestepped the
            namespace authorization enforced by the HTTP API.
            """
            uri_str = str(uri)

            if uri_str.startswith("profile://"):
                user_id = uri_str.split("/")[-1]
                profile = await self.nima_client.get_profile(user_id)
                return json.dumps(profile or {}, indent=2)

            raise ValueError(f"Unknown resource: {uri_str}")

        @self.server.list_tools()
        async def list_tools() -> List[Tool]:
            """List available MCP tools.

            PR1 exposes exactly 4 tools per the MCP consolidation plan:
              nima_memorize, nima_recall, nima_health, nima_forget.
            All 4 route through the NIMA HTTP API — no direct SQLite
            access from this process.
            """
            return [
                Tool(
                    name="nima_memorize",
                    description=(
                        "Persist a memory to NIMA. The text is ingested "
                        "through the normal /memorize pipeline (dedup, "
                        "brain-spatial classification, entity extraction). "
                        "Memories are isolated per user_id via the "
                        "namespace column."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "text": {
                                "type": "string",
                                "description": "The memory text to persist.",
                            },
                            "user_id": {
                                "type": "string",
                                "description": "User namespace — memories are isolated per user_id.",
                            },
                            "workspace_path": {
                                "type": "string",
                                "description": "Optional workspace/project path; drives brain-spatial lobe detection.",
                            },
                        },
                        "required": ["text", "user_id"],
                    },
                ),
                Tool(
                    name="nima_recall",
                    description=(
                        "Query NIMA memories via the hybrid RRF retrieval "
                        "stack (vector + FTS5 + Hebbian graph, with "
                        "cross-encoder reranking). Results are filtered "
                        "to the caller's user_id namespace."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Natural language search query.",
                            },
                            "user_id": {
                                "type": "string",
                                "description": "User namespace to search within.",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Maximum number of memories to return.",
                                "default": 7,
                                "minimum": 1,
                                "maximum": 50,
                            },
                        },
                        "required": ["query", "user_id"],
                    },
                ),
                Tool(
                    name="nima_health",
                    description="Liveness check for the NIMA backend. Returns version + storage status.",
                    inputSchema={"type": "object", "properties": {}},
                ),
                Tool(
                    name="nima_forget",
                    description=(
                        "Delete a memory by id. The caller's user_id must "
                        "match the memory's namespace — other users' "
                        "memories are never deleted."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "memory_id": {
                                "type": "integer",
                                "description": "The memory_nodes.id to delete.",
                            },
                            "user_id": {
                                "type": "string",
                                "description": "Caller's namespace — must match the memory's namespace.",
                            },
                        },
                        "required": ["memory_id", "user_id"],
                    },
                ),
            ]

        @self.server.call_tool()
        async def call_tool(name: str, arguments: dict) -> List[TextContent]:
            """Dispatch the 4 MCP tools to the NIMA API."""
            try:
                if name == "nima_memorize":
                    text = arguments.get("text", "")
                    user_id = arguments.get("user_id")
                    workspace_path = arguments.get("workspace_path")
                    if not text or not user_id:
                        return [TextContent(type="text", text="error: text and user_id are required")]
                    result = await self.nima_client.memorize(text, user_id, workspace_path)
                    # Surface the new memory_id explicitly so the model
                    # can reference it in a later nima_forget call without
                    # needing to parse the JSON blob.
                    memory_id = result.get("memory_id") if isinstance(result, dict) else None
                    if memory_id is not None:
                        result = {**result, "memory_id": memory_id}
                    return [TextContent(type="text", text=json.dumps(result, indent=2))]

                if name == "nima_recall":
                    query = arguments.get("query", "")
                    user_id = arguments.get("user_id")
                    # Coerce + clamp limit to the schema's 1–50 range.
                    # Non-integer input returns a clean client error
                    # instead of propagating a ValueError through the
                    # stdio transport.
                    raw_limit = arguments.get("limit", 7)
                    try:
                        limit = int(raw_limit)
                    except (TypeError, ValueError):
                        return [TextContent(
                            type="text",
                            text="error: limit must be an integer between 1 and 50",
                        )]
                    limit = max(1, min(50, limit))
                    if not query or not user_id:
                        return [TextContent(type="text", text="error: query and user_id are required")]
                    result = await self.nima_client.recall(query, user_id, top_k=limit)
                    memories = result.get("memories", []) if isinstance(result, dict) else []
                    if not memories:
                        return [TextContent(type="text", text="No relevant memories found.")]
                    return [TextContent(type="text", text=self._format_memories(memories))]

                if name == "nima_health":
                    result = await self.nima_client.health()
                    return [TextContent(type="text", text=json.dumps(result, indent=2))]

                if name == "nima_forget":
                    memory_id = arguments.get("memory_id")
                    user_id = arguments.get("user_id")
                    if memory_id is None or not user_id:
                        return [TextContent(type="text", text="error: memory_id and user_id are required")]
                    # Validate memory_id up front for symmetry with the
                    # limit clamping in nima_recall. A raw int() cast
                    # would otherwise fall through to the generic
                    # Exception handler with a less actionable message.
                    try:
                        memory_id_int = int(memory_id)
                    except (TypeError, ValueError):
                        return [TextContent(
                            type="text",
                            text="error: memory_id must be a positive integer",
                        )]
                    if memory_id_int <= 0:
                        return [TextContent(
                            type="text",
                            text="error: memory_id must be a positive integer",
                        )]
                    result = await self.nima_client.forget(memory_id_int, user_id)
                    return [TextContent(type="text", text=json.dumps(result, indent=2))]

                raise ValueError(f"Unknown tool: {name}")
            except httpx.HTTPStatusError as exc:
                # Log the full response body server-side for debugging,
                # but never surface raw FastAPI response bodies to the
                # MCP client — those can leak stack traces or other
                # internal details. Forward only the status code and a
                # sanitized `detail` string if the response happens to
                # be a well-formed FastAPI error payload.
                logger.error("call_tool %s: HTTP %s: %s", name, exc.response.status_code, exc.response.text)
                detail: Optional[str] = None
                try:
                    data = exc.response.json()
                    if isinstance(data, dict):
                        raw_detail = data.get("detail")
                        if isinstance(raw_detail, str):
                            detail = raw_detail
                        elif isinstance(raw_detail, (dict, list)):
                            detail = json.dumps(raw_detail)
                except Exception:
                    detail = None
                message = (
                    f"error: HTTP {exc.response.status_code}: {detail}"
                    if detail
                    else f"error: HTTP {exc.response.status_code}"
                )
                return [TextContent(type="text", text=message)]
            except Exception as exc:
                logger.error("call_tool %s: %s", name, exc, exc_info=True)
                return [TextContent(type="text", text=f"error: {exc}")]

        @self.server.list_prompts()
        async def list_prompts() -> List[Prompt]:
            """List available MCP prompts."""
            return [
                Prompt(
                    name="context_injection",
                    description=(
                        "Inject relevant memories into context. "
                        "Requires both `query` and `user_id` — the "
                        "recall is scoped to the caller's namespace "
                        "to avoid leaking memories across tenants."
                    ),
                    arguments=[
                        PromptArgument(
                            name="query",
                            description="What to recall memories about",
                            required=True,
                        ),
                        PromptArgument(
                            name="user_id",
                            description="Namespace to recall within — must be explicit",
                            required=True,
                        ),
                    ],
                ),
            ]

        @self.server.get_prompt()
        async def get_prompt(
            name: str, arguments: dict[str, str] | None
        ) -> GetPromptResult:
            """Get an MCP prompt."""
            if name == "context_injection":
                args = arguments or {}
                query = args.get("query", "").strip()
                user_id = (args.get("user_id") or "").strip()
                # Require explicit user_id. No silent fallback to
                # 'lilu' — that could leak the wrong tenant's
                # memories when the prompt is used outside the
                # default namespace.
                if not query or not user_id:
                    raise ValueError(
                        "context_injection requires both `query` and `user_id` arguments"
                    )

                try:
                    resp = await self.nima_client.recall(query, user_id=user_id, top_k=7)
                    results = resp.get("memories", []) if isinstance(resp, dict) else []
                except Exception as exc:
                    logger.error("context_injection recall failed: %s", exc)
                    results = []

                memory_text = (
                    self._format_memories(results) if results else "No prior memories."
                )

                return GetPromptResult(
                    description="Relevant context from NIMA memory",
                    messages=[
                        PromptMessage(
                            role="user",
                            content=TextContent(
                                type="text",
                                text=f"Relevant memories for '{query}':\n\n{memory_text}",
                            ),
                        )
                    ],
                )

            raise ValueError(f"Unknown prompt: {name}")

    def _format_memories(self, memories: List[Dict]) -> str:
        """Format memories for display.

        Shows each memory's id so clients can reference it later in
        nima_forget. Reads the relevance from `score` (the API's field
        name) and falls back to `rrf_score` for any upstream caller that
        still returns the old key.
        """
        lines = []
        for i, mem in enumerate(memories, 1):
            text = mem.get("text", "")[:200]
            who = mem.get("who", "unknown")
            mem_id = mem.get("id") or mem.get("memory_id")
            # API returns 'score'; older call sites returned 'rrf_score'.
            raw_score = mem.get("score", mem.get("rrf_score", 0)) or 0
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = 0.0
            id_prefix = f"[id={mem_id}] " if mem_id is not None else ""
            lines.append(f"{i}. {id_prefix}[{who}] {text}... (relevance: {score:.2f})")
        return "\n\n".join(lines)

    async def run(self, transport: str = "stdio"):
        """Run the MCP server."""
        if transport == "stdio":
            async with stdio_server() as (read_stream, write_stream):
                await self.server.run(
                    read_stream,
                    write_stream,
                    self.server.create_initialization_options(),
                )
        else:
            raise ValueError(f"Unsupported transport: {transport}")

    async def close(self):
        await self.nima_client.close()


async def run_server():
    """Entry point to run MCP server."""
    import argparse

    parser = argparse.ArgumentParser(description="NIMA MCP Server")
    parser.add_argument(
        "--transport",
        default="stdio",
        choices=["stdio"],
        help="MCP transport type",
    )
    parser.add_argument(
        "--nima-api-url",
        default=DEFAULT_NIMA_API_URL,
        help="NIMA API base URL",
    )
    args = parser.parse_args()

    server = NimaMCPServer(args.nima_api_url)
    try:
        await server.run(args.transport)
    finally:
        await server.close()


if __name__ == "__main__":
    asyncio.run(run_server())
