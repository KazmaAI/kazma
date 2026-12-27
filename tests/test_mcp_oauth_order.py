"""A late MCP response cannot undo a person's choice."""
from __future__ import annotations

import asyncio
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.config_store import get_config_store
from kazma_core.mcp import oauth
from kazma_core.spaces import scope
from kazma_core.tenant_context import tenant_scope

from tests.test_mcp_secrets import vault  # noqa: F401

URL = "https://notes.invalid/mcp"
NAME = "order-test"

def save(token="old", url=URL, **extra):
    oauth._save_tokens(NAME, url, token, dict(access_token=token, **extra))

@pytest.mark.parametrize("action", ["replace", "clear", "different", "join", "cancel", "full", "changed", "account"])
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
        elif action in ("join", "cancel", "changed", "account"):
            if action in ("changed", "account"):
                await asyncio.to_thread(save, "other", URL + "/b" if action == "changed" else URL, refresh_token="b", expires_in=-1)
            joined, wrap = asyncio.Event(), asyncio.wrap_future
            monkeypatch.setattr(asyncio, "wrap_future", lambda f: joined.set() or wrap(f))
            second = group.create_task(read(resource_url=URL + "/b" if action == "changed" else URL))
            await asyncio.wait_for(joined.wait(), 5)
            if action == "cancel":
                first.cancel()
        if action in ("full", "changed", "account"):
            monkeypatch.setattr(await asyncio.to_thread(get_config_store), "atomic_update", Mock(side_effect=OSError))
        elif action in ("replace", "different"):
            await asyncio.to_thread(save, "latest", URL if action == "replace" else URL + "/other")
        release.set()
    expected = dict(replace="latest", join="renewed", cancel="renewed", full="renewed").get(action)
    assert (second if action == "cancel" else first).result() == expected
    assert action not in ("join", "changed", "account") or second.result() == expected
    assert action in ("full", "account") or await read() == expected
    server.assert_awaited_once()

@pytest.mark.parametrize("spaces", [False, True])
@pytest.mark.parametrize("rotate", [False, True])
async def test_restart(vault, monkeypatch, spaces, rotate):
    monkeypatch.setattr(scope, "_enforced", spaces)
    with scope.bind_scope("default", "owner"), tenant_scope("default"):
        await asyncio.to_thread(save, refresh_token="once", expires_in=-1)
    server = AsyncMock(return_value=dict(access_token="new", refresh_token="next" if rotate else "once"))
    monkeypatch.setattr(oauth, "_refresh", server)
    with tenant_scope(None):
        answers = [await oauth.get_valid_token(NAME) for _ in range(3)]
    assert answers == ["new"] * 3
    with scope.bind_scope("default", "owner"), tenant_scope("default"):
        assert await asyncio.to_thread(oauth.clear_oauth, NAME)
    assert not await asyncio.to_thread(vault.describe_secret, "cfg:" + oauth._config_key(NAME))
    server.assert_awaited_once()

@pytest.mark.parametrize("when", ["clear", "opening", "exchange", "cancel", "log"])
async def test_clear_ends_browser_login(vault, monkeypatch, when, caplog):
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
    if when == "clear":
        await thread(oauth.clear_oauth, NAME)
        assert NAME not in oauth._pending
    pending.code = None if when == "log" else "late-code"
    pending.done.set()
    await asyncio.wait_for(pending.finished.wait(), 5)
    assert not pending.stored and await oauth.get_valid_token(NAME) is None
    if when == "log":
        assert "did not carry an authorization code" in caplog.text

def test_refused_deletion(vault, monkeypatch):
    save()
    monkeypatch.setattr(get_config_store(), "delete", lambda key: False)
    assert not oauth.clear_oauth(NAME) and oauth.oauth_status(NAME) == "authenticated"

@pytest.mark.parametrize("closed", [False, True])
async def test_lost_renewal_task(vault, monkeypatch, closed):
    await asyncio.to_thread(save, refresh_token="once", expires_in=-1)
    spawn = oauth.spawn_background
    def stop(coro, **kw):
        if closed:
            coro.close()
            loop = asyncio.new_event_loop()
            loop.close()
            return loop.create_future()
        task = spawn(coro, **kw)
        task.cancel()
        return task
    monkeypatch.setattr(oauth, "_renewals", {})
    monkeypatch.setattr(oauth, "spawn_background", stop)
    assert await asyncio.wait_for(oauth.get_valid_token(NAME), 2) is None
    assert not oauth._renewals
