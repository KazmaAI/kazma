"""A late MCP response cannot undo a person's choice."""
from __future__ import annotations

import asyncio
from functools import partial
from unittest.mock import AsyncMock

import pytest

from kazma_core import settings_mcp
from kazma_core.config_store import get_config_store
from kazma_core.mcp import oauth
from kazma_core.security import vault as module
from kazma_core.spaces import scope
from kazma_core.tenant_context import tenant_scope
from kazma_core.mcp_servers_store import delete_mcp_server, upsert_mcp_server

from tests.test_mcp_secrets import vault  # noqa: F401

URL = "https://notes.invalid/mcp"
NAME = "order-test"

def save(token="old", url=URL, **extra):
    oauth._save_tokens(NAME, url, token, dict(access_token=token, **extra))

@pytest.mark.parametrize("action", ["replace", "clear", "different", "join", "cancel", "full"])
async def test_late_renewal(action, vault, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    async def renew(record):
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        return {"access_token": "renewed", "expires_in": 3600}

    server = AsyncMock(side_effect=renew)
    monkeypatch.setattr(oauth, "_refresh", server)
    await asyncio.to_thread(save, refresh_token="once", expires_in=-1)
    read = partial(oauth.get_valid_token, NAME, resource_url=URL)
    async with asyncio.TaskGroup() as group:
        first = group.create_task(read())
        await asyncio.wait_for(entered.wait(), 5)
        if action == "clear":
            await asyncio.to_thread(oauth.clear_oauth, NAME)
        elif action in ("join", "cancel"):
            joined, wrap = asyncio.Event(), asyncio.wrap_future
            monkeypatch.setattr(asyncio, "wrap_future", lambda f: joined.set() or wrap(f))
            second = group.create_task(read())
            await asyncio.wait_for(joined.wait(), 5)
            if action == "cancel":
                first.cancel()
        elif action == "full":
            monkeypatch.setattr(await asyncio.to_thread(get_config_store), "atomic_update", lambda *args: None)
        else:
            await asyncio.to_thread(save, "latest", URL if action == "replace" else URL + "/other")
        release.set()
    expected = dict(replace="latest", join="renewed", cancel="renewed", full="renewed").get(action)
    assert (second if action == "cancel" else first).result() == expected
    assert action != "join" or second.result() == expected
    assert action == "full" or await read() == expected
    server.assert_awaited_once()

@pytest.mark.parametrize("spaces", [False, True])
@pytest.mark.parametrize("rotate", [False, True])
async def test_restart(vault, monkeypatch, spaces, rotate, tmp_path):
    path = tmp_path / "seed.yaml"
    monkeypatch.setattr(scope, "_enforced", spaces)
    with scope.bind_scope("default", "owner"), tenant_scope("default"):
        await asyncio.to_thread(upsert_mcp_server, {"name": NAME, "url": URL}, yaml_path=path)
        await asyncio.to_thread(save, refresh_token="once", expires_in=-1)
    server = AsyncMock(return_value=dict(access_token="new", refresh_token="next" if rotate else "once"))
    monkeypatch.setattr(oauth, "_refresh", server)
    with tenant_scope(None):
        answers = [await oauth.get_valid_token(NAME) for _ in range(3)]
    assert answers == ["new"] * 3
    with scope.bind_scope("default", "owner"), tenant_scope("default"):
        assert await asyncio.to_thread(delete_mcp_server, NAME, yaml_path=path)
    assert not await asyncio.to_thread(vault.describe_secret, "cfg:" + oauth._config_key(NAME))
    server.assert_awaited_once()

@pytest.mark.parametrize("when", ["remove", "clear", "opening", "exchange", "cancel", "log"])
async def test_clear_ends_browser_login(vault, monkeypatch, tmp_path, when, caplog):
    async def listen(pending, port):
        pending.listening.set()
        await asyncio.wait_for(pending.finished.wait(), 5)
    async def exchange(*args):
        if when == "exchange":
            await asyncio.to_thread(oauth.clear_oauth, NAME)
        return {"access_token": "late"}
    monkeypatch.setattr(oauth, "_run_callback_listener", listen)
    for step in ("_server_place", "_register_client"):
        monkeypatch.setattr(oauth, step, AsyncMock(return_value="client"))
    monkeypatch.setattr(oauth, "discover_auth_requirements", AsyncMock(return_value={
        "registration_endpoint": URL, "authorization_endpoint": URL, "token_endpoint": URL}))
    monkeypatch.setattr(oauth, "_exchange_code", exchange)
    path = tmp_path / "seed.yaml"
    if when == "remove":
        await asyncio.to_thread(upsert_mcp_server, {"name": NAME, "url": URL}, yaml_path=path)
    thread = asyncio.to_thread
    async def intercept(fn, *args, **kw):
        if fn.__name__ == "register" and when == "opening":
            await thread(oauth.clear_oauth, NAME)
        result = await thread(fn, *args, **kw)
        if fn.__name__ == "register" and when == "cancel":
            raise asyncio.CancelledError
        return result
    monkeypatch.setattr(asyncio, "to_thread", intercept)
    start = oauth.start_oauth_flow(NAME, URL, open_browser=False)
    if when in ("opening", "cancel"):
        with pytest.raises(oauth.MCPOAuthError if when == "opening" else asyncio.CancelledError):
            await start
        assert NAME not in oauth._pending
        return
    await start
    pending = oauth._pending[NAME]
    if when == "remove":
        await thread(delete_mcp_server, NAME, yaml_path=path)
    if when == "clear":
        await thread(oauth.clear_oauth, NAME)
    if when in ("clear", "remove"):
        assert NAME not in oauth._pending
    pending.code = None if when == "log" else "late-code"
    pending.done.set()
    await asyncio.wait_for(pending.finished.wait(), 5)
    assert not pending.stored and await oauth.get_valid_token(NAME) is None
    if when == "log":
        assert "did not carry an authorization code" in caplog.text

def test_remove_forgets_login(vault, tmp_path):
    path = tmp_path / "seed.yaml"
    entry = {"name": NAME, "url": URL, "transport": "streamable_http"}
    upsert_mcp_server(entry, yaml_path=path)
    save()
    assert oauth._load_tokens(NAME) and vault.list_secrets()
    delete_mcp_server(NAME, yaml_path=path)
    assert not vault.list_secrets()
    upsert_mcp_server(entry, yaml_path=path)
    assert oauth._load_tokens(NAME) is None and not vault.list_secrets()

def test_adding_over_a_leftover_login(vault, tmp_path):
    save()
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=tmp_path / "seed.yaml")
    assert oauth._load_tokens(NAME) is None and not vault.list_secrets()

@pytest.mark.parametrize("write", ["import", "rename", "empty", "delete"])
def test_replacing_server_list(vault, write, monkeypatch):
    shared = write in ("empty", "delete")
    monkeypatch.setattr(scope, "_enforced", shared)
    store = get_config_store()
    key = "tenant.family.mcp.servers" if shared else "mcp.servers"
    store.set(key, [{"name": NAME}])
    if shared:
        store.set("tenant.default.mcp.servers", [{"name": NAME}])
    save()
    if write == "import":
        store.import_yaml("mcp:\n  servers: []")
    elif write == "delete":
        store.delete(key)
    else:
        store.set(key, [] if shared else [{"name": "renamed"}])
    assert (oauth._load_tokens(NAME) is not None) == shared

@pytest.mark.parametrize("away", [False, True])
def test_failed_cleanup_warns(vault, tmp_path, monkeypatch, away):
    path = tmp_path / "seed.yaml"
    monkeypatch.setattr(settings_mcp, "_agent_yaml_path", lambda: path)
    monkeypatch.setattr(settings_mcp, "_agent_config_raw", lambda: {})
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
    save()
    with monkeypatch.context() as broken:  # the look for other lists fails: the list is saved all the same
        broken.setattr(type(get_config_store()), "get_all", lambda self: 1 / 0)
        get_config_store().set("mcp.servers", [{"name": NAME, "url": URL}])
    monkeypatch.setattr(vault, "delete", lambda *args, **kwargs: False)
    if away:
        monkeypatch.setattr(module, "get_vault", lambda: None)
    answer = settings_mcp.MCPSettingsService(get_config_store()).delete_mcp_server(NAME)
    assert answer == {"status": "ok", "warning": "oauth_clear_failed"}
    assert oauth._load_tokens(NAME) is None
    if away:
        with pytest.raises(ValueError):
            upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
