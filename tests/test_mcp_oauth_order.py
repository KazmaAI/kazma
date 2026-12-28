"""A late MCP response cannot undo a person's choice."""
from __future__ import annotations

import asyncio
import json
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import settings_mcp
from kazma_core.config_store import get_config_store
from kazma_core.mcp_servers_store import delete_mcp_server, upsert_mcp_server
from kazma_core.mcp import oauth
from kazma_core.spaces import scope
from kazma_core.tenant_context import tenant_scope

from tests.test_mcp_secrets import vault  # noqa: F401

URL = "https://notes.invalid/mcp"
NAME = "order-test"

def save(token="old", url=URL, **extra):
    oauth._save_tokens(NAME, url, token, dict(access_token=token, **extra))

@pytest.mark.parametrize("action", ["remove", "replace", "clear", "different", "join", "cancel", "full", "changed", "account"])
async def test_late_renewal(action, vault, monkeypatch, tmp_path):
    path = tmp_path / "seed.yaml"
    if action == "remove":
        await asyncio.to_thread(upsert_mcp_server, {"name": NAME, "url": URL}, yaml_path=path)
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
        if action == "remove":
            await asyncio.to_thread(delete_mcp_server, NAME, yaml_path=path)
        elif action == "clear":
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


def _old_row(store, key, value):
    with store._lock, store._get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES (?,?,0)", (key, value if key.endswith('.display') else json.dumps(value)))


@pytest.mark.parametrize("other", ["case", "broken", "marker", "unrelated", "lookup"])
def test_removal_reads_only_valid_lists(vault, tmp_path, monkeypatch, other):
    from kazma_core import mcp_servers_store as servers
    store = get_config_store()
    path = tmp_path / "seed.yaml"
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
    save()
    if other == "lookup":
        monkeypatch.setattr(type(store), "mcp_rows", Mock(side_effect=RuntimeError("unavailable")))
    else:
        key = {"marker": "mcp.removed_servers", "unrelated": "display"}.get(other, "mcp.servers")
        value = [{"name": NAME.upper()}] if other == "case" else [None]
        _old_row(store, "tenant.family." + key, "[" if other == "unrelated" else value)
    monkeypatch.setattr(settings_mcp, "_agent_yaml_path", lambda: path)
    monkeypatch.setattr(settings_mcp, "_agent_config_raw", lambda: {})
    result = settings_mcp.MCPSettingsService(store).delete_mcp_server(NAME)
    assert not servers.list_mcp_servers(yaml_path=path)
    assert (oauth._load_tokens(NAME) is None) == (other == "unrelated")
    if other in ("broken", "marker", "lookup"):
        assert result == {"status": "ok", "warning": "oauth_clear_failed"}
        with pytest.raises(ValueError):
            upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
    else:
        assert result == {"status": "ok"}

@pytest.mark.parametrize("last", ["page", "marker", "erase", "shared"])
def test_seed_in_two_spaces(vault, tmp_path, monkeypatch, last):
    from kazma_core.spaces.identity import REGISTRY_KEY
    store = get_config_store()
    path = tmp_path / "seed.yaml"
    path.write_text(f"mcp:\n  servers:\n    - name: {NAME}\n      url: {URL}\n", encoding="utf-8")
    store.set(REGISTRY_KEY, {"spaces": {"family": {}}})
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setattr("kazma_core.tenant_isolation.multi_user_or_production", lambda: True)
    save()
    monkeypatch.setattr(store, "_yaml_path", path)
    with tenant_scope("default"):
        assert delete_mcp_server(NAME, yaml_path=path)
    assert oauth._load_tokens(NAME)
    with tenant_scope("family"):
        if last == "page":
            assert delete_mcp_server(NAME, yaml_path=path)
        elif last == "marker":
            store.set("tenant.family.mcp.removed_servers", [NAME])
        else:
            spaces = {"family": {"erasing_at": 1}, **({"other": {}} if last == "shared" else {})}
            from kazma_core.spaces.space_data import _erase_settings
            store.atomic_update(REGISTRY_KEY, lambda _: {"spaces": spaces})
            _erase_settings("family", [])
    assert bool(oauth._load_tokens(NAME)) == (last == "shared")


def test_undo_and_erasing_a_space(vault):
    from kazma_core import settings_restore as restore
    from kazma_core.spaces.space_data import _erase_settings

    store = get_config_store()
    store.set("mcp.servers", [{"name": NAME}], "mcp")
    backup = restore.backup_text(store)
    store.delete("mcp.servers")
    restore.restore(backup, store)
    assert store.get("mcp.servers")
    save()
    restore.undo(store)
    assert not oauth._load_tokens(NAME)
    store.set("tenant.family.mcp.servers", [{"name": NAME}], "mcp")
    save()
    assert _erase_settings("family", []) and not oauth._load_tokens(NAME)


def test_import_does_not_clear_another_installation(vault, tmp_path):
    from kazma_core.config_store import ConfigStore

    save()
    other = ConfigStore(db_path=str(tmp_path / "other.db"), yaml_path=str(tmp_path / "other.yaml"))
    try:
        other.set("mcp.servers", [{"name": NAME}])
        other.import_yaml("mcp:\n  servers: []")
        assert oauth._load_tokens(NAME) and vault.list_secrets()
    finally:
        other.close()


@pytest.mark.parametrize("damage", ["json", "shape", "entry", "marker", "sql"])
def test_invalid_inventory_keeps_all_logins(vault, tmp_path, monkeypatch, damage):
    from kazma_core.mcp_servers_store import forget_unused_logins

    store = get_config_store()
    store.set("mcp.servers", [{"name": "unrelated"}])
    key = "tenant.b.mcp." + ("removed_servers" if damage == "marker" else "servers")
    _old_row(store, key, {"json": "[", "shape": {}, "entry": [{"name": ""}], "marker": [2]}.get(damage, []))
    save()
    if damage == "sql":
        monkeypatch.setattr(type(store), "mcp_rows", Mock(side_effect=OSError("offline")))
    assert not forget_unused_logins({NAME}, yaml_path=tmp_path / "none")
    assert oauth._load_tokens(NAME)


@pytest.mark.parametrize("failure", ["refused", "offline", "vault"])
def test_cleanup_failure_is_final(vault, tmp_path, monkeypatch, failure):
    from kazma_core.security import vault as module

    path = tmp_path / "seed.yaml"
    monkeypatch.setattr(settings_mcp, "_agent_yaml_path", lambda: path)
    monkeypatch.setattr(settings_mcp, "_agent_config_raw", lambda: {})
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
    save()
    if failure == "refused":
        clear = Mock(return_value=False)
        monkeypatch.setattr(oauth, "clear_oauth", clear)
    else:
        monkeypatch.setattr(vault, "delete", lambda *args, **kwargs: False)
        if failure == "offline":
            monkeypatch.setattr(module, "get_vault", lambda: None)
    answer = settings_mcp.MCPSettingsService(get_config_store()).delete_mcp_server(NAME)
    assert answer == {"status": "ok", "warning": "oauth_clear_failed"}
    if failure == "refused":
        clear.assert_called_once()
        assert oauth._load_tokens(NAME)
    with pytest.raises(ValueError):
        upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
    with pytest.raises(ValueError):
        get_config_store().import_yaml(f"mcp:\n  servers:\n  - name: {NAME}")
    assert get_config_store().get("mcp.servers") == "[]"


def test_read_failure_precedes_the_list_write(vault, tmp_path, monkeypatch):
    path = tmp_path / "seed.yaml"
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=path)
    save()
    _old_row(get_config_store(), "mcp.servers", [{"name": NAME}, None])
    with pytest.raises(ValueError):
        get_config_store().import_yaml("mcp:\n  servers: []")
    assert not delete_mcp_server(NAME, yaml_path=path)
    assert oauth._load_tokens(NAME)


def test_postgres_reads_only_server_keys(monkeypatch, tmp_path):
    from kazma_core.mcp_servers_store import forget_unused_logins

    store = get_config_store()
    pool = Mock()
    pool.execute.return_value = [{"key": "tenant.b.mcp.servers", "value": '[{"name":"ORDER-TEST"}]'},
                                 {"key": "tenant.b.random", "value": "bad"}]
    monkeypatch.setattr(store, "_use_postgres", lambda: True)
    monkeypatch.setattr(store, "_pg_pool", lambda: pool)
    clear = Mock()
    monkeypatch.setattr(oauth, "clear_oauth", clear)
    assert forget_unused_logins({NAME}, store, yaml_path=tmp_path / "absent")
    assert "WHERE" in pool.execute.call_args.args[0]
    clear.assert_not_called()
    pool.execute.side_effect = OSError("gone")
    assert not forget_unused_logins({NAME}, store, yaml_path=tmp_path / "absent")
    clear.assert_not_called()
