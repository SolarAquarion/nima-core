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

__all__ = ["NimaMCPServer", "run_server"]


def __getattr__(name: str):
    if name in ("NimaMCPServer", "run_server"):
        from .server import NimaMCPServer, run_server  # noqa: PLC0415

        globals()["NimaMCPServer"] = NimaMCPServer
        globals()["run_server"] = run_server
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return __all__ + list(globals().keys())
