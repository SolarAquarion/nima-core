"""NIMA MCP Server Implementation.

Implements Model Context Protocol server for NIMA memory access.
Uses the official MCP Python SDK (mcp package).
"""

# pyright: reportMissingImports=false

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, Dict, List, Optional, Any, cast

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

from nima_core.config import NIMA_DB_PATH

logger = logging.getLogger(__name__)

DEFAULT_NIMA_API_URL = "http://localhost:8766"


class NimaMCPClient:
    """HTTP client for NIMA API."""

    def __init__(self, base_url: str = DEFAULT_NIMA_API_URL):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(timeout=10.0)

    async def query_memories(
        self,
        query: str,
        top_k: int = 7,
        user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Query memories from NIMA."""
        try:
            response = await self.client.post(
                f"{self.base_url}/retrieve",
                json={
                    "query": query,
                    "topK": top_k,
                    "userId": user_id,
                },
            )
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"Memory query failed: {e}")
            return []

    async def store_memory(
        self,
        messages: List[Dict[str, Any]],
        user_id: Optional[str] = None,
        workspace_path: Optional[str] = None,
    ) -> bool:
        """Store memory in NIMA."""
        try:
            response = await self.client.post(
                f"{self.base_url}/memorize",
                json={
                    "messages": messages,
                    "userId": user_id,
                    "workspacePath": workspace_path,
                },
            )
            response.raise_for_status()
            return True
        except Exception as e:
            logger.error(f"Memory store failed: {e}")
            return False

    async def get_profile(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Get user profile."""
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
            """List available MCP resources."""
            return [
                Resource(
                    uri=cast(AnyUrl, "memory://query"),
                    name="Memory Query",
                    description="Query NIMA memories by text",
                    mimeType="application/json",
                ),
                Resource(
                    uri=cast(AnyUrl, "memory://entity/{name}"),
                    name="Entity Lookup",
                    description="Find memories by entity name",
                    mimeType="application/json",
                ),
                Resource(
                    uri=cast(AnyUrl, "profile://{user_id}"),
                    name="User Profile",
                    description="Get user profile information",
                    mimeType="application/json",
                ),
            ]

        @self.server.read_resource()
        async def read_resource(uri: AnyUrl) -> str:
            """Read an MCP resource."""
            uri_str = str(uri)

            if uri_str == "memory://query":
                return json.dumps(
                    {
                        "description": "Query NIMA memories",
                        "usage": "Use store_memory tool with query parameter",
                    }
                )

            if uri_str.startswith("memory://entity/"):
                entity_name = uri_str.split("/")[-1]
                # Query memories by entity
                from nima_core.storage.unified_db import (
                    get_unified_conn,
                    get_memories_by_entity,
                )

                conn = get_unified_conn()
                try:
                    memories = get_memories_by_entity(conn, entity_name)
                    return json.dumps(memories, indent=2)
                finally:
                    conn.close()

            if uri_str.startswith("profile://"):
                user_id = uri_str.split("/")[-1]
                profile = await self.nima_client.get_profile(user_id)
                return json.dumps(profile or {}, indent=2)

            raise ValueError(f"Unknown resource: {uri_str}")

        @self.server.list_tools()
        async def list_tools() -> List[Tool]:
            """List available MCP tools."""
            return [
                Tool(
                    name="query_memories",
                    description="Query NIMA memories relevant to a topic",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Search query for memories",
                            },
                            "top_k": {
                                "type": "integer",
                                "description": "Number of memories to return",
                                "default": 7,
                            },
                            "user_id": {
                                "type": "string",
                                "description": "Optional user ID filter",
                            },
                        },
                        "required": ["query"],
                    },
                ),
                Tool(
                    name="store_memory",
                    description="Store a conversation turn in NIMA",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": "The message content to store",
                            },
                            "role": {
                                "type": "string",
                                "enum": ["user", "assistant", "system"],
                                "description": "Who sent the message",
                            },
                            "user_id": {
                                "type": "string",
                                "description": "Optional user identifier",
                            },
                            "workspace_path": {
                                "type": "string",
                                "description": "Optional workspace/project path",
                            },
                        },
                        "required": ["content", "role"],
                    },
                ),
                Tool(
                    name="get_profile",
                    description="Get a user's memory profile",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "user_id": {
                                "type": "string",
                                "description": "User ID to look up",
                            },
                        },
                        "required": ["user_id"],
                    },
                ),
            ]

        @self.server.call_tool()
        async def call_tool(name: str, arguments: dict) -> List[TextContent]:
            """Execute an MCP tool."""
            if name == "query_memories":
                query = arguments.get("query", "")
                top_k = arguments.get("top_k", 7)
                user_id = arguments.get("user_id")

                results = await self.nima_client.query_memories(query, top_k, user_id)

                if not results:
                    return [
                        TextContent(type="text", text="No relevant memories found.")
                    ]

                formatted = self._format_memories(results)
                return [TextContent(type="text", text=formatted)]

            elif name == "store_memory":
                content = arguments.get("content", "")
                role = arguments.get("role", "user")
                user_id = arguments.get("user_id")
                workspace_path = arguments.get("workspace_path")

                messages = [{"role": role, "content": content, "who": role}]
                success = await self.nima_client.store_memory(
                    messages, user_id, workspace_path
                )

                if success:
                    return [
                        TextContent(type="text", text="Memory stored successfully.")
                    ]
                else:
                    return [TextContent(type="text", text="Failed to store memory.")]

            elif name == "get_profile":
                user_id = arguments.get("user_id", "")
                profile = await self.nima_client.get_profile(user_id)

                if profile:
                    return [
                        TextContent(type="text", text=json.dumps(profile, indent=2))
                    ]
                else:
                    return [
                        TextContent(
                            type="text", text=f"No profile found for {user_id}."
                        )
                    ]

            raise ValueError(f"Unknown tool: {name}")

        @self.server.list_prompts()
        async def list_prompts() -> List[Prompt]:
            """List available MCP prompts."""
            return [
                Prompt(
                    name="context_injection",
                    description="Inject relevant memories into context",
                    arguments=[
                        PromptArgument(
                            name="query",
                            description="What to recall memories about",
                            required=True,
                        )
                    ],
                ),
            ]

        @self.server.get_prompt()
        async def get_prompt(
            name: str, arguments: dict[str, str] | None
        ) -> GetPromptResult:
            """Get an MCP prompt."""
            if name == "context_injection":
                query = (arguments or {}).get("query", "")
                results = await self.nima_client.query_memories(query, top_k=7)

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
        """Format memories for display."""
        lines = []
        for i, mem in enumerate(memories, 1):
            text = mem.get("text", "")[:200]
            who = mem.get("who", "unknown")
            score = mem.get("rrf_score", 0)
            lines.append(f"{i}. [{who}] {text}... (relevance: {score:.2f})")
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
