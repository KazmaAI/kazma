"""A late MCP response cannot undo a person's choice."""
from __future__ import annotations

import asyncio
import json
from contextlib import closing
from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from kazma_core import settings_mcp, settings_restore as restore
from kazma_core.config_store import ConfigStore, get_config_store
from kazma_core.mcp_servers_store import delete_mcp_server, forget_unused_logins, upsert_mcp_server
from kazma_core.mcp import oauth
from kazma_core.spaces import identity, scope, space_data
from kazma_core.tenant_context import tenant_scope

from tests.test_mcp_secrets import vault  # noqa: F401
from tests.test_space_export_erase import A, world  # noqa: F401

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

@pytest.fixture
def store(tmp_path, monkeypatch):
    cs = get_config_store()
    monkeypatch.setattr(cs, "_yaml_path", tmp_path / "seed.yaml")
    monkeypatch.setattr(settings_mcp, "_agent_yaml_path", lambda: cs._yaml_path)
    monkeypatch.setattr(settings_mcp, "_agent_config_raw", lambda: {})
    return cs

def test_remove_forgets_login(vault, store):
    entry = {"name": NAME, "url": URL, "transport": "streamable_http"}
    upsert_mcp_server(entry, yaml_path=store._yaml_path)
    save()
    assert oauth._load_tokens(NAME) and vault.list_secrets()
    delete_mcp_server(NAME, yaml_path=store._yaml_path)
    assert not vault.list_secrets()
    upsert_mcp_server(entry, yaml_path=store._yaml_path)
    assert oauth._load_tokens(NAME) is None and not vault.list_secrets()

def test_adding_over_a_leftover_login(vault, store):
    save()
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=store._yaml_path)
    assert oauth._load_tokens(NAME) is None and not vault.list_secrets()

@pytest.mark.parametrize("write", ["import", "rename", "empty", "delete"])
def test_replacing_server_list(vault, store, write, monkeypatch):
    shared = write in ("empty", "delete")
    monkeypatch.setattr(scope, "_enforced", shared)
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

def _old_row(store, key, value, raw=False):
    with store._lock, store._get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES (?,?,0)", (key, value if raw else json.dumps(value)))

@pytest.mark.parametrize("case", ["space", "owner", "json", "yaml", "empty"])
def test_erase_mcp(world, case, caplog):
    store = get_config_store()
    key = f"tenant.{A}.mcp.servers"
    store.set(key, [{"name": NAME}])
    save()
    assert oauth._load_tokens(NAME)
    if case in ("yaml", "empty"):
        store._yaml_path.write_text("[" if case == "yaml" else "mcp:\n  servers:", encoding="utf-8")
    else:
        _old_row(store, "mcp.servers" if case == "owner" else key, "[" if case == "json" else [{"command": ["npx"]}], case == "json")
    space_data.erase_space(A, by=scope.OWNER_ACCOUNT_ID)
    assert A not in identity.read_registry()["spaces"]
    assert store._stored_row(key) is None
    assert bool(oauth._load_tokens(NAME)) == ("during space erasure" in caplog.text) == (case != "empty")

@pytest.mark.parametrize("section", ["mcp:", "mcp:\n  servers:"])
@pytest.mark.parametrize("page", ["settings", "agent"])
def test_empty_yaml(vault, store, monkeypatch, section, page):
    from kazma_core.agent_runner import KazmaAgent
    store._yaml_path.write_text(section, encoding="utf-8")
    raw = yaml.safe_load(section)
    if page == "agent":
        agent = Mock(config=Mock(raw=raw), _mcp_yaml_path=lambda: store._yaml_path)
        assert KazmaAgent.get_mcp_servers_config(agent) == []
        assert KazmaAgent.add_mcp_server(agent, NAME) == {"status": "ok"}
    else:
        monkeypatch.setattr(settings_mcp, "_agent_config_raw", lambda: raw)
        assert "error" not in settings_mcp.MCPSettingsService(store).add_mcp_server({"name": NAME})
    assert delete_mcp_server(NAME, yaml_path=store._yaml_path)

def test_seed_unnamed(store):
    store._yaml_path.write_text("mcp:\n  servers: [{command: [npx]}]", encoding="utf-8")
    assert store.reconcile_from_yaml()
    with pytest.raises(ValueError, match="Invalid MCP entry"):
        store.set("mcp.servers", [])

@pytest.mark.parametrize("last", ["page", "marker", "erase", "shared"])
def test_seed_in_two_spaces(vault, store, monkeypatch, last):
    store._yaml_path.write_text(f"mcp:\n  servers:\n    - name: {NAME}\n      url: {URL}\n", encoding="utf-8")
    store.set(identity.REGISTRY_KEY, {"spaces": {"family": {}}})
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setattr("kazma_core.tenant_isolation.multi_user_or_production", lambda: True)
    save()
    with tenant_scope("default"):
        assert delete_mcp_server(NAME, yaml_path=store._yaml_path)
    assert oauth._load_tokens(NAME)
    with tenant_scope("family"):
        if last == "page":
            assert delete_mcp_server(NAME, yaml_path=store._yaml_path)
        elif last == "marker":
            store.set("tenant.family.mcp.removed_servers", [NAME])
        else:
            spaces = {"family": {"erasing_at": 1}, **({"other": {}} if last == "shared" else {})}
            store.atomic_update(identity.REGISTRY_KEY, lambda _: {"spaces": spaces})
            space_data._erase_settings("family", [])
    assert bool(oauth._load_tokens(NAME)) == (last == "shared")

def test_undo_and_erasing_a_space(vault, store):
    store.set("mcp.servers", [{"name": NAME}], "mcp")
    backup = restore.backup_text(store)
    store.delete("mcp.servers")
    restore.restore(backup, store, yes=["mcp.servers"], expect=restore.restore(backup, store, dry_run=True)["plan"]["waiting_digest"])
    assert store.get("mcp.servers")
    save()
    restore.undo(store)
    assert not oauth._load_tokens(NAME)
    store.set("tenant.family.mcp.servers", [{"name": NAME}], "mcp")
    save()
    assert space_data._erase_settings("family", []) and not oauth._load_tokens(NAME)

def test_import_does_not_clear_another_installation(vault, tmp_path):
    save()
    with closing(ConfigStore(db_path=str(tmp_path / "other.db"), yaml_path=str(tmp_path / "other.yaml"))) as other:
        other.set("mcp.servers", [{"name": NAME}])
        _old_row(other, oauth._config_key(NAME), "other")
        other.import_yaml("mcp:\n  servers: []")
        assert other._stored_row(oauth._config_key(NAME)) is None
        assert oauth._load_tokens(NAME) and vault.list_secrets()

@pytest.mark.parametrize("damage", ["json", "shape", "entry", "marker", "sql"])
def test_invalid_inventory_keeps_all_logins(vault, store, monkeypatch, damage):
    store.set("mcp.servers", [{"name": "unrelated"}])
    key = "tenant.b.mcp." + ("removed_servers" if damage == "marker" else "servers")
    _old_row(store, key, {"json": "[", "shape": {}, "entry": [{"name": ""}], "marker": [2]}.get(damage, []))
    save()
    if damage == "sql":
        monkeypatch.setattr(type(store), "mcp_rows", Mock(side_effect=OSError("offline")))
    assert not forget_unused_logins({NAME}, yaml_path=store._yaml_path)
    assert oauth._load_tokens(NAME)

@pytest.mark.parametrize("other", ["case", "broken", "marker", "unrelated", "lookup", "refused", "offline", "vault"])
def test_removal_reads_only_valid_lists(vault, store, monkeypatch, other):
    from kazma_core.security import vault as module
    add = partial(upsert_mcp_server, {"name": NAME, "url": URL}, yaml_path=store._yaml_path)
    add()
    save()
    if other == "lookup":
        monkeypatch.setattr(type(store), "mcp_rows", Mock(side_effect=RuntimeError("unavailable")))
    elif other == "refused":
        monkeypatch.setattr(oauth, "clear_oauth", Mock(return_value=False))
    elif other in ("offline", "vault"):
        monkeypatch.setattr(vault, "delete", Mock(return_value=False))
        if other == "offline":
            monkeypatch.setattr(module, "get_vault", lambda: None)
    else:
        key = {"marker": "mcp.removed_servers", "unrelated": "display"}.get(other, "mcp.servers")
        value = [{"name": NAME.upper()}] if other == "case" else [None]
        _old_row(store, "tenant.family." + key, "[" if other == "unrelated" else value, other == "unrelated")
    page = settings_mcp.MCPSettingsService(store)
    result = page.delete_mcp_server(NAME)
    assert not page.get_mcp_servers()
    if other == "refused":
        oauth.clear_oauth.assert_called_once()
        assert oauth._load_tokens(NAME)
    elif other not in ("offline", "vault"):
        assert (oauth._load_tokens(NAME) is None) == (other == "unrelated")
    if other in ("case", "unrelated"):
        assert result == {"status": "ok"}
        return
    assert result == {"status": "ok", "warning": "oauth_clear_failed"}
    with pytest.raises(ValueError):
        add()
    with pytest.raises(RuntimeError if other == "lookup" else ValueError):
        store.import_yaml(f"mcp:\n  servers:\n  - name: {NAME}")
    assert store.get("mcp.servers") == "[]"

def test_read_failure_precedes_the_list_write(vault, store):
    upsert_mcp_server({"name": NAME, "url": URL}, yaml_path=store._yaml_path)
    save()
    _old_row(store, "mcp.servers", [{"name": NAME}, None])
    with pytest.raises(ValueError):
        store.import_yaml("mcp:\n  servers: []")
    assert not delete_mcp_server(NAME, yaml_path=store._yaml_path)
    assert oauth._load_tokens(NAME)

def test_postgres_reads_only_server_keys(monkeypatch, store):
    pool = Mock()
    pool.execute.return_value = [{"key": "tenant.b.mcp.servers", "value": '[{"name":"ORDER-TEST"}]'},
                                 {"key": "tenant.b.random", "value": "bad"}]
    monkeypatch.setattr(store, "_use_postgres", lambda: True)
    monkeypatch.setattr(store, "_pg_pool", lambda: pool)
    monkeypatch.setattr(oauth, "clear_oauth", Mock())
    assert forget_unused_logins({NAME}, store)
    assert "WHERE" in pool.execute.call_args.args[0]
    oauth.clear_oauth.assert_not_called()
    pool.execute.side_effect = OSError("gone")
    assert not forget_unused_logins({NAME}, store)
    oauth.clear_oauth.assert_not_called()
