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


async def test_direct_client(route, monkeypatch):
    from kazma_core.mcp_client import MCPClient, MCPError

    client = MCPClient()
    client._connected = True
    client._config = SimpleNamespace(name=SERVER)
    client._send = AsyncMock(return_value={})
    with pytest.raises(MCPError, match="Authorization request 7 pending"):
        await client.call_tool("book")

    async def reconnect(*args, **kwargs):
        client._config = SimpleNamespace(name="another")

    monkeypatch.setattr(div, "check_division_tool", reconnect)
    with pytest.raises(MCPError, match="Nothing ran"):  # it was judged for the server before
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


@pytest.mark.parametrize("division", ["", "sales", None])
async def test_startup_division(route, monkeypatch, division):
    import asyncio

    from kazma_core.skills import switches

    _, mcp = route
    monkeypatch.delenv("KAZMA_DIVISION")
    store = Mock()
    store.get_category.return_value = {}
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: store)
    monkeypatch.setattr(switches, "_tools_source", None)
    monkeypatch.setattr(switches, "_tools_off", None)

    def read(key):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        if division is None:
            raise RuntimeError
        return division

    store.get.side_effect = read
    switches.load_tool_switches()
    store.get.assert_called_once_with("agent.division")
    store.get.side_effect = RuntimeError
    result = await mcp.execute_mcp_tool(SERVER, "book", {})
    assert result["is_error"] is (division != "")
    assert mcp._send.await_count == int(division == "")


async def test_call_without_division(route, monkeypatch):
    executor, mcp = route
    monkeypatch.setattr(div, "current_division_context", lambda: None)
    monkeypatch.setattr(div, "check_division_tool", AsyncMock(side_effect=RuntimeError))
    assert not (await executor.execute("book", {}))["is_error"]
    mcp._send.assert_awaited_once()


async def test_direct_server_name(route):
    _, mcp = route
    mcp._servers["travel"] = mcp._servers[SERVER]
    assert (await mcp.execute_mcp_tool("travel", "book", {}))["refused"]
    mcp._send.assert_not_awaited()


@pytest.mark.parametrize("kind", ["resources", "prompts"])
async def test_listing_summary(route, monkeypatch, kind):
    from kazma_core.mcp import spec_tools

    _, mcp = route
    listing = getattr(spec_tools, "mcp_list_" + kind)
    denied = await listing()
    assert denied.startswith("Error:") and SERVER in denied and "denied" in denied
    mcp._servers["other"] = manager.MCPServerHandle(name="other", transport="stdio", connected=True)
    mcp._send.return_value = {kind: [{"name": "item", "refused": True}]}
    mixed = await listing()
    assert not mixed.startswith("Error:") and SERVER in mixed and "denied" in mixed
    assert mixed.index("<kazma:data") < mixed.index("item") < mixed.index("</kazma:data>")
    monkeypatch.setattr(div, "check_division_tool", AsyncMock(side_effect=RuntimeError))
    failed = await listing(SERVER)
    assert failed.startswith("Error:") and SERVER in failed and "Nothing ran." in failed


async def test_spec_messages(route, monkeypatch):
    from kazma_core.mcp import spec_tools

    _, mcp = route
    for method, tool in (("read_resource", spec_tools.mcp_read_resource), ("get_prompt", spec_tools.mcp_get_prompt)):
        refused = await tool(SERVER, "sample")
        assert refused.startswith("Error:") and "pending" in refused and "<kazma:data" not in refused
        monkeypatch.setattr(mcp, method, AsyncMock(return_value={"is_error": True, "content": "detail"}))
        error = await tool(SERVER, "sample")
        assert error.index("<kazma:data") < error.index("detail") < error.index("</kazma:data>")


async def test_division_reads(route, monkeypatch):
    _, mcp = route
    monkeypatch.delenv("KAZMA_DIVISION")
    store = Mock()
    store.get.return_value = ""
    monkeypatch.setattr("kazma_core.config_store.get_config_store", lambda: store)
    for name in ("two", "three"):
        mcp._servers[name] = manager.MCPServerHandle(name=name, transport="stdio", connected=True)
    for operation, count in (
        (mcp.execute_mcp_tool(SERVER, "book", {}), 1),
        (mcp.read_resource(SERVER, "data:item"), 1),
        (mcp.get_prompt(SERVER, "sample"), 1),
        (mcp.list_prompts(), 3),
        (mcp.list_resources(), 3),
    ):
        store.get.reset_mock()
        await operation
        assert sum(args.args == ("agent.division",) for args in store.get.call_args_list) == count
