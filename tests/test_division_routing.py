"""Division decisions follow the configured MCP server."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import division_runtime as div
from kazma_core.agent import tool_registry as tr
from kazma_core.mcp import manager

SERVER = "travel-api.test"
FULL = f"mcp__{SERVER}__book"
pytestmark = pytest.mark.asyncio


@pytest.fixture
def route(monkeypatch):
    monkeypatch.setenv("KAZMA_DIVISION", "sales")
    monkeypatch.setattr(div, "_known_division", None)
    monkeypatch.setattr(div, "_rbac", SimpleNamespace(divisions={}))
    monkeypatch.setattr(div, "_flow", SimpleNamespace(request_access=AsyncMock(return_value=SimpleNamespace(id=7))))
    monkeypatch.setattr(div, "_yaml_cache", {"sales": {"denied_mcp_servers": [SERVER]}})
    monkeypatch.setattr(manager, "_active_mcp_manager", None)
    mcp = manager.AsyncMCPManager()
    mcp._servers[SERVER] = manager.MCPServerHandle(
        name=SERVER, transport="stdio", connected=True, trust="trusted", tools=[{"name": "book"}]
    )
    mcp._send = AsyncMock(return_value={"content": [{"type": "text", "text": "ok"}]})
    return manager.UnifiedToolExecutor(mcp=mcp), mcp


@pytest.mark.parametrize("name", ["book", FULL, "mcp__travel_api__book"])
@pytest.mark.parametrize("allowed", [False, True])
async def test_server_decision(route, name, allowed):
    executor, mcp = route
    if allowed:
        div._yaml_cache["sales"] = {"allowed_mcp_servers": [SERVER]}
    if name.startswith("mcp__travel_api__"):
        mcp._servers["travel_api"] = mcp._servers[SERVER]
    lookup = mcp.get_server_for_tool = Mock(wraps=mcp.get_server_for_tool)
    mcp.is_mcp_tool = Mock(side_effect=AssertionError("Expected one routing lookup"))
    result = await executor.execute(name, {})
    if allowed:
        assert not result["is_error"]
        mcp._send.assert_awaited_once()
    else:
        assert result.get("refused"), result
        assert result["content"] == f"[division] MCP server '{SERVER}' is outside sales allowlist. Authorization request 7 pending."
        mcp._send.assert_not_awaited()
    lookup.assert_called_once_with(name)


async def test_server_operations(route):
    _, mcp = route
    for result in (
        await mcp.execute_mcp_tool(SERVER, "mcp__other__book", {}),
        await mcp.read_resource(SERVER, "data:item"),
        await mcp.get_prompt(SERVER, "summary"),
    ):
        assert result.get("refused"), result
    asked = div._flow.request_access.await_count
    assert await mcp.list_resources() == await mcp.list_prompts() == []
    assert div._flow.request_access.await_count == asked  # a list asks for nothing
    mcp._send.assert_not_awaited()


async def test_local_priority_and_check_failure(route, monkeypatch):
    executor, mcp = route
    monkeypatch.setattr(tr, "_PERMISSION_MANAGER_RESOLVED", True)
    monkeypatch.setattr(tr, "_PERMISSION_MANAGER", None)
    monkeypatch.setattr("kazma_core.safety.commitment.authorize_effect", lambda *a, **k: SimpleNamespace(decision="allow"))
    local = executor._local = tr.LocalToolRegistry(include_builtins=False)
    calls = []

    @local.register(description="book")
    def book() -> str:
        calls.append(True)
        return "local"

    assert not (await executor.execute("book", {}))["is_error"]
    monkeypatch.setattr(div, "check_division_tool", AsyncMock(side_effect=RuntimeError))
    for result in (await local.execute("book", {}), await executor.execute(FULL, {})):
        assert result == {"content": "Division permissions check failed. Nothing ran.", "is_error": True, "refused": True}
    assert calls == [True]
    mcp._send.assert_not_awaited()


async def test_no_division(route, monkeypatch):
    executor, mcp = route
    context = Mock(return_value=None)
    monkeypatch.setattr(div, "current_division_context", context)
    assert not (await executor.execute("book", {}))["is_error"]
    context.assert_called_once_with()
    mcp._send.assert_awaited_once()


async def test_direct_client(route):
    from kazma_core.mcp_client import MCPClient, MCPError

    client = MCPClient()
    client._connected = True
    client._config = SimpleNamespace(name=SERVER)
    client._send = AsyncMock(return_value={})
    with pytest.raises(MCPError, match="Authorization request 7 pending"):
        await client.call_tool("book")
    client._send.assert_not_awaited()


async def test_settings_division(route, monkeypatch):
    _, mcp = route
    monkeypatch.delenv("KAZMA_DIVISION")
    settings = Mock()
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: settings)
    settings.get.side_effect = RuntimeError  # nothing known yet
    result = await mcp.execute_mcp_tool(SERVER, "book", {})
    assert result["content"] == "Division permissions check failed. Nothing ran."
    for known, runs in (("sales", False), ("", True)):  # then the last answer counts
        settings.get.side_effect, settings.get.return_value = None, known
        assert div.division_enforcement_on() is not runs
        settings.get.side_effect = RuntimeError
        assert bool((await mcp.execute_mcp_tool(SERVER, "book", {})).get("refused")) is not runs
    mcp._send.assert_awaited_once()


async def test_an_unknown_tool_with_spaces_on(route, monkeypatch):
    executor, _ = route
    monkeypatch.setattr("kazma_core.spaces.scope._enforced", True)
    assert "not found" in (await executor.execute("no_such_tool", {}))["content"]
