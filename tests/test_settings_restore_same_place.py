"""A settings restore joins a key held here with the address it was typed for, or its service's own, and no other."""
from __future__ import annotations

import json
import sqlite3
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from kazma_core import settings_restore as sr
from tests._restore_all import restore
from kazma_core.mcp.manager import AsyncMCPManager
from kazma_core.mcp_servers_store import upsert_mcp_server
from kazma_core.model_registry import ModelRegistry, initialize_model_registry
from kazma_core.model_registry_store import SEEDED_PRESETS
from kazma_core.provider_endpoints import ENDPOINTS
from kazma_core.providers import get_base_url
from kazma_core.voice.stt_keys import save_choice, saved_key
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
    users, token = "connectors.telegram.allowed_users", "connectors.telegram.token"
    store.set(users, "42")
    store.set(token, "made-up")
    before, text = _rows(store), sr.backup_text(store)
    own = sr.restore(text, store)["plan"]
    assert own["changed"] == own["waiting"] == [] and not own["refused"]
    assert not _restore(store, {"providers.list": [{"name": "deepseek", "base_url": "", "location": "us-central1"}]})["refused"]
    assert _rows(store)["deepseek"]["base_url"] == "" and _rows(store)["deepseek"]["api_key"] == before["deepseek"]["api_key"]
    _lose_the_settings(store)
    if started:
        _start(store)
    plan = restore(text, store)["plan"]
    assert (plan["refused"], plan["keys_to_reenter"]) == ({}, [])
    assert plan["left_out"] == {users: ["42"]} and not store.get(users) and store.get(token) == "made-up"
    assert len(SEEDED_PRESETS) == 19 and _rows(store).keys() == before.keys()
    assert {r["name"]: r["api_key"] for r in store.get("providers.list") if r["name"] in names} == {n: f"made-up-{n}" for n in names}
    for n in ("docs", "files"):
        assert "made-up" in str(_send(_rows(store, "mcp.servers")[n]))
    _lose_the_settings(store)
    with store.vault._conn as conn:
        conn.execute("DELETE FROM secrets")
        conn.execute("DELETE FROM vault_meta WHERE key LIKE 'place:%'")
    fresh = restore(text, store)["plan"]
    assert store.get(users) == "42" and not store.get(token) and not fresh["left_out"]
    assert set(fresh["refused"]) == {f"providers.list:{name}" for name in ACCOUNTS}
    assert set(_rows(store)) == names - ACCOUNTS.keys() and not any(r.get("api_key") for r in _rows(store).values())
    for n in ("docs", "files"):
        assert "made-up" not in str(_send(_rows(store, "mcp.servers")[n]))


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
    program = change.keys() & {"command", "args", "working_dir"}
    for file in (bare, moved, moved):
        plan = _restore(store, {"mcp.servers": [file]})
        if program and held:
            assert list(plan["refused"]) == ["mcp.servers:files"] and _rows(store, "mcp.servers")["files"] == mine
            assert "made-up" in str(_send(mine))
            continue
        assert "vault://" not in json.dumps(_rows(store, "mcp.servers"))
        assert list(plan["enter_for"]) == plan["keys_to_reenter"] and (file is bare or plan["keys_to_reenter"] != [])
        row = _rows(store, "mcp.servers")[server["name"]]  # a save of another field between: no key was typed for it
        assert "made-up" not in str(_send(row)) and row["enabled"]
        upsert_mcp_server({**row, "timeout": 9})
    if program and not held:
        assert _restore(store, {"mcp.servers": [{**mine, "args": []}]})["refused"]
        _lose_the_settings(store)
    _restore(store, {"mcp.servers": [{**mine, "args": []}]})
    assert "made-up" in str(_send(_rows(store, "mcp.servers")[server["name"]]))


def test_a_server_reads_no_key_of_another(store):  # noqa: F811
    upsert_mcp_server(DOCS)
    other = {"name": "other", "transport": "streamable_http", "url": DOCS["url"], "headers": {"Authorization": "vault://cfg:mcp.servers.docs.headers.Authorization"}}
    store.set("mcp.servers", [*_rows(store, "mcp.servers").values(), {**other, "headers": {}}], category="mcp")
    assert _restore(store, {"mcp.servers": [other]})["keys_to_reenter"] == ["mcp.servers:other.headers.Authorization"]
    assert _send(_rows(store, "mcp.servers")["other"])["headers"] == {}


@pytest.mark.parametrize("fails", ["retrieve", "place_of", "place_of on a lost drive", "open"])
def test_a_vault_that_cannot_be_read_now_changes_nothing(store, monkeypatch, fails):  # noqa: F811
    """Neither "no key here" nor "no address known": Kazma doesn't know, so the whole restore waits."""
    from kazma_core.security import vault as vaults

    _start(store)
    store.set("proxy.host", "proxy.here.example", category="proxy")
    store.set("proxy.password", "made-up", category="proxy")
    before = store._stored_raw("proxy.host")
    locked = Mock(side_effect=sqlite3.OperationalError("database is locked"))
    with monkeypatch.context() as patch:
        if fails == "open":
            patch.setattr(vaults, "_vault", None)
            patch.setattr(vaults, "_vault_init_attempted", False)
            patch.setattr(vaults, "_vault_retry_at", 0.0)
            patch.setattr(vaults, "SecretVault", locked)
        else:
            patch.setattr(type(vaults.get_vault()), fails.partition(" ")[0], locked if " " not in fails else Mock(side_effect=OSError))
        for dry_run in (True, False):
            with pytest.raises(sr.VaultUnreadable, match="can't read its saved keys"):
                _restore(store, {"proxy.host": "proxy.there.example"}, dry_run=dry_run)
    assert store._stored_raw("proxy.host") == before
    assert "proxy.host" in _restore(store, {"proxy.host": "proxy.there.example"})["refused"]


def test_a_server_on_this_pc_without_a_key_comes_back(store):  # noqa: F811
    _start(store)
    rows = [{"name": "ollama", "base_url": "http://127.0.0.1:11435/v1"}, {"name": "box", "base_url": "http://localhost:1234/v1"},
            {"name": "far", "base_url": "https://far.example/v1"}]
    plan = _restore(store, {"providers.list": rows})
    assert {"ollama", "box"} <= set(_rows(store)) and "far" not in _rows(store)
    assert list(plan["refused"]) == ["providers.list:far"]


def test_a_server_on_this_pc_gets_no_key_held_for_another_address(store):  # noqa: F811
    _start(store)
    store.set("providers.list", [{"name": "box", "base_url": HERE, "api_key": "made-up-key-1"}], category="providers")
    plan = _restore(store, {"providers.list": [{"name": "box", "base_url": "http://127.0.0.1:1234/v1"}]})
    assert _rows(store)["box"]["base_url"] == HERE and "providers.list:box" in plan["refused"]


def test_the_names_are_known_wherever_kazma_runs(monkeypatch, tmp_path):
    """A setting's name is known without ``kazma.yaml``, which an install may not find."""
    from kazma_core.settings_validation import shipped_values

    shipped = set(shipped_values())
    monkeypatch.setattr("kazma_core.settings_validation.shipped_values", dict)
    assert len(shipped) > 80 and shipped - sr._setting_names() == set(), "add the name to kazma_core/settings_names.py"


def test_the_page_is_told_to_try_again(tmp_path, monkeypatch):
    from kazma_core.settings_manager import SettingsManager
    from tests.test_mcp_servers_live import _agent, _settings_client

    client = _settings_client(tmp_path, _agent(set()))
    for name in ("restore_backup", "undo_restore"):
        monkeypatch.setattr(SettingsManager, name, Mock(side_effect=sr.VaultUnreadable))
    answers = [client.post("/api/settings/system/restore?dry_run=true", content="settings: {}"),
               client.get("/api/settings/system/restore/undo"), client.post("/api/settings/system/restore/undo")]
    assert [(one.status_code, "Try again in a minute" in one.text) for one in answers] == [(503, True)] * 3


def test_a_key_that_no_longer_opens_does_not_stop_a_restore(store, monkeypatch):  # noqa: F811
    from cryptography.exceptions import InvalidTag

    from kazma_core.security import vault as vaults

    _start(store)
    store.set("proxy.password", "made-up", category="proxy")
    monkeypatch.setattr(type(vaults.get_vault()), "retrieve", Mock(side_effect=InvalidTag))
    _restore(store, {"agent.name": "Kazma at home"})
    assert store.get("agent.name") == "Kazma at home"


@pytest.mark.parametrize("error", ["InvalidTag", "ValueError"])
@pytest.mark.parametrize("name", ["proxy.host", "memory.backends.vector.url", "email.accounts", "providers.list"])
def test_a_key_that_does_not_open_now_keeps_its_address(store, monkeypatch, name, error):  # noqa: F811
    """The key is still in the vault, and it opens again when Kazma's own vault key is back."""
    from cryptography.exceptions import InvalidTag

    from kazma_core.security import vault as vaults

    _start(store)
    mail = {"alias": "desk", "type": "imap", "username": "desk", "imap_host": "imap.here.example", "smtp_host": "smtp.here.example"}
    store.set("proxy.host", "proxy.here.example", category="proxy")
    store.set("proxy.password", "made-up", category="proxy")
    store.set("memory.backends.vector.url", HERE, category="memory")
    store.set("memory.backends.vector.api_key", "made-up", category="memory")
    store.set("providers.list", [{"name": "box", "base_url": HERE, "api_key": "made-up"}], category="providers")
    vaults.get_vault().store("email.account.desk.password", "made-up")
    store.set("email.accounts", [mail], category="email")
    there = {"proxy.host": "proxy.there.example", "memory.backends.vector.url": THERE,
             "email.accounts": [{**mail, "imap_host": "imap.there.example"}],
             "providers.list": [{"name": "box", "base_url": "http://127.0.0.1:9/v1"}]}[name]
    before = store.get(name)
    for lost in (False, True) if isinstance(there, list) else (False,):
        with monkeypatch.context() as patch:
            patch.setattr(type(vaults.get_vault()), "retrieve", Mock(side_effect={"InvalidTag": InvalidTag, "ValueError": ValueError}[error]))
            _restore(store, {name: there})
        assert "there" not in str(store.get(name)) and "127.0.0.1" not in str(store.get(name)), lost
        assert lost or store.get(name) == before
        _lose_the_settings(store)


@pytest.mark.parametrize("app", ["telegram", "discord", "slack", "whatsapp"])
@pytest.mark.parametrize("held", ["owner", "vault", "settings", "environment"])
def test_chat_people_stay(store, monkeypatch, app, held):  # noqa: F811
    users, token = (f"connectors.{app}.{part}" for part in ("allowed_users", "token"))
    if held == "owner":
        monkeypatch.setenv("KAZMA_GATEWAY_ADMINS", f"{app}:42")
    elif held == "vault":
        store.vault.store("cfg:" + token, "made-up")
    elif held == "settings":
        store._write_db_value(token, "made-up", "connectors")
    else:
        monkeypatch.setenv(f"{app.upper()}_BOT_TOKEN", "made-up")
    for preview in (True, False):
        plan = _restore(store, {users: ["42", "99", "99"]}, dry_run=preview)
        assert plan["left_out"] == {users: ["99"] if held == "owner" else ["42", "99"]}
        assert not plan["changed"] and not store.get(users)


@pytest.mark.parametrize("held", ["vault", "environment"])
def test_a_slack_app_token_alone_keeps_people_out_and_the_bot_token_comes_back(store, monkeypatch, held):  # noqa: F811
    users, token = "connectors.slack.allowed_users", "connectors.slack.token"
    store.set(token, "made-up")
    name, put = ("connectors.slack.app_token", store.set) if held == "vault" else ("SLACK_APP_TOKEN", monkeypatch.setenv)
    put(name, "made-up-app")
    text = sr.backup_text(store)
    _lose_the_settings(store)
    assert restore(text, store)["plan"] and store.get(token) == "made-up"
    store.vault.delete("cfg:" + token)
    _lose_the_settings(store)
    assert _restore(store, {users: "U99"})["left_out"] == {users: ["U99"]} and not store.get(users)


@pytest.mark.parametrize("held,file", [("guard.telegram.chat_id", "connectors.telegram.allowed_users"),
                                       ("connectors.telegram.allowed_users", "connectors.telegram.swarm_chat_id")])
def test_another_list_counts(store, held, file):  # noqa: F811
    store.set(held, "42")
    assert _restore(store, {file: "99"})["left_out"] == {file: ["99"]} and not store.get(file)


@pytest.mark.parametrize("field,variable", [
    ("telegram.token", "TELEGRAM_BOT_TOKEN"), ("telegram.webhook_secret", "TELEGRAM_WEBHOOK_SECRET"),
    ("slack.app_token", "SLACK_APP_TOKEN"), ("whatsapp.app_secret", "WHATSAPP_APP_SECRET"),
    ("whatsapp.verify_token", "WHATSAPP_VERIFY_TOKEN"), ("telegram.webhook_secret", "TELEGRAM_TOKEN")])
def test_app_proofs_stay(store, monkeypatch, field, variable):  # noqa: F811
    key = "connectors." + field
    monkeypatch.setenv(variable, "mine")
    plan = _restore(store, {key: "from-file"}, dry_run=True)
    assert plan["changed"] == [] and key in plan["kept_keys"]
    monkeypatch.delenv(variable)
    assert _restore(store, {key: "from-file"})["changed"] == [key] and store.get(key) == "from-file"


def test_hooks_and_local_programs_stay(store):  # noqa: F811
    local = {"name": "files", "command": ["node", "files.js"], "enabled": True}
    store.set("mcp.servers", [local])
    for change in ({"command": ["other"]}, {"args": ["--other"]}, {"cwd": "there"}):
        plan = _restore(store, {"mcp.servers": [{"name": "files", **change}], "agent.hooks.enabled": False,
                                "agent.hooks": {"post_tool": [{"command": ["other"]}]}})
        assert not plan["changed"] and plan["kept"]["credentials"] and "mcp.servers:files" in plan["refused"]
        assert _rows(store, "mcp.servers") == {"files": local}


@pytest.mark.parametrize("key", ["mcp.servers", "providers.list", "swarm.workers"])
@pytest.mark.parametrize("field,bad", [("enabled", "false"), ("trusted", 1), ("tls_verify", None), ("is_local", 0),
                                       ("supports_tools", "no"), ("custom_flag", "off")])
def test_entry_switches(store, key, field, bad):  # noqa: F811
    from kazma_ui.i18n import set_request_language

    old = {"name": "deepseek", "custom_flag": False}
    store.set(key, [old])
    good = {"name": "openai", "enabled": False, "display_name": "No", "reasoning": "off"}
    for lang in ("ar", "en"):
        token = set_request_language(lang)
        try:
            plan = _restore(store, {key: [{**old, field: bad}, good]})
        finally:
            token.var.reset(token)
        reason = plan["refused"][key + ":deepseek"]
        assert field in reason and ("صواب" in reason if lang == "ar" else "must be true or false" in reason)
        assert _rows(store, key) == {"deepseek": old, "openai": good}


@pytest.mark.parametrize("kind,flag", [("webdav", "tls_verify"), ("ftp", "require_tls")])
@pytest.mark.parametrize("held", ["vault", "settings"])
def test_offsite_checks_stay_with_the_password(store, kind, flag, held):  # noqa: F811
    base = f"backups.offsite.{kind}."
    key, password = base + flag, base + "password"
    if held == "vault":
        store.vault.store(password, "made-up")
        if kind == "webdav":
            store.set(base + "url", HERE)
            assert base + "url" in _restore(store, {base + "url": HERE.replace("https:", "http:")})["refused"]
    else:
        store._write_db_value(password, "made-up", "backups")
    for on in (True, False):
        store.set(key, on)
        plan = _restore(store, {key: not on})
        assert "password" in plan["refused"][key] and store.get(key) is on
        assert not _restore(store, {key: on})["refused"]


def test_a_speech_key_and_its_owner_come_back_together(store):  # noqa: F811
    assert save_choice(store, "nvidia", HERE, "made-up", key_for=None, other=[])
    text = sr.backup_text(store)
    _lose_the_settings(store)
    assert not restore(text, store)["plan"]["refused"] and saved_key("nvidia", store) == "made-up"


@pytest.mark.parametrize("secret,field", [("voice.stt.nvidia.api_key", "nvidia_base_url"), ("voice.stt_api_key", "old_key")])
def test_empty_speech_owner_stays(store, secret, field):  # noqa: F811
    key = "voice.stt.whose." + field
    store.set(secret, "made-up")
    store.set(key, "")
    service, place = ("nvidia", THERE) if field != "old_key" else ("groq", "")
    file = {key: place or service, "voice.stt_provider": service, "voice.stt_base_url": place, secret: f"vault://cfg:{secret}"}
    plan = _restore(store, {key: file[key]})
    assert plan["kept"]["learned"] == 1 and not plan["changed"] and not store.get(key)
    _lose_the_settings(store)
    for part in ({key: file[key]}, file, file):  # without the row the file may say whose, but gets no key for it
        _restore(store, part)
        assert saved_key(service, store) is None and store.vault.retrieve("cfg:" + secret) == "made-up"


@pytest.mark.parametrize("address,secret", [("proxy.host", "proxy.password"), ("embedding.base_url", "embedding.api_key")])
def test_a_key_is_never_put_beside_another_address(store, address, secret):  # noqa: F811
    here, there = (one.partition("://")[2].partition("/")[0] if address == "proxy.host" else one for one in (HERE, THERE))
    store.set(address, here)
    store.set(secret, "made-up")
    text = sr.backup_text(store)
    _lose_the_settings(store)
    store._write_db_value(address, there, "chosen since")
    plan = sr.restore(text, store, dry_run=True)["plan"]
    assert {one["key"]: one["with"] for one in plan["waiting"]} == {address: [secret], secret: [address]}
    for alone in ([secret], [address]):
        with pytest.raises(sr.PlanChanged):
            sr.restore(text, store, yes=alone, expect=plan["waiting_digest"])
        assert store.get(address) == there and not store.get(secret)
    sr.restore(text, store, yes=[address, secret], expect=plan["waiting_digest"])
    assert store.get(address) == here and store.get(secret) == "made-up"


@pytest.mark.parametrize("lost", [True, False])
def test_a_key_typed_for_another_address_does_not_go_to_the_providers_own(store, lost):  # noqa: F811
    key = "vault://cfg:providers.list.deepseek.api_key"
    ModelRegistry(store).upsert_provider({"name": "deepseek", "api_key": "made-up", "base_url": HERE, "enabled": True})
    assert _rows(store)["deepseek"]["api_key"] == key
    if lost:
        _lose_the_settings(store)
    own = {"name": "deepseek", "base_url": get_base_url("deepseek"), "api_key": key, "enabled": True}
    plan = _restore(store, {"providers.list": [own]})
    row = _rows(store).get("deepseek", {})
    assert "providers.list:deepseek" in plan["refused"] and (row.get("api_key"), row.get("base_url")) == ((None, None) if lost else (key, HERE))


def test_a_secret_header_typed_for_another_address_is_asked_again(store):  # noqa: F811
    registry, own = ModelRegistry(store), {"name": "deepseek", "base_url": get_base_url("deepseek"), "enabled": True}
    registry.upsert_provider({**own, "base_url": HERE, "secret_headers": {"X-Key": "made-up"}})
    there = _rows(store)["deepseek"]["secret_headers"]
    _lose_the_settings(store)
    plan = _restore(store, {"providers.list": [{**own, "secret_headers": there}]})
    assert plan["keys_to_reenter"] == ["providers.list:deepseek.secret_headers.X-Key"] and not plan["refused"]
    assert not _rows(store)["deepseek"].get("secret_headers", {}).get("X-Key")


def test_the_chats_key_stays_with_the_address_it_was_typed_for(store):  # noqa: F811
    store.set("llm.base_url", HERE)
    store.set("llm.api_key", "made-up")
    text, key = sr.backup_text(store), store._stored_raw("llm.api_key")
    plan = _restore(store, {"llm.base_url": "", "llm.api_key": key})
    assert "llm.base_url" in plan["refused"] and store.get("llm.base_url") == HERE
    _lose_the_settings(store)
    assert not restore(text, store)["plan"]["refused"] and store.get("llm.api_key") == "made-up"
    sr.undo(store)
    assert store.get("llm.base_url") == HERE or not store.get("llm.api_key")


AMAZON = {"name": "bedrock", "region": "eu-west-1", "aws_access_key_id": "made-up-id", "aws_secret_access_key": "made-up", "enabled": True}
GOOGLE = {"name": "google", "google_mode": "vertex_ai", "project_id": "my-project-1", "location": "europe-west4", "enabled": True,
          "api_key": "made-up"}


@pytest.mark.parametrize("row,place,host", [(AMAZON, {"region": "us-east-1"}, "bedrock-runtime.eu-west-1.amazonaws.com"),
                                            (GOOGLE, {"location": "x.example/?"}, "europe-west4-aiplatform.googleapis.com")])
def test_a_region_comes_back_with_its_keys_and_is_named(store, row, place, host):  # noqa: F811
    ModelRegistry(store).upsert_provider(row)
    held, name = _rows(store)[row["name"]], row["name"]
    text = sr.backup_text(store)
    _lose_the_settings(store)
    plan = sr.restore(text, store, dry_run=True)["plan"]
    assert {"host": host, "name": name} in plan["messages"] and not plan["refused"]
    assert f"providers.list:{name}" in _restore(store, {"providers.list": [{**held, **place}]})["refused"] and name not in _rows(store)
    assert not plan["new_computer"]  # its keys are in the vault
    restore(text, store)
    assert {"api_key": "", **_rows(store)[name]} == {"api_key": "", **held}


@pytest.mark.parametrize("row", [AMAZON, GOOGLE])
def test_a_cloud_row_that_signs_in_with_the_computers_own_credentials_is_added_by_hand(store, monkeypatch, row):  # noqa: F811
    bare = {key: value for key, value in row.items() if "key" not in key}
    for known in ({}, {"AWS_ACCESS_KEY_ID": "made-up-id", "AWS_SECRET_ACCESS_KEY": "made-up"}):
        for name, value in known.items():
            monkeypatch.setenv(name, value)
        plan = _restore(store, {"providers.list": [bare]})
        assert f"providers.list:{row['name']}" in plan["refused"] and not plan["messages"] and row["name"] not in _rows(store)


def test_undo_holds_only_the_pointer_and_a_failed_batch_keeps_no_key(store, monkeypatch):  # noqa: F811
    key = "connectors.telegram.token"
    users = "connectors.telegram.allowed_users"
    file = {key: "from-file", users: "42"}
    with monkeypatch.context() as patch:
        batch = Mock(side_effect=OSError("write failed"))
        patch.setattr(store, "batch_set", batch)
        with pytest.raises(OSError, match="write failed"):
            _restore(store, file)
        assert store.vault.retrieve("cfg:" + key) is None and "from-file" not in str(batch.call_args)
    _restore(store, file)
    record = store._stored_raw(sr.UNDO_KEY)
    assert "from-file" not in record and json.loads(record)["keys"][key]["after"] == "vault://cfg:" + key
    assert store.get(key) == file[key] and store.get(users) == "42"
    assert key in sr.undo(store)["plan"]["kept_keys"] and store.get(key) == file[key]


def test_undo_never_copies_an_older_plain_key(store):  # noqa: F811
    key = "providers.list"
    store._write_db_value(key, [{"name": "deepseek", "api_key": "old-plain"}], "providers")
    _restore(store, {key: [{"name": "deepseek", "display_name": "Desk"}]})
    assert "old-plain" not in store._stored_raw(sr.UNDO_KEY)
    sr.undo(store)
    assert store.get(key) == [{"name": "deepseek", "api_key": "old-plain"}]


def test_a_vault_reference_does_not_replace_the_bot_in_the_environment(store, monkeypatch):  # noqa: F811
    key = "connectors.discord.token"
    store.vault.store("cfg:" + key, "saved")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "in-use")
    assert _restore(store, {key: "vault://cfg:" + key})["kept_keys"] == [key] and not store.get(key)


def test_a_password_saved_after_restore_keeps_its_tls_choice_on_undo(store):  # noqa: F811
    key = "backups.offsite.ftp.require_tls"
    store.set(key, False)
    assert _restore(store, {key: True})["changed"] == [key]
    store.vault.store("backups.offsite.ftp.password", "made-up")
    assert sr.undo(store)["plan"]["kept_keys"] == [key] and store.get(key) is True


def test_undo_without_a_vault_keeps_the_key_out_of_the_record(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr("kazma_core.config_store._try_get_vault", lambda: None)
    key = "connectors.telegram.token"
    _restore(store, {key: "from-file"})
    assert "from-file" not in store._stored_raw(sr.UNDO_KEY)
    assert sr.undo(store)["plan"]["kept_keys"] == [key] and store.get(key) == "from-file"


def test_an_argument_supplied_by_mcp_auth_stays(store):  # noqa: F811
    key = "mcp.servers"
    local = {"name": "files", "command": ["files"], "auth": {"type": "arg", "name": "--key", "value": "made-up"}}
    store.set(key, [local])
    plan = _restore(store, {key: [{"name": "files", "auth": {"name": "--other"}}]})
    assert list(plan["refused"]) == ["mcp.servers:files"] and not plan["changed"]


def test_a_new_entry_and_a_nested_key_need_real_switches(store):  # noqa: F811
    row = {"name": "deepseek", "api_keys": [{"id": "k", "enabled": "false"}]}
    plan = _restore(store, {"providers.list": [row, {"name": "openai", "enabled": "false"}]})
    assert set(plan["refused"]) == {"providers.list:deepseek.api_keys:k", "providers.list:openai"}
    assert not _rows(store)["deepseek"].get("api_keys") and "openai" not in _rows(store)


def test_a_restored_key_stays_on_undo_even_over_an_empty_row(store):  # noqa: F811
    key = "connectors.slack.token"
    store.set(key, "")
    _restore(store, {key: "made-up"})
    assert sr.undo(store)["plan"]["kept_keys"] == [key] and store.get(key) == "made-up"


def test_a_key_that_cannot_open_is_not_replaced_by_plain_text(store, monkeypatch):  # noqa: F811
    key = "providers.list"
    store.set(key, [{"name": "deepseek", "api_key": "mine"}])
    _lose_the_settings(store)
    with monkeypatch.context() as patch:
        patch.setattr(type(store.vault), "retrieve", Mock(side_effect=ValueError))
        plan = _restore(store, {key: [{"name": "deepseek", "api_key": "older"}]}, dry_run=True)
    assert plan["keys_to_reenter"] == ["providers.list:deepseek.api_key"] and not plan["keys_restored"]
