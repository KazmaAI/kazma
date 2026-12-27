"""A late MCP response cannot undo a person's choice."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from kazma_core.mcp import oauth
from kazma_core.mcp_servers_store import delete_mcp_server, upsert_mcp_server

URL = "https://notes.invalid/mcp"
NAME = "order-test"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    from kazma_core.security import vault as module

    monkeypatch.setenv("KAZMA_VAULT_KEY", "k" * 64)
    instance = module.SecretVault(db_path=str(tmp_path / "vault.db"))
    monkeypatch.setattr(module, "get_vault", lambda: instance)
    yield instance
    oauth.clear_oauth(NAME)
    instance.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["replace", "clear", "different", "join"])
async def test_late_renewal(action, vault, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    async def renew(record):
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        return {"access_token": "renewed", "expires_in": 3600}

    server = AsyncMock(side_effect=renew)
    monkeypatch.setattr(oauth, "_refresh", server)
    await asyncio.to_thread(oauth._save_tokens, NAME, URL, "first",
                            {"access_token": "old", "refresh_token": "once", "expires_in": -1})

    async def read():
        return await oauth.get_valid_token(NAME, resource_url=URL)

    async with asyncio.TaskGroup() as group:
        first = group.create_task(read())
        await asyncio.wait_for(entered.wait(), 5)
        if action == "clear":
            await asyncio.to_thread(oauth.clear_oauth, NAME)
        elif action == "join":
            second = group.create_task(read())
        else:
            address = URL if action == "replace" else URL + "/other"
            await asyncio.to_thread(oauth._save_tokens, NAME, address, "other", {"access_token": "latest"})
        release.set()
    expected = {"replace": "latest", "join": "renewed"}.get(action)
    assert first.result() == expected
    assert await read() == expected
    if action == "join":
        assert second.result() == expected
    server.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("remove", [False, True])
async def test_clear_ends_browser_login(vault, monkeypatch, tmp_path, remove):
    async def listen(pending, port):
        pending.listening.set()
        await asyncio.wait_for(pending.finished.wait(), 5)

    monkeypatch.setattr(oauth, "_run_callback_listener", listen)
    monkeypatch.setattr(oauth, "_server_place", AsyncMock())
    monkeypatch.setattr(oauth, "_register_client", AsyncMock(return_value="client"))
    monkeypatch.setattr(oauth, "discover_auth_requirements", AsyncMock(return_value={
        "registration_endpoint": URL, "authorization_endpoint": URL, "token_endpoint": URL}))
    monkeypatch.setattr(oauth, "_exchange_code", AsyncMock(return_value={"access_token": "late"}))
    path = tmp_path / "seed.yaml"
    if remove:
        await asyncio.to_thread(upsert_mcp_server, {"name": NAME, "url": URL}, yaml_path=path)
    await oauth.start_oauth_flow(NAME, URL, open_browser=False)
    pending = oauth._pending[NAME]
    if remove:
        await asyncio.to_thread(delete_mcp_server, NAME, yaml_path=path)
    else:
        await asyncio.to_thread(oauth.clear_oauth, NAME)
    assert NAME not in oauth._pending
    pending.code = "late-code"
    pending.done.set()
    await asyncio.wait_for(pending.finished.wait(), 5)
    assert not pending.stored
    assert await oauth.get_valid_token(NAME) is None


def test_remove_forgets_login(vault, tmp_path):
    path = tmp_path / "seed.yaml"
    entry = {"name": NAME, "url": URL, "transport": "streamable_http"}
    upsert_mcp_server(entry, yaml_path=path)
    oauth._save_tokens(NAME, URL, "first", {"access_token": "old"})
    assert oauth._load_tokens(NAME)
    assert vault.list_secrets()
    delete_mcp_server(NAME, yaml_path=path)
    upsert_mcp_server(entry, yaml_path=path)
    assert oauth._load_tokens(NAME) is None
    assert not vault.list_secrets()


@pytest.mark.parametrize("write", ["import", "rename"])
def test_replacing_server_list(vault, write):
    from kazma_core.config_store import get_config_store

    store = get_config_store()
    store.set("mcp.servers", [{"name": NAME}])
    oauth._save_tokens(NAME, URL, "client", {"access_token": "old"})
    if write == "import":
        store.import_yaml("mcp:\n  servers: []")
    else:
        store.set("mcp.servers", [{"name": "renamed"}])
    assert oauth._load_tokens(NAME) is None


def test_failed_cleanup_warns(vault, tmp_path, monkeypatch):
    from kazma_core import settings_mcp
    from kazma_core.config_store import get_config_store

    path = tmp_path / "seed.yaml"
    monkeypatch.setattr(settings_mcp, "_agent_yaml_path", lambda: path)
    monkeypatch.setattr(settings_mcp, "_agent_config_raw", lambda: {})
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
    oauth._save_tokens(NAME, URL, "client", {"access_token": "old"})
    monkeypatch.setattr(vault, "delete", lambda *args, **kwargs: False)
    service = settings_mcp.MCPSettingsService(get_config_store())
    assert service.delete_mcp_server(NAME) == {"status": "ok", "warning": "oauth_clear_failed"}
    assert oauth._load_tokens(NAME) is None


def test_adding_over_a_leftover_login(vault, tmp_path):
    oauth._save_tokens(NAME, URL, "first", {"access_token": "old"})
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=tmp_path / "seed.yaml")
    assert oauth._load_tokens(NAME) is None
    assert not vault.list_secrets()
