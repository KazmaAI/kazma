"""Settings exports, restore and sign-in retention for MCP lists."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from kazma_core import config_store, paths, settings_restore
from kazma_core.mcp import oauth
from kazma_core.mcp_servers_store import forget_unused_logins
from kazma_core.spaces.space_data import space_settings
from kazma_core.support import problem_report
from kazma_ui import i18n
from tests.test_mcp_oauth_order import _old_row
from tests.test_settings_restore import client, store  # noqa: F401

TOKEN = "madeupvioletpebble"
CUT = '[{"name":"notes","env":{"API_KEY":"' + TOKEN
RESTORE = "/api/settings/system/restore"
KEY = "mcp.servers"
REMOVED = "tenant.family.mcp.removed_servers"


def test_settings_and_exports_mark_unreadable_lists(store, client, monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    _old_row(store, KEY, CUT, raw=True)
    _old_row(store, REMOVED, CUT)
    store.set("agent.language", "ar")
    answer = client.get("/api/settings")
    assert answer.status_code == 200
    assert TOKEN not in answer.text
    for key in (KEY, REMOVED):
        marker = answer.json()["general"][key]
        assert marker == "unreadable"
        assert store.get_category("general")[key] == store.mcp_rows()[key] == marker
        assert store.get(key) == store.snapshot(key).get(key) == marker
    assert store.get("mcp")["servers"] == "unreadable"
    assert space_settings("family", [])[REMOVED]["value"] == "unreadable"
    assert TOKEN not in store.export_yaml()
    for url in ("/api/settings/system/backup", "/api/settings/export?format=json"):
        backup = client.get(url)
        assert backup.status_code == 200 and TOKEN not in backup.text
        doc = yaml.safe_load(backup.text)
        assert doc["settings"] == {"agent.language": "ar"}
        assert set(doc["omitted_unreadable"]) == {KEY, REMOVED}
    assert store._stored_row(KEY)[0] == CUT
    assert not forget_unused_logins({"notes"}, store)
    assert TOKEN not in caplog.text
    log = tmp_path / "test.log"
    log.write_text("test ERROR fixture\n" + caplog.text, encoding="utf-8")
    monkeypatch.setattr(paths, "data_dir", lambda **_: tmp_path)
    monkeypatch.setattr(problem_report, "_readiness", lambda port: {})
    monkeypatch.setattr(problem_report, "_install_parts", lambda: {})
    monkeypatch.setattr(problem_report, "_problems", lambda: [])
    report = problem_report.collect("", log=log)
    saved = problem_report._save(report, "test")
    assert report["recent_errors"] and TOKEN not in Path(saved.saved).read_text(encoding="utf-8")


def test_a_list_with_an_unnamed_entry_keeps_its_servers(store, client, monkeypatch):
    from kazma_core.mcp_servers_store import list_mcp_servers

    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    rows = [{"name": "notes"}, {"command": ["npx"]}, None, {"name": "mail"}]
    _old_row(store, KEY, json.dumps(rows))
    assert [s["name"] for s in list_mcp_servers(yaml_path=store._yaml_path)] == ["notes", "mail"]
    assert json.loads(store.get_all()["general"][KEY]) == rows
    assert KEY in yaml.safe_load(client.get("/api/settings/system/backup").text)["settings"]


def test_a_broken_file_is_named_by_line_only(store, caplog):
    from kazma_core.config_loader import load_merged_yaml

    store._yaml_path.write_text("agent: {}\nkey: *" + TOKEN, encoding="utf-8")
    load_merged_yaml(store._yaml_path)
    assert "ComposerError at line 2" in caplog.text and TOKEN not in caplog.text


def test_an_unchanged_update_leaves_the_stored_list_intact(store):
    _old_row(store, KEY, CUT, raw=True)
    assert store.atomic_update(KEY, lambda value: value) == "unreadable"
    assert store._stored_row(KEY)[0] == CUT


def test_postgres_keeps_other_rows(store, monkeypatch):
    pool = Mock()
    pool.execute.return_value = [
        dict(key=KEY, value=CUT, category="mcp"),
        dict(key=REMOVED, value=json.dumps(CUT), category="mcp"),
        dict(key="mcp.enabled", value="true", category="mcp"),
    ]
    monkeypatch.setattr(store, "_use_postgres", lambda: True)
    monkeypatch.setattr(store, "_pg_pool", lambda: pool)
    lists = {KEY: "unreadable", REMOVED: "unreadable"}
    assert store.get_all()["mcp"] == store.get_category("mcp") == {**lists, "mcp.enabled": True}
    assert store.mcp_rows() == lists
    assert TOKEN not in settings_restore.backup_text(store)


def _apply(client, rows):
    data = {settings_restore.BACKUP_MARKER: 1, "settings": {**rows, "agent.language": "ar"}}
    preview = client.post(RESTORE + "?dry_run=true", json=data)
    assert preview.status_code == 200 and TOKEN not in preview.text
    plan = preview.json()["plan"]
    done = client.post(RESTORE, params={"expect": plan["digest"]}, json=data)
    assert done.status_code == 200, done.text
    waiting = {"expect": plan["waiting_digest"], "yes": [one["key"] for one in plan["waiting"]]}
    return client.post(RESTORE, params=waiting, json=data) if waiting["yes"] else done


def test_restore_replaces_only_readable_input_and_undo_keeps_it(store, client, monkeypatch, caplog):
    _old_row(store, KEY, CUT, raw=True)
    _old_row(store, REMOVED, CUT, raw=True)
    clear = Mock(return_value=True)
    monkeypatch.setattr(oauth, "clear_oauth", clear)
    rows = {KEY: json.dumps([{"name": "notes"}]), REMOVED: ["old"]}
    done = _apply(client, rows)
    assert done.status_code == 200 and done.json()["restored"] == 2
    clear.assert_not_called()
    assert TOKEN not in done.text + caplog.text + repr(store.get_all())
    undo = client.get(RESTORE + "/undo").json()["plan"]
    assert undo["reverted"] == ["agent.language"]
    assert client.post(RESTORE + "/undo", params={"expect": undo["digest"]}).status_code == 200
    assert store.mcp_rows() == rows


@pytest.mark.parametrize("damaged", [CUT, [{"name": "notes"}, {"command": ["npx"]}]])
def test_restore_refuses_damaged_items_only(store, client, damaged):
    done = _apply(client, {KEY: damaged, REMOVED: "unreadable"})
    assert done.status_code == 200 and TOKEN not in done.text
    assert set(done.json()["plan"]["refused"]) == {KEY, REMOVED}
    assert store.get("agent.language") == "ar" and not store.mcp_rows()


def test_omitted_list_leaves_the_other_list_restorable(store, client, monkeypatch):
    _old_row(store, KEY, CUT, raw=True)
    clear = Mock(return_value=True)
    monkeypatch.setattr(oauth, "clear_oauth", clear)
    done = _apply(client, {"mcp.removed_servers": ["old"]})
    assert done.status_code == 200 and done.json()["restored"] == 1
    assert store._stored_row(KEY)[0] == CUT
    assert store.get("mcp.removed_servers") == ["old"]
    clear.assert_not_called()


def test_restore_keeps_the_server_when_its_key_needs_reentry(store, client):
    _old_row(store, KEY, CUT, raw=True)
    rows = [{"name": "notes", "env": {"API_KEY": "****"}}]
    done = _apply(client, {KEY: json.dumps(rows)})
    assert done.status_code == 200
    assert json.loads(store.get(KEY)) == [{"name": "notes", "env": {}}]
    assert done.json()["plan"]["keys_to_reenter"] == ["mcp.servers:notes.env.API_KEY"]


def _secret_command():
    return [{"name": "notes", "command": ["npx", "notes", f"--api-key={TOKEN}"]}, {"name": "mail"}]


@pytest.mark.parametrize("text", [True, False])
@pytest.mark.parametrize("now", ["same", "gone", "damaged"])
def test_a_key_hidden_in_a_command_never_stops_a_restore(store, client, now, text):
    saved = json.dumps(_secret_command()) if text else _secret_command()
    _old_row(store, KEY, saved)
    rows = yaml.safe_load(client.get("/api/settings/system/backup").text)["settings"]
    assert "****" in str(rows[KEY]) and TOKEN not in str(rows)
    if now == "gone":
        store.delete(KEY)
    elif now == "damaged":
        _old_row(store, KEY, CUT, raw=True)
    done = _apply(client, rows)
    assert done.status_code == 200, done.text
    assert store.get("agent.language") == "ar"
    if now == "same":
        assert store.get(KEY) == saved and done.json()["plan"]["changed"] == ["agent.language"]
        return
    held = store.get(KEY)
    assert (json.loads(held) if text else held) == [{"name": "notes"}, {"name": "mail"}]
    assert done.json()["plan"]["keys_to_reenter"] == ["mcp.servers:notes.command"]


@pytest.mark.parametrize("text", [True, False])
def test_hidden_keys_leave_a_list_with_an_unnamed_entry_as_it_is(store, client, text):
    held = json.dumps([{"name": "notes", "env": {"API_KEY": TOKEN}}, {"command": ["npx"]}])
    _old_row(store, KEY, held)
    rows = [{"name": "notes", "env": {"API_KEY": "****"}}]
    done = _apply(client, {KEY: json.dumps(rows) if text else rows})
    assert done.status_code == 200, done.text
    assert store.get("agent.language") == "ar" and store.get(KEY) == held


def test_a_setting_saved_without_a_category_is_restored(store, client):
    store.set("agent.language", "en", category="")
    assert _apply(client, {}).status_code == 200
    assert store.get("agent.language") == "ar"


@pytest.mark.parametrize(("lang", "word"), [("en", "list"), ("ar", "قائمة")])
def test_restore_refusal_names_the_list_before_writing(store, client, monkeypatch, lang, word):
    i18n.set_install_language(lang)
    monkeypatch.setattr(store, "mcp_rows", Mock(side_effect=OSError(TOKEN)))
    response = _apply(client, {KEY: [{"name": "notes"}]})
    assert response.status_code == 400 and TOKEN not in response.text
    assert word in response.json()["detail"] and "MCP" in response.json()["detail"]
    assert "mcp" not in store.get_all() and store.get("agent.language") == "ar"


def test_sign_ins_follow_the_merged_files(store, monkeypatch, caplog):
    store._yaml_path.write_text("mcp: {servers: [{name: shipped}]}", encoding="utf-8")
    local = store._yaml_path.with_name("kazma.local.yaml")
    local.write_text("mcp: {servers: [{name: local}]}", encoding="utf-8")
    clear = Mock(return_value=True)
    monkeypatch.setattr(oauth, "clear_oauth", clear)
    assert forget_unused_logins({"local", "shipped"}, store)
    clear.assert_called_once_with("shipped", store=store)
    clear.reset_mock()
    local.write_text("mcp: [\n" + TOKEN, encoding="utf-8")
    assert not forget_unused_logins({"local"}, store)
    store.batch_set([(KEY, [{"name": "notes"}], "mcp")], reviewed={})
    assert store.get(KEY) == [{"name": "notes"}]
    clear.assert_not_called()
    assert "sign-in" in caplog.text and TOKEN not in caplog.text
