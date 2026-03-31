"""NIMA MCP Server — Model Context Protocol server for NIMA memory.

This module implements an MCP server that exposes NIMA memory capabilities
to any MCP client (OpenCode, Claude Desktop, etc.).

Architecture:
    MCP Client (OpenCode)
        |
        | stdio / HTTP (MCP transport)
        |
    NIMA MCP Server
        |
        | HTTP (FastAPI client)
        |
    NIMA API Server (localhost:8766)
        |
        |
    Unified SQLite (nima.db)

Usage:
    # Run MCP server
    python -m nima_core.mcp_server

    # Or use stdio transport
    python -m nima_core.mcp_server --transport stdio

See: https://modelcontextprotocol.io/
"""

from .server import NimaMCPServer, run_server

__all__ = ["NimaMCPServer", "run_server"]
