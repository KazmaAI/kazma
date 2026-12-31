"""Changing a saved local MCP server and testing its command."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from kazma_core import config_store
from kazma_core.agent_runner import KazmaAgent
from kazma_core.mcp import command_key, secrets
from kazma_core.mcp.manager import AsyncMCPManager, MCPBridgeError
from kazma_core.mcp_servers_store import list_mcp_servers, upsert_mcp_server
from kazma_core.settings_validation import SettingRejected
from kazma_ui.i18n import t
from kazma_ui.mcp_ui import _probe_server

FAKE = "made-up-456"
ARG = {"name": "a", "command": ["runner"], "auth": {"type": "arg", "name": "--key", "value": FAKE}}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    store = config_store.ConfigStore(db_path=str(tmp_path / "settings.db"), yaml_path=tmp_path / "kazma.yaml")
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    calls = []

    async def spawn(command, **kwargs):
        calls.append((command[1:], kwargs["env"]))
        raise OSError(f"cannot start {command}")

    monkeypatch.setattr("kazma_core.security.low_integrity.low_command", lambda cmd, **kw: cmd)
    monkeypatch.setattr("kazma_core.security.process_budget.start_process_async", spawn)
    yield store, calls
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cfg", [
    ARG, {"command": ["npx", "-y", "pkg", "--api-key=" + FAKE]},
    {"command": ["cmd", "/c", "pkg", "--api-key", FAKE]},
    {"command": ["runner", f"https://user:{FAKE}@example.org"]},
], ids=["arg", "npx", "cmd", "url"])
async def test_start_and_test_use_the_same_arguments(machine, cfg, caplog):
    store, calls = machine
    server = dict(cfg, name="a")
    store.set(command_key.KEY, {"a": command_key._stored_shape(server)})  # the person's yes
    with pytest.raises(MCPBridgeError, match="cannot start") as start:
        await AsyncMCPManager().connect_from_config([server], quiet=True, raise_on_error=True)
    test = await _probe_server(server, "a")
    assert len(calls) == 2 and calls[0][0] == calls[1][0] and FAKE in str(calls[0][0])
    assert FAKE not in f"{start.value} {test} {caplog.text}"


async def test_saved_arguments_and_environment(machine, monkeypatch):
    store, calls = machine
    monkeypatch.setattr("kazma_core.mcp.secrets._vault", lambda: object())
    monkeypatch.setattr("kazma_core.mcp.secrets._read_ref", lambda *_: FAKE)
    ref = dict(ARG, auth={}, command=["runner", "--api-key=vault://cfg:mcp.servers.a.command.1"])
    for server in (ref, dict(ref, command=["runner"]), dict(ARG, auth=dict(ARG["auth"], type="env", name="A_KEY"))):
        shape = command_key._stored_shape(server)
        store.set(command_key.KEY, {"a": shape} if shape else {})
        await AsyncMCPManager().connect_from_config([server], quiet=True)
        await _probe_server(server, "a")
    assert len(calls) == 6
    assert all(args == ["--api-key=" + FAKE] for args, _ in calls[:2])
    assert all(not args and env["A_KEY"] == FAKE for args, env in calls[-2:])


@pytest.fixture
def vault(monkeypatch):
    held = {}
    monkeypatch.setattr(secrets, "_vault", lambda: held)
    monkeypatch.setattr(config_store, "_store_config_secret", lambda _, name, value: held.update({name: value}))
    monkeypatch.setattr(secrets, "_read_ref", lambda ref, _: held.get(secrets._vault_name_of(ref)))
    return held


TWO_KEYS = {"name": "a", "command": ["npx", "-y", "pkg", "--api-key", "made-up-1", "--token=made-up-2"]}


@pytest.mark.parametrize("edited", [
    ["npx", "pkg", "--api-key", "****", "--token=****"],
    ["npx", "-y", "pkg", "--verbose", "--api-key", "****", "--token=****"],
    ["npx", "-y", "pkg", "--token=****", "--api-key", "****"],
    ["npx", "-y", "pkg", "--token=****"],
    ["npx", "-y", "pkg", "--api-key", "made-up-1", "--token=****"],
], ids=["one argument less", "one more", "other order", "one key less", "one typed again"])
def test_a_hidden_key_follows_its_option(vault, edited):
    stored = secrets.externalize(TWO_KEYS)
    saved = secrets.resolve(secrets.externalize({"name": "a", "command": edited}, stored))
    expected = [{"****": "made-up-1", "--token=****": "--token=made-up-2"}.get(arg, arg) for arg in edited]
    assert saved["command"] == expected

    # Saved while the vault is away, then again with it.
    vault.clear()
    stored = secrets.externalize(TWO_KEYS)
    with pytest.MonkeyPatch.context() as away:
        away.setattr(secrets, "_vault", lambda: None)
        waiting = secrets.externalize({"name": "a", "command": edited}, stored)
    assert secrets.resolve(secrets.externalize(waiting, waiting))["command"] == expected


@pytest.mark.parametrize("edited", [["pkg", "--secret", "****"], ["pkg", "--api-key", "****", "--api-key", "****"]],
                         ids=["another option", "one more key"])
def test_a_hidden_key_is_never_guessed(vault, edited):
    stored = secrets.externalize(TWO_KEYS)
    before = dict(vault)
    with pytest.raises(SettingRejected, match="Enter that key again"):
        secrets.externalize({"name": "a", "command": edited}, stored)
    vault.pop("cfg:mcp.servers.a.command.4")
    with pytest.raises(SettingRejected):
        secrets.externalize({"name": "a", "command": ["pkg", "--api-key", "****"]}, stored)
    assert vault.items() <= before.items()


def test_a_vault_that_opens_in_the_middle_of_a_save_mixes_no_keys(vault, monkeypatch):
    stored = secrets.externalize(TWO_KEYS)
    monkeypatch.setattr(secrets, "_vault", iter([None, vault]).__next__)
    edited = ["npx", "-y", "pkg", "--verbose", "--api-key", "****", "--token=****"]
    saved = secrets.externalize({"name": "a", "command": edited}, stored)
    assert secrets.resolve(saved)["command"][-3:] == ["--api-key", "made-up-1", "--token=made-up-2"]


def test_a_change_keeps_a_switched_off_server_off(machine, vault):
    store, _ = machine
    store.set("mcp.servers", json.dumps([dict(ARG, enabled=False)]))
    upsert_mcp_server({"name": "a", "command": ["other"]}, yaml_path=store._yaml_path)
    assert list_mcp_servers(yaml_path=store._yaml_path)[0]["enabled"] is False


def test_the_change_dialog_gets_the_masked_template_and_auth():
    server = dict(ARG, command=["runner", "--token=" + FAKE], trust="trusted", auth=dict(ARG["auth"], other=FAKE))
    agent = SimpleNamespace(get_mcp_servers_config=lambda: [server],
                            tools=SimpleNamespace(is_server_connected=lambda _: False))
    (row,) = KazmaAgent.get_mcp_servers(agent)
    assert row["template"] == ["runner", "--token=****"] and row["auth"]["value"] == "****"
    assert row["trust"] == "trusted" and FAKE not in str(row)


def test_change_words_in_both_languages():
    for key in ("settings.mcp_change", "settings.mcp_key_retype", "settings.mcp_remove_arg"):
        assert len({key, t(key, "ar"), t(key, "en")}) == 3


def test_a_resolved_key_stays_hidden_under_a_generic_option(vault):
    vault["cfg:mcp.servers.a.command.1"] = FAKE
    server = dict(ARG, auth={}, command=["runner", "--input=vault://cfg:mcp.servers.a.command.1"])
    resolved = secrets.resolve(server)
    assert resolved["command"] == ["runner", "--input=" + FAKE]
    assert secrets.masked(resolved)["command"] == ["runner", "--input=****"]


@pytest.fixture
def opened(machine, monkeypatch):
    """Save a server with its keys in a vault; what the change dialog gets for it, and what a start would use."""
    monkeypatch.setenv("KAZMA_VAULT_KEY", "0f" * 32)
    monkeypatch.setattr("kazma_core.security.vault._vault_init_attempted", False)
    store, _ = machine

    def save(server):
        upsert_mcp_server({"name": "a", **server}, yaml_path=store._yaml_path)
        listed = list_mcp_servers(yaml_path=store._yaml_path)
        agent = SimpleNamespace(get_mcp_servers_config=lambda: listed,
                                tools=SimpleNamespace(is_server_connected=lambda _: False))
        (row,) = KazmaAgent.get_mcp_servers(agent)
        return {"command": row["template"], "env": row["env"]}

    return save, lambda: {k: secrets.resolve(list_mcp_servers(yaml_path=store._yaml_path)[0])[k] for k in ("command", "env")}


MONGO = {"command": ["pkg", "--api-key=made-up-1", "--token=made-up-2", "mongodb://u:made-up-3@h/a", "--to=mongodb://u:made-up-4@h/b"],
         "env": {"MDB_MCP_CONNECTION_STRING": "mongodb://u:made-up-5@h/db"}}


def test_a_hidden_value_under_an_ordinary_name_stays_and_the_change_is_saved(opened):
    save, used = opened
    shown = save(MONGO)
    assert "made-up" not in str(shown)
    save({**shown, "command": ["pkg", "-v", *shown["command"][1:]]})
    assert used() == {**MONGO, "command": ["pkg", "-v", *MONGO["command"][1:]]}


@pytest.mark.parametrize("edit", [
    {"env": {"OTHER": "****"}}, {"env": {"OTHER_KEY": "****"}},
    {"command": ["pkg", "-v", "--api-key=****", "--token=****", "--more ****"]},
], ids=["renamed", "renamed to a key's name", "stars inside an argument"])
def test_a_refused_change_leaves_every_key_as_it_was(opened, edit):
    save, used = opened
    shown = save(MONGO)
    with pytest.raises(ValueError, match="Enter that key again"):
        save({**shown, **edit})
    assert used() == MONGO


def test_the_change_dialog_keeps_the_folder_a_server_follows(opened):
    follows = {"command": ["pkg", "${KAZMA_ACTIVE_WORKSPACE}"], "env": {"ROOT": "${KAZMA_ACTIVE_WORKSPACE}"}}
    assert opened[0](follows) == follows
