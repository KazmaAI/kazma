"""A settings restore keeps each key at the address it was saved for, and adds nobody to who may use Kazma."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from kazma_core import settings_restore as sr
from tests.test_settings_restore import store  # noqa: F401 -- the settings store fixture

REPO = Path(__file__).resolve().parents[1]
HERE, THERE = "https://api.here.example/v1", "https://api.there.example/v1"
ZAI = "vault://cfg:providers.list.zai.api_key"
DOCS = "vault://cfg:mcp.servers.docs."


def _restore(cs, settings: dict, **kw) -> dict:
    return sr.restore(yaml.safe_dump({sr.BACKUP_MARKER: 1, "settings": settings}), cs, vault_has=lambda _n: True, **kw)["plan"]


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
        plan = _restore(store, {"providers.list": [{**now, "base_url": THERE}]})
        assert plan["keys_to_reenter"][0] == "providers.list:zai.api_key"
        assert _entry(store) == {"name": "zai", "base_url": THERE, "enabled": False}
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
    assert _entry(store)["api_key"] == "demo-own-key" and _entry(store)["enabled"] is True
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
    assert _entry(store)["enabled"] is False


@pytest.mark.parametrize("change,kept", [
    ({}, True), ({"enabled": False}, True), ({"command": ["npx", "other"]}, False), ({"args": ["--to", THERE]}, False),
    ({"env": {"API_URL": THERE, "DOCS_KEY": DOCS + "env.DOCS_KEY"}}, False), ({"url": THERE, "transport": "http"}, False),
])
def test_an_mcp_server_keeps_its_keys_only_as_it_is_started_now(store, change, kept):  # noqa: F811
    now = {"name": "docs", "command": ["npx", "docs"], "env": {"API_URL": HERE, "DOCS_KEY": DOCS + "env.DOCS_KEY"},
           "headers": {"Authorization": DOCS + "headers.Authorization"}, "auth": {"type": "bearer", "value": DOCS + "auth.value"}}
    _put(store, "mcp.servers", json.dumps([now]))  # a list held as JSON text
    _restore(store, {"mcp.servers": json.dumps([{**now, **change}])})
    after = _entry(store, "mcp.servers")
    assert ("vault://" in json.dumps(after)) is kept
    assert {k: after[k] for k in change if k != "env"} == {k: v for k, v in change.items() if k != "env"}


def test_a_mail_account_keeps_its_servers_with_its_password(store):  # noqa: F811
    now = {"alias": "work", "type": "imap", "imap_host": "imap.here.example", "imap_port": "993"}
    _put(store, "email.accounts", [now])
    assert _restore(store, {"email.accounts": [{**now, "imap_host": "IMAP.here.example"}]})["keys_to_reenter"] == []
    plan = _restore(store, {"email.accounts": [{**now, "imap_host": "imap.there.example"}]})
    assert plan["keys_to_reenter"] == ["email.accounts:work"] and _entry(store, "email.accounts")["imap_host"] == "IMAP.here.example"


@pytest.mark.parametrize("parent", sorted(sr._KEY_BESIDE))
def test_an_address_with_its_key_beside_it_stays(store, monkeypatch, parent):  # noqa: F811
    fields, variables = sr._KEY_BESIDE[parent]
    for name in variables:
        monkeypatch.delenv(name, raising=False)
    key = f"{parent}.{fields[0]}"
    _put(store, key, "here.example")
    assert _restore(store, {key: "there.example"})["changed"] == [key]  # no key here: the address comes
    _put(store, f"{parent}.{'password' if parent in ('proxy', 'memory.backends.graph') else 'api_key'}", "demo-key")
    assert set(_restore(store, {key: "here.example"})["refused"]) == {key} and store._stored_raw(key) == "there.example"
    assert sr.undo(store, dry_run=True)["plan"]["kept_keys"] == [key]  # the key was saved after the restore
    assert _restore(store, {key: "There.example/"})["refused"] == {}


def test_a_key_in_the_environment_keeps_its_address(store, monkeypatch):  # noqa: F811
    monkeypatch.delenv("KAZMA_EMBED_API_KEY", raising=False)
    monkeypatch.setenv("OTHER_KEY", "demo-env-key")
    plan = _restore(store, {"embedding.base_url": THERE, "embedding.api_key_env": "OTHER_KEY", "embedding.dim": 8})
    assert set(plan["refused"]) == {"embedding.base_url", "embedding.api_key_env", "embedding.dim"}


def test_every_address_beside_a_key_is_named() -> None:
    """Class gate: ``<parent>.<address>`` and ``<parent>.<key>`` in the code."""
    def unnamed(text: str) -> set[str]:
        keys = {tuple(k.rsplit(".", 1)) for k in re.findall(r"[\"']((?:[a-z][a-z0-9_]*\.)+[a-z][a-z0-9_]*)[\"']", text)}
        secret = {p for p, n in keys if sr.is_sensitive_config_key(f"{p}.{n}")}
        return {p for p, n in keys if p in secret and sr._PLACE_FIELD.search(n)} - set(sr._KEY_BESIDE) - {"settings.bk"}  # a sentence

    source = "\n".join(f.read_text(encoding="utf-8") for d in ("kazma-core", "kazma-ui", "kazma-gateway", "kazma-skills")
                       for f in (REPO / d).rglob("*.py") if "i18n" not in f.parts)
    assert unnamed(source) == {f"backups.offsite.{s}" for s in ("ftp", "s3", "webdav")} | {"voice"}  # bound by their own rule
    assert unnamed("'new.url' 'new.api_key'") == {"new"}


@pytest.mark.parametrize("key,now,backup,left", [
    ("connectors.telegram.allowed_users", "1, 2", "2,3,3", ["3"]), ("connectors.slack.allowed_users", ["U1"], '["U1","U2"]', ["U2"]),
    ("connectors.whatsapp.allowed_users", "+965 1", "9651", []), ("guard.telegram.chat_id", "1", "7", ["7"]),
    ("connectors.discord.guild_id", "10", "20", ["20"]), ("connectors.telegram.allowed_users", "", "2,3", None),
])
def test_a_restore_lets_nobody_in(store, key, now, backup, left):  # noqa: F811
    _put(store, key, now)
    plan = _restore(store, {key: backup})
    assert plan["left_out"] == ({key: left} if left else {})
    assert store._stored_raw(key) == (backup if left is None else now)
