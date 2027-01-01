"""A settings restore joins a key held here with the address it was typed for, or its service's own, and no other."""
from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from kazma_core import settings_restore as sr
from kazma_core.mcp.manager import AsyncMCPManager
from kazma_core.mcp_servers_store import upsert_mcp_server
from kazma_core.model_registry import ModelRegistry, initialize_model_registry
from kazma_core.model_registry_store import SEEDED_PRESETS
from kazma_core.provider_endpoints import ENDPOINTS
from tests.test_key_places import store  # noqa: F401 -- a settings store with a vault
from tests.test_secret_kept_with_its_row import vault  # noqa: F401
from tests.test_settings_restore_addresses import HERE, THERE, _restore as restore_rows

_restore = partial(restore_rows, opens=None)
VARIABLES = ("DEEPSEEK_API_KEY", "WORK_API_KEY", "KAZMA_API_KEY")
ACCOUNTS = {"azure": {"base_url": "https://mine.openai.azure.com"}, "vertex_key": {"project_id": "my-project-1"},
            "cloudflare": {"base_url": ENDPOINTS["cloudflare"][0][1].format(account_id="0" * 32)}, "custom": {"base_url": HERE}}
DOCS = {"name": "docs", "transport": "streamable_http", "url": "https://docs.here.example/mcp", "headers": {"Authorization": "Bearer made-up"}}
LOCAL = {"name": "files", "command": ["node", "files.js"], "working_dir": "here", "env": {"FILES_KEY": "made-up", "MODE": "read", "API_URL": HERE}}


@pytest.fixture(autouse=True)
def no_variables(monkeypatch):
    monkeypatch.setattr("kazma_core.model_registry_store.detect_gcp_project_id", lambda: "")
    for name in (*VARIABLES, "GEMINI_API_KEY", *(f"{n.upper()}_API_KEY" for n in SEEDED_PRESETS)):
        monkeypatch.delenv(name, raising=False)


def _rows(cs, key="providers.list") -> dict:
    return {row.get("name") or row["alias"]: row for row in sr._decode(cs._stored_raw(key))[0] or []}


def _start(cs) -> None:
    cs._yaml_path = Path(__file__).resolve().parents[1] / "kazma.yaml"
    cs.reconcile_from_yaml()
    initialize_model_registry(cs)


def _lose_the_settings(cs) -> None:
    with cs._get_conn() as conn:
        conn.execute("DELETE FROM settings")
    cs._clear_cache()


def _send(row):
    transport = Mock()
    transport(**AsyncMCPManager._with_secrets(row["name"], row))
    return transport.call_args.kwargs


@pytest.mark.parametrize("started", [False, True])
def test_the_owners_file_brings_every_key_back_from_the_vault(store, started):  # noqa: F811
    _start(store)
    registry = ModelRegistry(store)
    names = SEEDED_PRESETS.union(ACCOUNTS)
    for name in names:
        registry.upsert_provider({"name": name, "api_key": f"made-up-{name}", "enabled": True, **ACCOUNTS.get(name, {})})
    for server in (DOCS, LOCAL):
        upsert_mcp_server(server)
    before, text = _rows(store), sr.backup_text(store)
    assert sr.restore(text, store)["plan"]["changed"] == []
    assert not _restore(store, {"providers.list": [{"name": "deepseek", "base_url": "", "location": "us-central1"}]})["refused"]
    assert _rows(store)["deepseek"]["base_url"] == "" and _rows(store)["deepseek"]["api_key"] == before["deepseek"]["api_key"]
    _lose_the_settings(store)
    if started:
        _start(store)
    plan = sr.restore(text, store)["plan"]
    assert (plan["refused"], plan["keys_to_reenter"]) == ({}, [])
    assert len(SEEDED_PRESETS) == 19 and _rows(store).keys() == before.keys()
    assert {r["name"]: r["api_key"] for r in store.get("providers.list") if r["name"] in names} == {n: f"made-up-{n}" for n in names}
    for n in ("docs", "files"):
        assert "made-up" in str(_send(_rows(store, "mcp.servers")[n]))


@pytest.mark.parametrize("held", ["a key", "a row", "nothing"])
@pytest.mark.parametrize("change", [
    {"base_url": THERE}, {"base_url": "https://api.deepseek.com/other"}, {"base_url": "http://api.deepseek.com"}, {"base_url": "https://api.deepseek.com:8443/v1"}, {"preset": "anthropic"},
    {"base_url": "https://api.there.example\\@api.deepseek.com/v1"}, {"secret_headers": {"Host": "there.example"}}, {"api_key": "demo", "base_url": THERE},
    {"preset": "azure", "base_url": "https://theirs.openai.azure.com"}])
def test_a_provider_is_taken_only_at_an_address_known_here(store, monkeypatch, held, change):  # noqa: F811
    row = {"name": "deepseek", "base_url": "https://api.deepseek.com/v1", "enabled": True}
    if held != "nothing":
        store.set("providers.list", [{**row, **({"api_key": "made-up-key"} if held == "a key" else {})}], category="providers")
    before = _rows(store)
    for _again in range(2):
        plan = _restore(store, {"providers.list": [{**row, "api_key": "vault://cfg:providers.list.deepseek.api_key", **change}]})
        assert list(plan["refused"]) == ["providers.list:deepseek"] and _rows(store) == before
    for name in VARIABLES:  # set after the restore
        monkeypatch.setenv(name, "made-up-variable")
    send = Mock()
    for provider in store.get("providers.list") or []:
        send(*ModelRegistry(store)._row_credentials(provider))
    expected = "made-up-key" if held == "a key" else "made-up-variable"
    assert send.call_count == len(before) and all(args == (row["base_url"], expected) for args, _ in send.call_args_list)


@pytest.mark.parametrize("name,change", [
    ("vertex_key", {"project_id": "other-project"}), ("vertex_key", {"location": "us-central1"}),
    ("cloudflare", {"base_url": ACCOUNTS["cloudflare"]["base_url"].replace("0", "1")}), ("bedrock", {"region": "eu-west-1"}),
    ("work", {"preset": "openai", "base_url": "https://api.openai.com/v1"})])
def test_service_coordinates(store, name, change):  # noqa: F811
    store.set("providers.list", [{"name": name, "api_key": "made-up", **ACCOUNTS.get(name, {"base_url": HERE} if name == "work" else {})}])
    row = _rows(store)[name]
    assert _restore(store, {"providers.list": [{**row, **change}]})["refused"] and _rows(store)[name] == row


@pytest.mark.parametrize("server,change", [
    (DOCS, {"url": "https://docs.there.example/mcp"}), (DOCS, {"url": "http://docs.here.example/mcp"}), (LOCAL, {"command": ["node", "other.js"]}),
    (LOCAL, {"args": ["other"]}), (LOCAL, {"env": {"MODE": "read", "API_URL": THERE}}), (LOCAL, {"working_dir": "//there.example/files"})])
@pytest.mark.parametrize("held", [True, False])
def test_a_server_at_another_address_has_no_key(store, server, change, held):  # noqa: F811
    upsert_mcp_server(server)
    mine = _rows(store, "mcp.servers")[server["name"]]
    if not held:
        _lose_the_settings(store)
    moved = {**mine, **change, "env": {**mine["env"], **change.get("env", {})}}
    bare = {k: {n: one for n, one in v.items() if "vault://" not in one} if isinstance(v, dict) else v for k, v in moved.items()}
    for file in (bare, moved, moved):
        plan = _restore(store, {"mcp.servers": [file]})
        assert "vault://" not in json.dumps(_rows(store, "mcp.servers"))
        assert list(plan["enter_for"]) == plan["keys_to_reenter"] and (file is bare or plan["keys_to_reenter"] != [])
        row = _rows(store, "mcp.servers")[server["name"]]  # a save of another field between: no key was typed for it
        assert "made-up" not in str(_send(row)) and row["enabled"]
        upsert_mcp_server({**row, "timeout": 9})
    _restore(store, {"mcp.servers": [{**mine, "args": []}]})
    assert "made-up" in str(_send(_rows(store, "mcp.servers")[server["name"]]))


def test_a_server_reads_no_key_of_another(store):  # noqa: F811
    upsert_mcp_server(DOCS)
    other = {"name": "other", "transport": "streamable_http", "url": DOCS["url"], "headers": {"Authorization": "vault://cfg:mcp.servers.docs.headers.Authorization"}}
    store.set("mcp.servers", [*_rows(store, "mcp.servers").values(), {**other, "headers": {}}], category="mcp")
    assert _restore(store, {"mcp.servers": [other]})["keys_to_reenter"] == ["mcp.servers:other.headers.Authorization"]
    assert _send(_rows(store, "mcp.servers")["other"])["headers"] == {}
