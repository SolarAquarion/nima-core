"""Round-trip tests for the NIMA MCP server.

We don't spin up the real stdio transport here — the MCP SDK's own test
suite covers that. Instead we verify the dispatch layer we own:

  1. `list_tools` registers exactly the 4 canonical tools with the
     required params from the consolidation plan (AC2).
  2. `call_tool` routes each of the 4 tools through the right
     `NimaMCPClient` method and surfaces the result as `TextContent`.
  3. HTTP errors from the API layer are translated into readable
     error responses instead of crashing the handler.

The tests monkeypatch `NimaMCPClient.*` methods to return canned
responses, so they run hermetically without a live API at port 8766.
"""

from __future__ import annotations

import json

import httpx
import pytest

from mcp.types import CallToolRequest, ListToolsRequest  # type: ignore[import-not-found]

from nima_core.mcp_server.server import NimaMCPClient, NimaMCPServer


EXPECTED_TOOLS = {
    "nima_memorize": {"text", "user_id"},
    "nima_recall": {"query", "user_id"},
    "nima_health": set(),
    "nima_forget": {"memory_id", "user_id"},
}


def _server_with_stub_client(monkeypatch: pytest.MonkeyPatch) -> NimaMCPServer:
    """Return a NimaMCPServer whose client methods are stubbed."""

    async def stub_memorize(self, text, user_id, workspace_path=None):  # noqa: ARG001
        return {"ok": True, "stored": True, "message": "Stored", "elapsed_ms": 1.2}

    async def stub_recall(self, query, user_id, top_k=7):  # noqa: ARG001
        return {
            "memories": [
                {"turn_id": "t1", "who": user_id, "text": f"memory about {query}", "rrf_score": 0.91},
            ],
            "count": 1,
            "query": query,
            "method": "hebbian_rrf",
            "elapsed_ms": 7.4,
        }

    async def stub_health(self):  # noqa: ARG001
        return {"ok": True, "version": "2.0.0", "storage": {"graph_exists": True}}

    async def stub_forget(self, memory_id, user_id):  # noqa: ARG001
        return {"ok": True, "memory_id": memory_id, "namespace": user_id}

    monkeypatch.setattr(NimaMCPClient, "memorize", stub_memorize)
    monkeypatch.setattr(NimaMCPClient, "recall", stub_recall)
    monkeypatch.setattr(NimaMCPClient, "health", stub_health)
    monkeypatch.setattr(NimaMCPClient, "forget", stub_forget)
    return NimaMCPServer()


async def _list_tools(server: NimaMCPServer):
    handler = server.server.request_handlers[ListToolsRequest]
    result = await handler(ListToolsRequest(method="tools/list", params=None))
    return result.root.tools if hasattr(result, "root") else result.tools


async def _call_tool(server: NimaMCPServer, name: str, arguments: dict):
    handler = server.server.request_handlers[CallToolRequest]
    from mcp.types import CallToolRequestParams

    req = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(name=name, arguments=arguments),
    )
    result = await handler(req)
    content = result.root.content if hasattr(result, "root") else result.content
    return content


@pytest.mark.asyncio
async def test_list_tools_exposes_four_canonical_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _server_with_stub_client(monkeypatch)
    tools = await _list_tools(server)

    names = {t.name for t in tools}
    assert names == set(EXPECTED_TOOLS), f"unexpected tool set: {names}"

    for tool in tools:
        required = set(tool.inputSchema.get("required", []))
        assert required == EXPECTED_TOOLS[tool.name], (
            f"{tool.name} required params mismatch: {required} != {EXPECTED_TOOLS[tool.name]}"
        )


@pytest.mark.asyncio
async def test_nima_memorize_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _server_with_stub_client(monkeypatch)
    content = await _call_tool(
        server, "nima_memorize", {"text": "hello", "user_id": "lilu"}
    )
    assert len(content) == 1
    payload = json.loads(content[0].text)
    assert payload["ok"] is True and payload["stored"] is True


@pytest.mark.asyncio
async def test_nima_recall_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _server_with_stub_client(monkeypatch)
    content = await _call_tool(
        server, "nima_recall", {"query": "nima", "user_id": "lilu", "limit": 3}
    )
    assert len(content) == 1
    assert "memory about nima" in content[0].text


@pytest.mark.asyncio
async def test_nima_health_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _server_with_stub_client(monkeypatch)
    content = await _call_tool(server, "nima_health", {})
    assert len(content) == 1
    payload = json.loads(content[0].text)
    assert payload["ok"] is True


@pytest.mark.asyncio
async def test_nima_forget_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _server_with_stub_client(monkeypatch)
    content = await _call_tool(
        server, "nima_forget", {"memory_id": 42, "user_id": "lilu"}
    )
    payload = json.loads(content[0].text)
    assert payload["memory_id"] == 42 and payload["namespace"] == "lilu"


@pytest.mark.asyncio
async def test_nima_forget_rejects_non_numeric_memory_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """memory_id must be validated before int() cast.

    Two error paths are acceptable and both prove the contract:
      1. MCP SDK catches the type mismatch first (inputSchema says
         memory_id is an integer) and returns "Input validation
         error: ... is not of type 'integer'".
      2. If anything ever bypasses SDK validation, the handler's own
         try/except returns "memory_id must be a positive integer".
    Both paths exist intentionally; either one passes this test.
    """
    server = _server_with_stub_client(monkeypatch)
    content = await _call_tool(
        server, "nima_forget", {"memory_id": "not-a-number", "user_id": "lilu"}
    )
    text = content[0].text
    assert (
        "memory_id must be a positive integer" in text
        or ("Input validation error" in text and "integer" in text)
    ), f"unexpected response text: {text!r}"


@pytest.mark.asyncio
async def test_nima_forget_rejects_non_positive_memory_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _server_with_stub_client(monkeypatch)
    content = await _call_tool(
        server, "nima_forget", {"memory_id": 0, "user_id": "lilu"}
    )
    assert "memory_id must be a positive integer" in content[0].text


@pytest.mark.asyncio
async def test_missing_required_args_returns_error_not_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing required params must surface as an error message, not a traceback.

    The MCP SDK validates `inputSchema.required` before our handler runs
    and returns its own message ("Input validation error: ..."). Our
    handler also has a defensive guard for empty-string values that
    bypass schema validation. Either path is acceptable — the contract
    is just "don't crash, return a readable error".
    """
    server = _server_with_stub_client(monkeypatch)
    content = await _call_tool(server, "nima_memorize", {"text": "hi"})
    text = content[0].text
    assert (
        text.startswith("error:")
        or text.startswith("Input validation error")
    ), f"unexpected response text: {text!r}"
    assert "user_id" in text


@pytest.mark.asyncio
async def test_http_error_from_api_is_surfaced(monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_forget(self, memory_id, user_id):  # noqa: ARG001
        raise httpx.HTTPStatusError(
            "404",
            request=httpx.Request("DELETE", "http://testserver/memory/1"),
            response=httpx.Response(404, text='{"detail": "not found"}'),
        )

    server = _server_with_stub_client(monkeypatch)
    monkeypatch.setattr(NimaMCPClient, "forget", failing_forget)

    content = await _call_tool(
        server, "nima_forget", {"memory_id": 1, "user_id": "lilu"}
    )
    assert content[0].text.startswith("error: HTTP 404")
