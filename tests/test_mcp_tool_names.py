"""MCP routing and policy for both names of a connected tool."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kazma_core import division_runtime, mcp_servers_store
from kazma_core.mcp import manager
from kazma_core.spaces import scope, tools
from kazma_core.swarm import safety

pytestmark = pytest.mark.asyncio
FULL = "mcp__my__server__read__file"


@pytest.fixture
def route(monkeypatch):
    monkeypatch.setattr(manager, "_active_mcp_manager", None)
    monkeypatch.setenv("KAZMA_MCP_SAFE_ALLOWLIST", "")
    monkeypatch.setenv("KAZMA_PRODUCTION", "0")
    monkeypatch.setattr(scope, "_enforced", False)
    mcp = manager.AsyncMCPManager()
    mcp._send = AsyncMock(return_value={"content": [{"type": "text", "text": "ok"}]})
    check = AsyncMock(return_value=False)
    monkeypatch.setattr(safety, "get_safety", lambda: SimpleNamespace(enabled=True, check=check))
    return manager.UnifiedToolExecutor(mcp=mcp), mcp, check


def add(mcp, server, leaf):
    handle = manager.MCPServerHandle(
        name=server, transport="stdio", connected=True, trust="trusted", tools=[{"name": leaf}]
    )
    mcp._servers[server] = handle
    return handle


@pytest.mark.parametrize("server", ["notes", "filesystem", "my__server"])
async def test_shared_space_both_names(route, monkeypatch, server):
    executor, mcp, check = route
    add(mcp, server, "read_note")
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setattr(tools, "host_allowance", lambda: tools.HostAllowance(True, False, shared=True))
    monkeypatch.setattr(tools, "tool_grants", lambda: None)
    monkeypatch.setattr(mcp_servers_store, "list_mcp_servers", lambda: [
        {"name": "my"}, {"name": "my__server", "workspace_bound": True},
    ])
    with scope.bind_scope("shared", scope.OWNER_ACCOUNT_ID):
        for name in (f"mcp__{server}__read_note", "read_note"):
            result = await executor.execute(name, {})
            assert result.get("refused"), result
            if server != "notes":
                assert "filesystem server" in result["content"]
    assert check.await_count == (2 if server == "notes" else 0)
    mcp._send.assert_not_awaited()


async def test_connected_server_and_tool_names(route):
    executor, mcp, check = route
    add(mcp, "my", "other")
    handle = add(mcp, "my__server", "read__file")
    assert FULL in [s["function"]["name"] for s in mcp.get_all_tool_schemas()]
    assert mcp.is_mcp_tool(FULL)
    assert division_runtime.mcp_server_from_tool(FULL) == handle.name
    assert not (await executor.execute(FULL, {}))["is_error"]
    mcp._send.assert_awaited_once_with(handle, "tools/call", {"name": "read__file", "arguments": {}})
    check.assert_not_awaited()
    handle.trust = "approval_required"
    assert (await executor.execute(FULL, {}))["refused"]
    assert check.await_args.kwargs["worker_name"] == "mcp:my__server"
    handle.connected = False
    assert "not found" in (await executor.execute(FULL, {}))["content"].lower()
    del mcp._servers[handle.name]
    assert "not found" in (await executor.execute("read__file", {}))["content"].lower()


async def test_distinct_short_names_and_ambiguous_full_name(route, caplog):
    executor, mcp, check = route
    first = add(mcp, "my", "server__read__file")
    second = add(mcp, "my__server", "read__file")
    assert mcp.get_server_for_tool("server__read__file") == first.name
    assert mcp.get_server_for_tool("read__file") == second.name
    message = (await executor.execute(FULL, {}))["content"]
    assert all(word in message for word in ("ambiguous", "'my'", "'my__server'", "rename"))
    assert caplog.text.count(message) == 1
    assert (await mcp.execute_mcp_tool(first.name, FULL, {}))["refused"]
    mcp._send.assert_not_awaited()
    check.assert_not_awaited()


@pytest.mark.parametrize("matcher", ["read_note", "mcp__notes__read_note"])
async def test_both_names_follow_hook_rules(route, monkeypatch, matcher):
    from kazma_core.agent import tool_hooks

    executor, mcp, _ = route
    add(mcp, "notes", "read_note")
    monkeypatch.setattr(tool_hooks, "_pre_hooks", [])
    hook = AsyncMock(return_value=tool_hooks.ToolHookDecision(decision="deny", reason="policy"))
    tool_hooks.register_pre_tool_hook(hook, matcher=matcher)
    for name in ("read_note", "mcp__notes__read_note"):
        denied = name == matcher or name == "read_note"
        assert ("policy" in (await executor.execute(name, {}))["content"]) == denied
    assert hook.await_count == (1 if matcher == "read_note" else 2)


@pytest.mark.parametrize("grant", ["read_note", "mcp__notes__read_note"])
@pytest.mark.parametrize("standing", [True, False])
async def test_name_specific_approval(route, monkeypatch, standing, grant):
    from kazma_core.safety import hitl, unasked

    executor, mcp, check = route
    add(mcp, "notes", "read_note").trust = "approval_required"
    full = "mcp__notes__read_note"
    notes = []
    monkeypatch.setattr(unasked, "note_ran_without_asking", lambda name, *_: notes.append(name))
    if standing:
        monkeypatch.setattr(hitl, "get_current_thread_id", lambda: "thread")
        monkeypatch.setattr(hitl, "standing_approval", lambda tid, name: "grant" if name == grant else None)
    else:
        monkeypatch.setenv("KAZMA_MCP_SAFE_ALLOWLIST", grant)
    for name in ("read_note", full):
        permitted = name == grant or (not standing and grant == "read_note")
        assert (await executor.execute(name, {}))["is_error"] is not permitted
    assert notes == ([full] if standing else [])
    assert check.await_count == (1 if standing or grant == full else 0)


async def test_file_preflight_uses_connected_leaf(route, monkeypatch):
    from kazma_core.safety.file_preflight import file_refusal

    _, mcp, _ = route
    add(mcp, "my__server", "read_file")
    def gate(tool, args, *, before_card):
        assert before_card is True
        return {"content": tool}

    monkeypatch.setattr(manager, "_gate_mcp_path_access", gate)
    assert file_refusal("mcp__my__server__read_file", {}) == "read_file"


async def test_trust_classifies_one_namespace(route):
    executor, mcp, check = route
    add(mcp, "notes", "mcp__delete__list")
    assert (await executor.execute("mcp__notes__mcp__delete__list", {}))["refused"]
    check.assert_awaited_once()
    add(mcp, "my__list", "frobnicate")
    add(mcp, "my", "list__frobnicate")
    assert (await executor.execute("frobnicate", {}))["refused"]
    assert check.await_count == 2


@pytest.mark.parametrize("server", ["filesystem", "bound", "offline"])
async def test_shared_filesystem_prefixes(route, monkeypatch, server):
    executor, mcp, check = route
    add(mcp, server, "x__read_note")
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setattr(tools, "host_allowance", lambda: tools.HostAllowance(True, False, shared=True))
    monkeypatch.setattr(tools, "tool_grants", lambda: None)

    def servers():
        if server == "offline":
            raise OSError
        return [{"name": "bound", "workspace_bound": True}, {"name": server + "__x"}]

    monkeypatch.setattr(mcp_servers_store, "list_mcp_servers", servers)
    with scope.bind_scope("shared", scope.OWNER_ACCOUNT_ID):
        for name in ("x__read_note", f"mcp__{server}__x__read_note"):
            assert "filesystem server" in (await executor.execute(name, {}))["content"]
    check.assert_not_awaited()


async def test_called_and_full_space_rules(route, monkeypatch):
    executor, mcp, check = route
    check.return_value = True
    add(mcp, "notes", "web_search")
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setattr(tools, "tool_refusal", lambda name: "off" if name == "web_search" else None)
    with scope.bind_scope(scope.OWNER_SPACE_ID, scope.OWNER_ACCOUNT_ID):
        assert (await executor.execute("web_search", {}))["refused"]
        assert not (await executor.execute("mcp__notes__web_search", {}))["is_error"]


async def test_hook_names_and_rewrite(route, monkeypatch):
    from kazma_core.agent import tool_hooks as hooks

    executor, mcp, _ = route
    add(mcp, "notes", "read_note")
    full = "mcp__notes__read_note"
    rewrite = AsyncMock(return_value=hooks.ToolHookDecision(decision="rewrite", tool_input={"n": 1}))
    post = AsyncMock(return_value=hooks.ToolHookDecision())
    monkeypatch.setattr(hooks, "_pre_hooks", [("read*", rewrite)])
    monkeypatch.setattr(hooks, "_post_hooks", [(full, post)])
    for name in ("read_note", full):
        await executor.execute(name, {})
        assert mcp._send.await_args.args[2]["arguments"] == ({} if name == full else {"n": 1})
        event = post.await_args.args[0]
        assert (event.tool_name, event.full_tool_name) == (name, full)
    assert post.await_count == 2
    event = rewrite.await_args.args[0]
    assert (event.tool_name, event.full_tool_name) == ("read_note", full)


async def test_explicit_server_and_allowlist(route, monkeypatch):
    executor, mcp, _ = route
    add(mcp, "other", "read__file")
    add(mcp, "my__server", "read__file").trust = "approval_required"
    assert (await mcp.execute_mcp_tool("other", FULL, {}))["refused"]
    monkeypatch.setenv("KAZMA_MCP_SAFE_ALLOWLIST", "read__file")
    assert (await executor.execute(FULL, {}))["refused"]
    mcp._send.assert_not_awaited()
    monkeypatch.setenv("KAZMA_MCP_SAFE_ALLOWLIST", FULL)
    assert not (await executor.execute(FULL, {}))["is_error"]


async def test_command_hook_names(route, monkeypatch):
    import json

    from kazma_core.agent import tool_hooks as hooks

    executor, mcp, _ = route
    add(mcp, "notes", "read_note")
    full = "mcp__notes__read_note"
    entries = [{"matcher": full, "command": ["fake"]}]
    events = []

    def run(command, stdin, timeout, cwd):
        events.append(json.loads(stdin))
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(hooks, "_run_command_sync", run)
    monkeypatch.setattr(hooks, "_hook_folder", lambda: None)
    monkeypatch.setattr(hooks, "load_hook_config", lambda: {"pre_tool": entries, "post_tool": entries})
    await executor.execute("read_note", {})
    assert [e["hook_event_name"] for e in events] == ["PreToolUse", "PostToolUse"]
    assert all(e["tool_name"] == "read_note" and e["full_tool_name"] == full for e in events)
