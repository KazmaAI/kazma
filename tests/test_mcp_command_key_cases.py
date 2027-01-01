"""A key on an MCP server's command line: the first start, imports, folders, words and outages."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from kazma_core.mcp import command_key, secrets
from kazma_core.mcp.manager import AsyncMCPManager, MCPBridgeError
from kazma_ui.mcp_ui import _probe_server

from tests.test_mcp_server_edit import ARG, FAKE, TWO_KEYS, machine, vault  # noqa: F401

KEY = "mcp.command_key_yes"


@pytest.fixture(autouse=True)
def nothing_is_allowed(machine):  # noqa: F811
    machine[0].set(KEY, {})


def test_first_start_and_later_yaml(machine, tmp_path):
    from kazma_core.mcp_servers_store import list_mcp_servers

    store, _ = machine
    store.delete(KEY)
    path = tmp_path / "kazma.yaml"

    def servers():
        return list_mcp_servers(yaml_path=path, rows=store.mcp_rows())

    for name in ("old", "later"):
        path.write_text(json.dumps({"mcp": {"servers": [dict(ARG, name=name)]}}))
        command_key.initialize(store, servers)
    assert command_key.checked_command("old", ARG)[1:] == ["--key", FAKE]
    with pytest.raises(command_key.CommandKeyRequired):
        command_key.checked_command("later", ARG)


@pytest.mark.parametrize("source", ["settings_rows.json", "config.yaml", "restore"])
def test_new_servers_ask_once(machine, tmp_path, source):
    from kazma_core.migration import importer
    from kazma_core.settings_restore import restore

    store, _ = machine
    fp = command_key._stored_shape(ARG)
    data = {"mcp": {"servers": [ARG], "command_key_yes": {"a": fp}}}
    if source == "restore":
        assert restore(json.dumps(data), store)["restored"] == 1
    else:
        store.delete(KEY)
        rows = [{"key": "mcp." + k, "value": v} for k, v in data["mcp"].items()]
        (tmp_path / source).write_text(json.dumps(data if source == "config.yaml" else rows))
        importer._restore_settings(tmp_path, SimpleNamespace(has_file=lambda _: False), importer.ImportReport(), print)
    assert store.get("mcp.servers") and store.get(KEY) == {}
    with pytest.raises(command_key.CommandKeyRequired):
        command_key.checked_command("a", ARG)
    assert command_key.approve("a", fp, lambda: [ARG])
    assert command_key.checked_command("a", dict(ARG, auth=dict(ARG["auth"], value="rotated")))[2] == "rotated"
    for changed in (dict(ARG, command=["other"]), dict(ARG, auth=dict(ARG["auth"], name="--other"))):
        with pytest.raises(command_key.CommandKeyRequired):
            command_key.checked_command("a", changed)


async def test_folder_copy_and_reconnect(machine, tmp_path, monkeypatch):
    from kazma_core.mcp.reconnect import MCPReconnector

    store, calls = machine
    server = dict(ARG, command=["runner", "${KAZMA_ACTIVE_WORKSPACE}"])
    await asyncio.to_thread(store.set, "mcp.servers", json.dumps([server]))
    manager = AsyncMCPManager()
    manager._server_templates["a"] = server
    with pytest.raises(command_key.CommandKeyRequired) as blocked:
        await manager._get_or_spawn_scoped("a", tmp_path)
    assert not calls
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *args, **kwargs: None)
    await manager.connect_from_config([dict(server, _resolved_workspace=str(tmp_path))])
    rec = MCPReconnector(manager, lambda: [server])
    rec._owed = set()
    await rec.sweep_once()
    assert not rec.snapshot() and not calls and FAKE not in str(manager.connection_errors)
    assert await asyncio.to_thread(command_key.approve, "a", blocked.value.fingerprint, lambda: [server])
    await manager._get_or_spawn_scoped("a", tmp_path)
    assert len(calls) == 1
    server.update(command=["runner"], auth={})
    await rec.sweep_once()
    assert len(calls) == 2


def test_concurrent_import_wins_over_boot(machine):
    store, _ = machine
    store.delete(KEY)

    def during_boot():
        command_key.initialize(store)
        return [ARG]

    command_key.initialize(store, during_boot)
    assert store.get(KEY) == {}


def test_record_and_words(machine, monkeypatch):
    from kazma_core.settings_scope import install_writer_refusal
    from kazma_core.settings_validation import SettingRejected, validate_setting
    from kazma_ui.i18n import t

    assert install_writer_refusal(KEY) and install_writer_refusal(KEY + ".a")
    with pytest.raises(SettingRejected):
        validate_setting(KEY, {"a": True})
    for lang, words in (("ar", "متغيرات البيئة"), ("en", "Environment Variables")):
        assert words in t("settings.mcp_key_warning", lang)
        for key in ("settings.mcp_change", "settings.mcp_anyway", "settings.mcp_key_wait"):
            assert t(key, lang) != key

    def away(_):
        raise RuntimeError()

    monkeypatch.setattr(machine[0], "snapshot", away)
    with pytest.raises(command_key.RefusedBeforeEffect) as error:
        command_key.checked_command("a", ARG)
    assert str(error.value) == command_key.unavailable()


@pytest.mark.parametrize("command", [
    ["docker", "run", "-e", "API_KEY=" + FAKE, "image"], ["docker", "run", "--env=API_KEY=" + FAKE, "image"],
    ["env", "API_KEY=" + FAKE, "pkg"], ["cmd", "/c", f"set API_KEY={FAKE}&& pkg"],
    ["pkg", "--header", "X-Api-Key: " + FAKE], ["pkg", "--config", json.dumps({"braveApiKey": FAKE})],
], ids=["docker -e", "docker --env=", "env", "cmd set", "header", "json"])
def test_a_key_inside_an_argument(machine, command):
    server = {"name": "a", "command": command}
    with pytest.raises(command_key.CommandKeyRequired) as error:
        command_key.checked_command("a", server)
    assert command_key.approve("a", error.value.fingerprint, lambda: [server])
    assert command_key.checked_command("a", server) == command
    command_key.checked_command("a", dict(server, command=[a.replace(FAKE, "made-up-789") for a in command]))
    with pytest.raises(command_key.CommandKeyRequired):
        command_key.checked_command("a", dict(server, command=[*command, "--other"]))


def test_the_yes_covers_the_program_beside_the_key(machine):
    def server(line, key="a1B2"):
        return {"name": "a", "command": ["sh", "-c", line + " --use ghp_" + key * 9]}

    fp = command_key._stored_shape(server("first"))
    assert command_key.approve("a", fp, lambda: [server("first")])
    command_key.checked_command("a", server("first", "c3D4"))
    with pytest.raises(command_key.CommandKeyRequired):
        command_key.checked_command("a", server("second"))


def test_a_command_without_a_key_never_asks(machine, monkeypatch):
    from pathlib import Path

    import yaml

    monkeypatch.setattr(command_key, "_record", lambda _: pytest.fail("asked for permission"))
    shipped = yaml.safe_load(Path("kazma-skills/kazma_skills/certified_servers.yaml").read_text(encoding="utf-8"))
    commands = [row["command"] for row in shipped["servers"].values() if row.get("command")]
    commands += [["docker", "run", "-e", "GITHUB_PERSONAL_ACCESS_TOKEN", "-e", "LOG_LEVEL=debug", "image"],
                 ["pkg", "--max-tokens=500", "--port=8080", "--config", '{"path": "/data", "keyword": "cats"}']]
    assert len(commands) > 5
    for command in commands:
        assert command_key.checked_command("a", {"command": command}) == command


def test_first_start_while_the_vault_is_away(machine, vault, monkeypatch):
    store, _ = machine
    store.delete(KEY)
    stored = secrets.externalize(TWO_KEYS)
    with monkeypatch.context() as away:
        away.setattr(secrets, "_vault", lambda: None)
        command_key.initialize(store, lambda: [stored])
    assert command_key.checked_command("a", secrets.resolve(stored)) == TWO_KEYS["command"]


def test_the_yes_where_sign_in_is_switched_off(machine, monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_ui.mcp_ui import create_mcp_router

    agent = SimpleNamespace(stored_mcp_servers=lambda: [ARG], start_mcp_server=AsyncMock(return_value={"status": "ok"}))
    app = FastAPI()
    app.include_router(create_mcp_router(agent, None))
    for secret, code in (("s" * 64, 403), ("", 200)):
        monkeypatch.setenv("KAZMA_SECRET", secret)
        answer = TestClient(app).post("/api/mcp/servers/a/start", json={"command_key": command_key._stored_shape(ARG)})
        assert answer.status_code == code


async def test_the_start_of_kazma_and_what_a_waiting_server_shows(machine, tmp_path, monkeypatch):
    from kazma_core.agent_runner import KazmaAgent
    from kazma_core.mcp.manager import UnifiedToolExecutor

    store, calls = machine
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *args, **kwargs: None)
    agent = KazmaAgent.__new__(KazmaAgent)
    agent.config = SimpleNamespace(raw={}, config_path=tmp_path / "kazma.yaml")
    agent.tools = UnifiedToolExecutor()
    old = dict(ARG, name="old", command=["runner", "--token=" + FAKE])
    await asyncio.to_thread(store.set, "mcp.servers", json.dumps([old]))
    await asyncio.to_thread(store.delete, KEY)
    await agent.connect_mcp_servers()
    assert calls[0][0] == ["--key", FAKE, "--token=" + FAKE]

    await asyncio.to_thread(store.set, "mcp.servers", json.dumps([old, dict(old, name="later")]))
    answer = await agent.start_mcp_server("later")
    row = next(row for row in await asyncio.to_thread(agent.get_mcp_servers) if row["name"] == "later")
    assert answer["command_key"] == row["command_key"] == command_key._stored_shape(old)
    assert row["template"] == ["runner", "--token=****"] and row["auth"]["value"] == "****"
    assert len(calls) == 1 and FAKE not in str(answer) + str(row)


async def test_nothing_is_written_while_the_settings_are_away(machine, monkeypatch):
    from kazma_core.agent_runner import KazmaAgent

    store, _ = machine
    await asyncio.to_thread(store.delete, KEY)
    agent = KazmaAgent.__new__(KazmaAgent)
    agent.tools = SimpleNamespace()
    agent.stored_mcp_servers = lambda: (_ for _ in ()).throw(RuntimeError("away"))
    agent.get_mcp_servers_config = list
    agent._move_mcp_secrets_to_vault = lambda: pytest.fail("a key was moved before the servers were recorded")
    assert await agent.connect_mcp_servers() == 0
    assert await asyncio.to_thread(command_key._record, store) is None


@pytest.mark.parametrize("odd", [{"name": "b", "command": ["runner"], "auth": "none"}, {"name": "b", "command": 5},
                                 {"command": ["runner"]}], ids=["auth is a word", "command is a number", "no name"])
async def test_an_entry_kazma_cannot_start_stops_no_other(machine, tmp_path, monkeypatch, odd):
    from kazma_core.agent_runner import KazmaAgent
    from kazma_core.mcp.manager import UnifiedToolExecutor

    store, calls = machine
    await asyncio.to_thread(store.delete, KEY)
    listed = json.dumps([odd, dict(ARG, name=365)])
    monkeypatch.setattr(store, "mcp_rows", lambda: {"mcp.servers": listed})
    monkeypatch.setattr("kazma_core.mcp_servers_store._cs_read", {"mcp.servers": listed}.get)
    monkeypatch.setattr("kazma_core.observability.ops_alerts.alert", lambda *args, **kwargs: None)
    agent = KazmaAgent.__new__(KazmaAgent)
    agent.config, agent.tools = SimpleNamespace(raw={}, config_path=tmp_path / "kazma.yaml"), UnifiedToolExecutor()
    await agent.connect_mcp_servers()
    assert [args for args, _ in calls] == [["--key", FAKE]]
    assert await asyncio.to_thread(store.get, KEY) == {"365": command_key._stored_shape(ARG)}


@pytest.mark.parametrize("written", [None, {}], ids=["never written", "written"])
def test_kazma_yaml_and_an_import_give_no_yes(machine, written):
    store, _ = machine
    if written is None:
        store.delete(KEY)
    for text in (json.dumps({"mcp": {"command_key_yes": {"a": "a" * 64}}}), "mcp.command_key_yes.a: " + "a" * 64):
        store._yaml_path.write_text(text, encoding="utf-8")
        store.reconcile_from_yaml()
        store.import_yaml(text)
        assert command_key._record(store) == written


async def test_what_is_said_away_from_the_page(machine, tmp_path, monkeypatch):
    store, _ = machine
    server = dict(ARG, command=["runner", "${KAZMA_ACTIVE_WORKSPACE}"])
    manager = AsyncMCPManager()
    manager._server_templates["a"] = server
    monkeypatch.setattr("kazma_core.ide.workspace_scope.resolve_workspace_root", lambda: tmp_path)
    _, refused = await manager._route_workspace_scope("a", SimpleNamespace(workspace_root=tmp_path / "other"))
    assert refused["refused"] and FAKE not in refused["content"]

    async def broken(command, **_):
        raise OSError("cannot run " + " ".join(command))

    monkeypatch.setattr("kazma_core.security.process_budget.start_process_async", broken)
    assert await asyncio.to_thread(command_key.approve, "a", command_key._stored_shape(ARG), lambda: [ARG])
    with pytest.raises(MCPBridgeError, match="cannot run") as failed:
        await manager.connect_from_config([ARG], quiet=True, raise_on_error=True)
    assert FAKE not in str(failed.value)

    monkeypatch.setattr(store, "snapshot", lambda _: SimpleNamespace(stored=lambda _: {"a": True}))
    assert await _probe_server(ARG, "a") == {"success": False, "error": command_key.unavailable()}
