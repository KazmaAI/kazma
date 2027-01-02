"""A settings restore keeps each key at the address it was saved for, and adds nobody to who may use Kazma."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from kazma_core import settings_restore as sr
from tests._restore_all import restore
from tests.test_settings_restore import store  # noqa: F401 -- the settings store fixture

HERE, THERE = "https://api.here.example/v1", "https://api.there.example/v1"
ZAI, DOCS = "vault://cfg:providers.list.zai.api_key", "vault://cfg:mcp.servers.docs."


def _restore(cs, settings: dict, opens: bool | None = True, **kw) -> dict:
    """*opens*: whether the vault holds every key, or none; None asks the test's own vault."""
    return restore(yaml.safe_dump({sr.BACKUP_MARKER: 1, "settings": settings}), cs,
                      vault_has=None if opens is None else lambda _n: opens, **kw)["plan"]


def _put(cs, key: str, value) -> None:
    cs._write_db_value(key, value, key.split(".")[0])


def _entry(cs, key: str = "providers.list") -> dict:
    return sr._decode(cs._stored_raw(key))[0][0]


def _provider(url: str, **fields) -> dict:
    return {"name": "zai", "base_url": url, "api_key": ZAI, "enabled": True, **fields}


def test_a_key_stays_behind_when_the_backup_names_another_address(store, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ZAI_API_KEY", raising=False)
    now = _provider(HERE, api_keys=[{"id": "k2", "api_key": "vault://cfg:providers.list.zai.api_keys.k2.api_key"}])
    _put(store, "providers.list", [now])
    for _again in range(2):  # the same file a second time brings the key there no more than the first
        plan = _restore(store, {"providers.list": [{**now, "base_url": THERE}], "agent.language": "ar"})
        assert list(plan["refused"]) == ["providers.list:zai"] and _entry(store) == now
    sr.undo(store)
    assert _entry(store) == now


@pytest.mark.parametrize("backup", [
    _provider("HTTPS://API.here.example:443/v1/"), {"name": "zai", "api_key": ZAI}, _provider(HERE, api_key="****"),
])
def test_the_same_address_keeps_its_key(store, backup):  # noqa: F811
    _put(store, "providers.list", [_provider(HERE)])
    assert _restore(store, {"providers.list": [backup]})["keys_to_reenter"] == []
    assert _entry(store)["api_key"] == ZAI and _entry(store)["enabled"] is True


def test_a_key_comes_only_from_the_backup_or_from_its_own_place(store, monkeypatch):  # noqa: F811
    _put(store, "providers.list", [_provider(HERE)])
    _restore(store, {"providers.list": [_provider(THERE, api_key="demo-own-key")]})
    assert _entry(store) == _provider(HERE)
    _put(store, "providers.list", [{"name": "new", "base_url": THERE}])
    monkeypatch.setattr(sr, "remembered", lambda slot: sr.entry_place("providers.list", {"name": "my:own.one", "base_url": THERE})
                        if slot == "cfg:providers.list.my:own.one.api_key" else "")
    plan = _restore(store, {"providers.list": [{"name": n, "base_url": THERE, "api_key": key} for n, key in (
        ("new", ZAI), ("my:own.one", ZAI.replace("zai", "my:own.one")))]})
    assert "api_key" not in _entry(store) and (plan["keys_to_reenter"], plan["keys_restored"]) == (["providers.list:new.api_key"], ["providers.list:my:own.one.api_key"])
    for stranger in ({"x": 1}, {"id": "2"}):  # entries that do not share a name field
        _put(store, "providers.list", now := [_provider(HERE)])
        _restore(store, {"providers.list": [_provider(THERE, id="1"), stranger]})
        assert store._stored_raw("providers.list") == now
    monkeypatch.setenv("ZAI_API_KEY", "demo-env-key")  # held here too
    _put(store, "providers.list", [_provider(HERE, api_key="")])
    _restore(store, {"providers.list": [_provider(THERE, api_key="")]})
    assert _entry(store) == _provider(HERE, api_key="")


@pytest.mark.parametrize("change,kept", [
    ({}, True), ({"enabled": False, "transport": "stdio"}, True), ({"command": ["npx", "other"]}, True), ({"args": ["--to", THERE]}, True),
    ({"env": {"API_URL": THERE, "DOCS_KEY": DOCS + "env.DOCS_KEY"}}, False), ({"url": THERE, "transport": "http"}, False),
])
def test_an_mcp_server_keeps_its_keys_only_as_it_is_started_now(store, change, kept):  # noqa: F811
    now = {"name": "docs", "command": ["npx", "docs"], "env": {"API_URL": HERE, "DOCS_KEY": DOCS + "env.DOCS_KEY"},
           "headers": {"Authorization": DOCS + "headers.Authorization"}, "auth": {"type": "bearer", "value": DOCS + "auth.value"}}
    _put(store, "mcp.servers", json.dumps([now]))  # a list held as JSON text
    plan = _restore(store, {"mcp.servers": json.dumps([{**now, **change}])})
    after = _entry(store, "mcp.servers")
    if change.keys() & {"command", "args"}:
        assert list(plan["refused"]) == ["mcp.servers:docs"] and after == now
        return
    assert ("vault://" in json.dumps(after)) is kept
    assert {k: after[k] for k in change if k != "env"} == {k: v for k, v in change.items() if k != "env"}


def test_a_mail_account_keeps_its_servers_with_its_password(store):  # noqa: F811
    now = {"alias": "work", "type": "imap", "imap_host": "imap.here.example", "imap_port": "993"}
    _put(store, "email.accounts", [now])
    assert _restore(store, {"email.accounts": [{**now, "imap_host": "IMAP.here.example"}]})["keys_to_reenter"] == []
    plan = _restore(store, {"email.accounts": [{**now, "imap_host": "imap.there.example"}]})
    assert plan["keys_to_reenter"] == ["email.accounts:work"] and _entry(store, "email.accounts")["imap_host"] == "IMAP.here.example"


@pytest.mark.parametrize("parent", sorted(set(sr._KEY_BESIDE) - {"voice.stt.whose"}))
def test_an_address_with_its_key_beside_it_stays(store, monkeypatch, parent):  # noqa: F811
    fields, variables = sr._KEY_BESIDE[parent]
    for name in variables:
        monkeypatch.delenv(name, raising=False)
    key = f"{parent}.{fields[0]}"
    _put(store, key, "here.example")
    if variables:
        assert list(_restore(store, {key: "there.example"})["refused"]) == [key]
        _put(store, key, "there.example")
    else:
        assert _restore(store, {key: "there.example"})["changed"] == [key]
    _put(store, f"{parent}.{'password' if parent in ('proxy', 'memory.backends.graph') else 'api_key'}", "demo-key")
    assert set(_restore(store, {key: "here.example"})["refused"]) == {key} and store._stored_raw(key) == "there.example"
    if not variables:
        assert sr.undo(store, dry_run=True)["plan"]["kept_keys"] == [key]  # the key was saved after the restore
    assert _restore(store, {key: "There.example/"})["refused"] == {}


def test_a_key_in_the_environment_keeps_its_address(store, monkeypatch):  # noqa: F811
    monkeypatch.delenv("KAZMA_EMBED_API_KEY", raising=False)
    monkeypatch.setenv("OTHER_KEY", "demo-env-key")
    backup = {"embedding.base_url": THERE, "embedding.api_key_env": "OTHER_KEY", "embedding.dim": 8}
    assert set(_restore(store, backup)["refused"]) == set(backup)


def test_every_address_beside_a_key_is_named() -> None:
    """Class gate: ``<parent>.<address>`` and ``<parent>.<key>`` in the code."""
    def unnamed(text: str) -> set[str]:
        keys = {tuple(k.rsplit(".", 1)) for k in re.findall(r"[\"']((?:[a-z][a-z0-9_]*\.)+[a-z][a-z0-9_]*)[\"']", text)}
        secret = {p for p, n in keys if sr.is_sensitive_config_key(f"{p}.{n}")}
        return {p for p, n in keys if p in secret and sr._PLACE_FIELD.search(n)} - set(sr._KEY_BESIDE) - {"settings.bk"}  # a sentence

    source = "\n".join(f.read_text(encoding="utf-8") for d in ("kazma-core", "kazma-ui", "kazma-gateway", "kazma-skills")
                       for f in (Path(__file__).resolve().parents[1] / d).rglob("*.py") if "i18n" not in f.parts)
    assert unnamed(source) == {f"backups.offsite.{s}" for s in ("ftp", "s3", "webdav")}  # bound by their own rule
    assert unnamed("'new.url' 'new.api_key'") == {"new"}


@pytest.mark.parametrize("key,now,backup,left", [
    ("connectors.telegram.allowed_users", "1, 2", "2,3,3", ["3"]), ("connectors.slack.allowed_users", ["U1"], '["U1","U2"]', ["U2"]),
    ("connectors.whatsapp.allowed_users", "+965 1", "9651", []), ("guard.telegram.chat_id", "1", "7", ["7"]),
    ("connectors.discord.guild_id", "10", "20", ["20"]), ("connectors.telegram.allowed_users", "", "2,3", None),
])
def test_a_restore_lets_nobody_in(store, key, now, backup, left):  # noqa: F811
    _put(store, key, now)
    assert _restore(store, {key: backup}, opens=False)["left_out"] == ({key: left} if left else {})
    assert store._stored_raw(key) == (backup if left is None else now)


@pytest.mark.parametrize("settings", [
    {"connectors.telegram.allowed_users.x": "a,666,b"}, {"guard.telegram.chat_id.x": "666"}, {"connectors.discord.allowed_users.x": "666"},
    {"connectors.telegram.allowed_users": {"x": "a,666,b"}}, {"connectors": {"slack": {"allowed_users": {"x": "U666"}}}},
    {"connectors.telegram.allowed_users": '{"x": ",666,"}'}, {"connectors.telegram": "666"}, {"connectors.telegram.allowed_users.": "666"},
    {"llm.base_url.x": THERE}, {"agent.turn_token_budget.x": "0"}, {"voice.stt_base_url.x": THERE}])
@pytest.mark.parametrize("held", [False, True])
def test_only_a_name_this_build_reads_is_restored(store, settings, held):  # noqa: F811
    key, value = next(iter(settings.items()))
    if held:
        _put(store, key, now := "1" if isinstance(value, str) else {"x": "1"})
    plan = _restore(store, settings, opens=False)
    assert (plan["changed"], set(plan["refused"].values())) == ([], {sr._NOT_READ})
    assert store._stored_raw(key) == (now if held else None)


@pytest.mark.parametrize("key,value", [
    ("search.searxng_url", "http://search.example:8888"), ("retry.max_attempts", 2), ("cost.breaker_enabled", True), ("observability.daily_digest.time", "08:00"),
    ("api.rate_limit.chat_per_minute", 30), ("tools.web.search.enabled", False), ("models.saved.team/a.b", {"model": "m1"}), ("gateway.voice.enabled", True)])
def test_a_setting_this_build_reads_comes_back_where_nothing_is_held(store, key, value):  # noqa: F811
    assert _restore(store, {key: value})["changed"] == [key] and sr._decode(store._stored_raw(key))[0] == value


def test_a_damaged_value_is_one_refused_setting(store):  # noqa: F811
    damaged = {"agent.task_runtime.approval_wait_hours": "soon", "runs.runbooks": {"x": "1"}, "models.details": {"m1": "1"}}
    plan = _restore(store, {**damaged, "agent.language": "ar"})
    assert (set(plan["refused"]), plan["changed"]) == (set(damaged), ["agent.language"])


@pytest.mark.parametrize("name", ["zai.api_keys.k2", "zai.secret_headers", "docs.env"])
def test_an_entry_is_not_taken_by_a_name_that_reads_as_a_key_of_another(store, name):  # noqa: F811
    row, key = {"name": name, "base_url": HERE, "api_key": f"vault://cfg:providers.list.{name}.api_key"}, "providers.list"
    for now in ([], [{"name": "zai", "base_url": HERE}], [{**row, "base_url": THERE}]):
        _put(store, key, now)
        for value in (row, {**row, "api_key": "demo-own-key"}):
            assert list(_restore(store, {key: [value]}, opens=False)["refused"]) == [f"{key}:{name}"] and store._stored_raw(key) == now


@pytest.mark.parametrize("fields,own", [
    ({"command": ["npx", "docs", "--api-key", DOCS + "command.3"]}, True), ({"command": ["npx", "docs", "--api-key", "vault://cfg:mcp.servers.other.command.3"]}, False),
    ({"command": ["npx", "docs", "--api-key", DOCS + "command.2"]}, False),
    ({"env": {"A": "vault://cfg:llm.api_key"}}, False), ({"env": {"KEY": DOCS + "headers.KEY"}}, False)])
def test_a_server_reads_only_its_own_keys(store, fields, own, monkeypatch):  # noqa: F811
    row = {"name": "docs", "url": HERE, **fields}
    monkeypatch.setattr(sr, "remembered", lambda _: sr.entry_place("mcp.servers", row))
    plan = _restore(store, {"mcp.servers": [row]})
    assert ("vault://" in json.dumps(store._stored_raw("mcp.servers"))) is own
    assert own or plan["refused"] or plan["keys_to_reenter"]
