"""Only the person's yes may put an MCP key on a child's command line."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from kazma_core.mcp import command_key
from kazma_core.mcp.manager import AsyncMCPManager
from kazma_ui.mcp_ui import _probe_server

from tests.test_mcp_server_edit import ARG, FAKE, machine  # noqa: F401

KEY = "mcp.command_key_yes"


@pytest.fixture(autouse=True)
def nothing_is_allowed(machine):  # noqa: F811
    machine[0].set(KEY, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("cfg", [
    ARG, {"command": ["npx", "-y", "pkg", "--api-key=" + FAKE]},
    {"command": ["cmd", "/c", "pkg", "--api-key", FAKE]},
    {"command": ["runner", f"https://user:{FAKE}@example.org"]},
], ids=["arg", "npx", "cmd", "url"])
async def test_both_launchers_wait(machine, cfg, caplog):
    store, calls = machine
    server = dict(cfg, name="a")
    await AsyncMCPManager().connect_from_config([server], quiet=True)
    result = await _probe_server(server, "a")
    if calls:
        pytest.fail("Unapproved command reached the fake launcher")
    assert result["command_key"] and FAKE not in str(result) + caplog.text
    assert await asyncio.to_thread(command_key.approve, "a", result["command_key"], lambda: [server])
    await AsyncMCPManager().connect_from_config([server], quiet=True)
    await _probe_server(server, "a")
    assert len(calls) == 2 and calls[0][0] == calls[1][0] and FAKE in str(calls[0][0])
    assert FAKE not in caplog.text + str(await asyncio.to_thread(store.get, KEY))


def test_only_admin_session_and_current_shape(machine, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from unittest.mock import AsyncMock
    from kazma_ui.mcp_ui import create_mcp_router

    agent = SimpleNamespace(stored_mcp_servers=lambda: [ARG], start_mcp_server=AsyncMock(return_value={"status": "ok"}))
    app = FastAPI()
    app.include_router(create_mcp_router(agent, None))
    client = TestClient(app)
    fp = command_key._stored_shape(ARG)
    for source, role, value, code in [("token", "ok", fp, 403), ("session", "forbidden", fp, 403),
                                      ("session", "ok", "stale", 409), ("session", "ok", fp, 200)]:
        monkeypatch.setattr("kazma_ui.auth.get_request_principal", lambda _, s=source: {"source": s})
        monkeypatch.setattr("kazma_ui.auth.admin_decision", lambda _, r=role: r)
        assert client.post("/api/mcp/servers/a/start", json={"command_key": value}).status_code == code
    agent.start_mcp_server.assert_awaited_once_with("a")
