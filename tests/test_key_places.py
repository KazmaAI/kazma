"""The vault remembers the address each kept key was typed for (``security.key_places``)."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from kazma_core import config_store as cs
from kazma_core.config_store import carrying_stored_pointers
from kazma_core.db.sqlite_snapshot import snapshot_copy
from kazma_core.security import key_places

from tests.test_secret_kept_with_its_row import vault  # noqa: F401 -- the vault fixture

entry_place = key_places.entry_place
RELAY, OTHER = "https://relay.example/v1", "https://other.example/v1"
PROVIDER, SIGN_IN = "cfg:providers.list.work.api_key", "cfg:mcp.servers.docs.headers.Authorization"


@pytest.fixture
def store(vault):  # noqa: F811 -- the test's own settings store (tests/conftest.py), with a vault
    store = cs.get_config_store()
    store.vault = vault
    return store


def _provider(**more):
    return {"name": "work", "base_url": RELAY, "api_key": "made-up-key", "enabled": True, **more}


def _place(**more):
    return entry_place("providers.list", _provider(api_key="", **more))


def _save(store, *rows):
    store.set("providers.list", list(rows), category="providers")


def test_a_saved_provider_key_has_its_address(store):
    _save(store, _provider(), {"name": "box", "base_url": OTHER})
    assert store.vault.place_of(PROVIDER) == _place()
    assert store.vault.place_of("cfg:providers.list.box.api_key") == ""  # no key, nothing to remember
    _save(store, {**store._stored_raw("providers.list")[0], "base_url": OTHER})
    assert store.vault.place_of(PROVIDER) == _place(base_url=OTHER) != _place()


@pytest.mark.parametrize(("one", "two", "same"), [
    ({"base_url": "https://Relay.example:443/v1/"}, {}, True), ({"base_url": "https://relay.example"}, {}, True),
    ({"location": "us-central1", "project_id": ""}, {}, True), ({"display_name": "x", "models": ["m"], "enabled": False}, {}, True),
    ({"base_url": "http://127.0.0.1:1234/v1"}, {"base_url": "http://localhost:1234/v1"}, True),
    ({"preset": "deepseek", "base_url": ""}, {"preset": "deepseek", "base_url": "https://api.deepseek.com/v1"}, True),
    ({"preset": "vertex_key", "location": "global"}, {"preset": "vertex_key"}, True),
    ({"base_url": "http://relay.example/v1"}, {}, False), ({"base_url": "https://relay.example:8443/v1"}, {}, False),
    ({"base_url": "https://relay.example/other/v1"}, {}, False), ({"base_url": RELAY + "?to=other"}, {}, False),
    ({"secret_headers": {"Target": OTHER}}, {}, False), ({"preset": "anthropic"}, {}, False),
    ({"base_url": "https://other.example\\@relay.example/v1"}, {}, False),
    ({"preset": "google", "base_url": "", "project_id": "one-project"}, {"preset": "google", "base_url": ""}, False),
    ({"preset": "vertex_key", "project_id": "one-project"}, {"preset": "vertex_key", "project_id": "two-project"}, False),
    ({"preset": "bedrock", "region": "us-east-1"}, {"preset": "bedrock", "region": "eu-west-1"}, False),
])
def test_an_address_is_what_the_service_uses(one, two, same):
    assert (_place(**one) == _place(**two)) is same


DOCS = {"name": "docs", "transport": "streamable_http", "url": "https://docs.example/mcp", "headers": {}}
LOCAL = {"name": "docs", "transport": "stdio", "command": ["docs-server", "--token=vault://cfg:x", "--read"],
         "env": {"DOCS_KEY": "vault://cfg:y", "MODE": "read"}, "working_dir": "/srv/docs"}


@pytest.mark.parametrize(("server", "change", "same"), [
    (DOCS, {"timeout": 9, "enabled": False, "command": []}, True), (DOCS, {"headers": {"Authorization": "vault://cfg:z"}}, True),
    (DOCS, {"url": "https://docs.example:8443/mcp"}, False), (DOCS, {"headers": {"Host": "other.example"}}, False),
    (LOCAL, {"env": {"MODE": "read"}, "cwd": "/srv/docs"}, True), (LOCAL, {"command": ["docs-server", "--token=****", "--read"]}, True),
    (LOCAL, {"command": ["docs-server"], "args": ["--token=****", "--read"]}, True),
    (LOCAL, {"command": ["other-server", "--token=****", "--read"]}, False), (LOCAL, {"command": ["docs-server", "--token=****"]}, False),
    (LOCAL, {"env": {"MODE": "read", "API_URL": OTHER}}, False), (LOCAL, {"working_dir": "/srv/other"}, False),
    (LOCAL, {"auth": {"type": "env", "name": "API_HOST", "value": "other.example"}}, False), (LOCAL, {"transport": "sse", "url": OTHER}, False),
])
def test_a_server_is_its_address_or_how_it_is_started(server, change, same):
    before, place = str(server), entry_place("mcp.servers", server)
    assert (entry_place("mcp.servers", {**server, **change}) == place) is same and str(server) == before


def test_a_server_without_a_key_is_not_written_down(store, monkeypatch):
    from kazma_core.mcp_servers_store import upsert_mcp_server

    upsert_mcp_server(DOCS)
    assert store.vault.place_of(SIGN_IN) == ""
    with monkeypatch.context() as closed:  # with no key kept nobody asks for the vault: its first answer counts for good
        closed.setattr("kazma_core.security.vault.get_vault", lambda: 1 / 0)
        key_places.note_saved(store, ["llm.base_url", "mcp.servers"])
    for more in ({"headers": {"Authorization": "Bearer made-up"}}, {"timeout": 9}):  # the key, and another field after it
        upsert_mcp_server({"name": "docs", "transport": "streamable_http", "url": DOCS["url"], **more})
        assert store.vault.place_of(SIGN_IN) == entry_place("mcp.servers", DOCS)


def test_a_mail_account_has_its_servers(store):
    from kazma_skills.native.email_manager.accounts import add_password_account

    row = add_password_account("desk", "imap", "me@desk.example", "made-up", imap_host="mail.desk.example")
    here = entry_place("email.accounts", {**row, "updated_at": 1, "imap_host": "MAIL.desk.example"})
    assert store.vault.place_of("email.account.desk.password") == here
    assert here != entry_place("email.accounts", {**row, "imap_host": "other.example"})
    assert store.vault.place_of("email.account.desk.refresh_token") == ""  # the vault holds none


@pytest.mark.parametrize(("address", "key"), [(group[0][-1], group[1][0]) for group in key_places.GROUPS])
def test_a_key_outside_a_list_has_the_settings_beside_it(store, address, key):
    store.set(key, "made-up-key")
    first = store.vault.place_of(f"cfg:{key}")
    store.set(address, "https://new.example")
    assert "" != first != store.vault.place_of(f"cfg:{key}") != ""


def test_a_model_profile_has_its_address(store):
    profile = {"provider": "custom", "base_url": RELAY}
    store.set("models.saved.fast", {**profile, "api_key": "made-up-key"}, category="models")
    assert store.vault.place_of("cfg:models.saved.fast.api_key") == entry_place("models.saved.fast", profile)


@pytest.mark.parametrize(("key", "value", "name", "place"), [
    ("mcp.servers", [{**DOCS, "headers": {"Authorization": "made-up-key"}}], "mcp.servers.docs.headers.Authorization", key_places.entry_place("mcp.servers", DOCS)),
    ("providers.list", [_provider()], "providers.list.work.api_key", _place()),
    ("proxy.password", "made-up", "proxy.password", ""),
])
def test_a_spaces_own_key_has_its_address_too(store, key, value, name, place):
    store.set("tenant.space1.proxy.host", "proxy.example")
    store.set(f"tenant.space1.{key}", value)
    found = store.vault.place_of(f"cfg:tenant.space1.{name}")
    assert found and (found == place or not place and found != key_places.group_place(key_places.group_of(key)[0], store.get))
    assert store.vault.place_of(f"cfg:{name}") == ""  # the owner's key of that name has none


def test_what_a_file_brings_is_not_written_down(store):
    _save(store, _provider())
    moved = {**store._stored_raw("providers.list")[0], "base_url": OTHER}
    for scope in (carrying_stored_pointers, key_places.from_a_file):
        with scope():
            _save(store, moved)
        assert store.vault.place_of(PROVIDER) == _place()


def test_once_at_a_start_for_what_was_there_before(store):
    _save(store, _provider())
    store.set("proxy.password", "made-up")
    store.vault._conn.execute("DELETE FROM vault_meta WHERE key LIKE 'place:%password'")
    with carrying_stored_pointers():
        _save(store, {**store._stored_raw("providers.list")[0], "base_url": OTHER})
    key_places.note_at_start(store)
    assert store.vault.place_of("cfg:proxy.password") and store.vault.place_of(PROVIDER) == _place()  # one that is there stays
    store.vault._conn.execute("DELETE FROM vault_meta WHERE key LIKE 'place:%'")
    key_places.note_at_start(store)
    assert store.vault.place_of("cfg:proxy.password") == ""


def test_at_a_start_a_spaces_older_keys_get_their_address_too(store, monkeypatch):
    profile = {"provider": "openai", "model": "fast", "base_url": RELAY}
    for space in ("", "tenant.default.", "tenant.space1."):
        store.set(f"{space}providers.list", [_provider()], category="providers")
        store.set(f"{space}models.saved.fast", {**profile, "api_key": "made-up-key"}, category="models")
        store.set(f"{space}proxy.password", "made-up")
    notes = dict(store.vault._conn.execute("SELECT key, value FROM vault_meta WHERE key LIKE 'place:%'"))
    assert len(notes) == 9 and {_place(), entry_place("models.saved.fast", profile)} < set(notes.values())
    store.vault._conn.execute("DELETE FROM vault_meta WHERE key LIKE 'place:%'")
    with monkeypatch.context() as away:
        away.setattr(store, "get_all", lambda: {})
        key_places.note_at_start(store)  # the settings can't be read now: the next start does it
    with monkeypatch.context() as half:
        half.setattr(store, "_stored_raw", lambda _key: None)  # one reading decides, not a second one that may fail
        key_places.note_at_start(store)
    assert dict(store.vault._conn.execute("SELECT key, value FROM vault_meta WHERE key LIKE 'place:%'")) == notes


def test_a_key_that_moves_into_the_vault_at_a_later_start_gets_its_address(store, monkeypatch):
    _save(store, _provider())
    store.vault._conn.execute("DELETE FROM vault_meta WHERE key LIKE 'place:%'")
    assert store.vault._conn.execute("UPDATE secrets SET name = 'not yet' WHERE name = ?", (PROVIDER,)).rowcount == 1
    with monkeypatch.context() as before:
        before.setattr(store, "get_all", lambda: {"providers": {"providers.list": [_provider()]}})  # its key is plain text still
        key_places.note_at_start(store)
    store.vault._conn.execute("UPDATE secrets SET name = ? WHERE name = 'not yet'", (PROVIDER,))
    key_places.note_at_start(store)
    assert store.vault.place_of(PROVIDER) == _place()


def test_a_vault_that_an_earlier_kazma_went_through_is_gone_through_once_more(store):
    store.set("tenant.space1.providers.list", [_provider()], category="providers")
    store.vault._conn.execute("DELETE FROM vault_meta WHERE key LIKE 'place:%'")
    store.vault._conn.execute("INSERT INTO vault_meta (key, value) VALUES ('places_noted', '2027-01-02')")
    key_places.note_at_start(store)
    assert store.vault.place_of("cfg:tenant.space1.providers.list.work.api_key") == _place()


def test_it_is_a_digest_and_travels_with_the_vault(store, tmp_path):
    _save(store, _provider())
    snapshot_copy(Path(store.vault._db_path), tmp_path / "copy.db")
    with closing(sqlite3.connect(tmp_path / "copy.db")) as db:
        rows = dict(db.execute("SELECT key, value FROM vault_meta"))
    assert rows[f"place:{PROVIDER}"] == _place() and len(_place()) == 64
    assert "relay.example" not in str(rows) and "made-up-key" not in str(rows)


def test_a_save_is_kept_when_its_address_cannot_be_written_down(store, monkeypatch, caplog):
    monkeypatch.setattr(store.vault, "note_places", lambda *_a, **_k: 1 / 0)
    with caplog.at_level(logging.WARNING, logger="kazma_core.config_store"):
        _save(store, _provider())
    assert store.get("providers.list")[0]["api_key"] == "made-up-key" and "may ask for that key again" in caplog.text
