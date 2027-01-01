"""Workspace bindings describe connected handles, even across failures."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kazma_core.mcp.manager import AsyncMCPManager, MCPServerHandle
from kazma_core.workspace import binding, mcp_rebind


@pytest.fixture
def roots(tmp_path, monkeypatch):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    monkeypatch.setattr(binding, "_bound_mcp_root", old.resolve())
    monkeypatch.setattr(mcp_rebind, "_rebind_lock", asyncio.Lock())
    monkeypatch.setattr(mcp_rebind, "_last_rebind_at", 0.0)
    return old, new


@pytest.mark.asyncio
async def test_failed_rebind_cannot_claim_new_root(roots):
    old, new = roots
    ex = SimpleNamespace(
        _server_configs={"fs": {"name": "fs", "workspace_bound": True, "command": ["fixture", "${KAZMA_ACTIVE_WORKSPACE}"]}},
        disconnect_server=AsyncMock(side_effect=ConnectionError("old connection survives")),
        connect_server=AsyncMock(),
    )
    assert await mcp_rebind.rebind_workspace_mcp_servers(new, executor=ex) == 0
    assert binding.get_bound_mcp_root() != new.resolve()
    ex.connect_server.assert_not_awaited()


@pytest.mark.asyncio
async def test_swallowed_connection_failure_is_not_success(roots):
    _, new = roots
    ex = SimpleNamespace(
        _server_configs={"fs": {"name": "fs", "workspace_bound": True}},
        disconnect_server=AsyncMock(return_value=True),
        connect_server=AsyncMock(return_value=0),
        is_server_connected=lambda _: False,
    )
    assert await mcp_rebind.rebind_workspace_mcp_servers(new, executor=ex) == 0
    assert binding.get_bound_mcp_root() is None


@pytest.mark.asyncio
async def test_concurrent_scope_creation_spawns_once(roots, monkeypatch):
    _, new = roots
    mgr = AsyncMCPManager()
    mgr._server_templates["fs"] = {"name": "fs", "workspace_bound": True}
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def connect(name, cfg):
        calls.append(name)
        entered.set()
        await release.wait()
        mgr._servers[name] = MCPServerHandle(name=name, transport="stdio", connected=True)
        return 0

    monkeypatch.setattr(mgr, "_connect_stdio", connect)
    one = asyncio.create_task(mgr._get_or_spawn_scoped("fs", new))
    await entered.wait()
    two = asyncio.create_task(mgr._get_or_spawn_scoped("fs", new))
    await asyncio.sleep(0)
    release.set()
    first, second = await asyncio.gather(one, two)
    assert len(calls) == 1
    assert first is second


@pytest.mark.asyncio
async def test_scoped_capacity_does_not_evict_busy_handle(roots, monkeypatch):
    old, new = roots
    mgr = AsyncMCPManager()
    mgr._MAX_SCOPED = 1
    busy = MCPServerHandle(name="busy", transport="stdio", connected=True)
    busy.in_flight = 1
    mgr._scoped[("fs", str(old))] = busy
    mgr._server_templates["fs"] = {"name": "fs", "workspace_bound": True}

    async def connect(name, cfg):
        mgr._servers[name] = MCPServerHandle(name=name, transport="stdio", connected=True)

    monkeypatch.setattr(mgr, "_connect_stdio", connect)
    close = AsyncMock()
    monkeypatch.setattr(mgr, "_close_handle", close)
    assert await mgr._get_or_spawn_scoped("fs", new) is None
    assert busy in mgr._scoped.values()
    assert not any(c.args[0] is busy for c in close.call_args_list)


@pytest.mark.asyncio
async def test_scope_checks_actual_handle_root(roots, monkeypatch):
    old, new = roots
    mgr = AsyncMCPManager()
    mgr._server_templates["fs"] = {"name": "fs", "workspace_bound": True}
    handle = MCPServerHandle(name="fs", transport="stdio", connected=True)
    handle.workspace_root = old.resolve()
    monkeypatch.setattr(binding, "_bound_mcp_root", new.resolve())
    import kazma_core.ide.workspace_scope as scope
    monkeypatch.setattr(scope, "resolve_workspace_root", lambda: new.resolve())
    monkeypatch.setattr(mgr, "_get_or_spawn_scoped", AsyncMock(return_value=None))
    _, denial = await mgr._route_workspace_scope("fs", handle)
    assert denial is not None and denial["is_error"]


def test_initial_binding_is_recorded_only_from_connected_handles(roots, monkeypatch):
    old, new = roots
    manager = AsyncMCPManager()
    ex = SimpleNamespace(_mcp=manager, _server_configs={"fs": {"name": "fs", "workspace_bound": True}})
    monkeypatch.setattr(mcp_rebind, "_executor_ref", ex)
    mcp_rebind.record_verified_mcp_binding(manager)
    assert binding.get_bound_mcp_root() is None
    manager._servers["fs"] = MCPServerHandle(name="fs", transport="stdio", connected=True, workspace_root=old.resolve())
    mcp_rebind.record_verified_mcp_binding(manager)
    assert binding.get_bound_mcp_root() == old.resolve()
    manager._servers["fs"].workspace_root = new.resolve()
    manager._servers["fs"].connected = False
    mcp_rebind.record_verified_mcp_binding(manager)
    assert binding.get_bound_mcp_root() is None


@pytest.mark.asyncio
async def test_every_change_of_the_folder_moves_the_server(roots, tmp_path, monkeypatch):
    """The second change too: the stored form keeps its placeholder, so the
    folder of the first one is never written into it. A server for another
    folder's work starts from the same stored form."""
    from kazma_core.mcp.manager import UnifiedToolExecutor

    manager = AsyncMCPManager()
    started = []

    async def start(name, cfg):
        started.append((name, *cfg["command"][1:], cfg["env"]["ROOT"]))
        manager._servers[name] = MCPServerHandle(name=name, transport="stdio", connected=True)
        return 1

    monkeypatch.setattr(manager, "_connect_stdio", start)
    monkeypatch.setattr(manager, "disconnect_server", AsyncMock(side_effect=lambda n, **_: manager._servers.pop(n, None)))
    monkeypatch.setattr(mcp_rebind, "install_mcp_workspace_rebind", lambda *_: None)
    monkeypatch.setattr(binding, "resolve_active_root", lambda: roots[0])
    monkeypatch.setattr("kazma_core.mcp.manager._active_mcp_manager", None)  # put back after the test
    ex = UnifiedToolExecutor(mcp=manager)
    stored = {"name": "git", "command": ["git-server", "--repository", "${KAZMA_ACTIVE_WORKSPACE}", "--read"],
              "env": {"ROOT": "${KAZMA_ACTIVE_WORKSPACE}"}}
    await ex.connect_server(stored)
    folders = [roots[0], roots[1], tmp_path / "third", roots[0]]
    for folder in folders[1:]:
        assert await mcp_rebind.rebind_workspace_mcp_servers(folder, executor=ex) == 1
        assert binding.get_bound_mcp_root() == folder == manager._servers["git"].workspace_root
    assert started == [("git", "--repository", str(f), "--read", str(f)) for f in folders]
    assert ex._server_configs["git"] == manager._server_templates["git"] == stored


@pytest.mark.asyncio
async def test_after_two_changes_everyone_gets_the_right_folder(roots, tmp_path, monkeypatch):
    """A task for another folder gets a server there, a server that could not
    start at one change starts at the next, and one that follows no folder
    keeps running."""
    from kazma_core.mcp.manager import UnifiedToolExecutor
    from kazma_core.observability import ops_alerts

    monkeypatch.setattr(ops_alerts, "alert", lambda *_, **__: None)
    manager, down, started = AsyncMCPManager(), [], []

    async def start(name, cfg):
        folder = cfg["command"][-1]
        if folder in down:
            raise ConnectionError("no start here")
        started.append((name.partition("__")[0], folder))
        manager._servers[name] = MCPServerHandle(name=name, transport="stdio", connected=True)
        return 1

    monkeypatch.setattr(manager, "_connect_stdio", start)
    monkeypatch.setattr(mcp_rebind, "install_mcp_workspace_rebind", lambda *_: None)
    monkeypatch.setattr(mcp_rebind, "_executor_ref", None)
    monkeypatch.setattr(binding, "resolve_active_root", lambda: roots[0])
    monkeypatch.setattr("kazma_core.mcp.manager._active_mcp_manager", None)
    ex = UnifiedToolExecutor(mcp=manager)
    await ex.connect_server({"name": "git", "command": ["git-server", "${KAZMA_ACTIVE_WORKSPACE}"]})
    await ex.connect_server({"name": "notes", "command": ["notes-server", "fixed"]})
    old, second, third, task = roots[0], roots[1], tmp_path / "third", tmp_path / "task"
    down.append(str(second))
    assert await mcp_rebind.rebind_workspace_mcp_servers(second, executor=ex) == 0
    assert "git" not in manager._servers and binding.get_bound_mcp_root() is None
    assert await mcp_rebind.rebind_workspace_mcp_servers(third, executor=ex) == 1
    assert await mcp_rebind.rebind_workspace_mcp_servers(old, executor=ex) == 1
    assert (await manager._get_or_spawn_scoped("git", task)).workspace_root == task
    assert started == [("git", str(old)), ("notes", "fixed"), ("git", str(third)), ("git", str(old)), ("git", str(task))]
