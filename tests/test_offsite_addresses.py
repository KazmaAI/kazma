"""Only the uploader needs the sign-in inside a backup address."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kazma_core import config_store, settings_restore
from kazma_core.backup import cloud_sync, restic_repo as restic, universal
from kazma_core.migration.exporter import export_bundle
from kazma_core.migration.importer import ImportReport, _restore_settings
from kazma_core.observability import ops_alerts
from kazma_core.security import vault
from kazma_core.settings_validation import SettingRejected, validate_import_rows, validate_setting
from kazma_ui import i18n, settings
from kazma_ui.routes_direct.backup import register_backup_routes
from tests.test_migration_carries_no_revoked_state import _run

API = "/api/settings/backup/offsite"
URL = "https://alice:p%40ss@nas.test/folder"
OLD = "webdav:alice:p%40ss@nas.test/folder"
KEY = "backups.offsite.webdav.url"


@pytest.fixture
def site(monkeypatch, tmp_path):
    monkeypatch.setattr("kazma_core.paths.vault_db_path", lambda: str(tmp_path / "vault.db"))
    data = {KEY: URL, "backups.offsite.provider": "webdav", "backups.offsite.rclone_remote": OLD,
            "backups.offsite.s3.endpoint": URL, "backups.offsite.ftp.host": "ftp://alice@nas.test"}
    store = SimpleNamespace(get=data.get, batch_set=lambda items: data.update((k, v) for k, v, _ in items))
    store.get_all = lambda: {"backups": data.copy()}
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(vault, "get_vault", lambda: None)
    monkeypatch.setattr(vault, "vault_disabled", lambda: True)
    monkeypatch.setattr(cloud_sync, "_read_vault", lambda key: "")
    monkeypatch.setattr(universal, "_universal_dir", lambda: tmp_path)
    monkeypatch.setattr(universal, "_backup_progress", {})
    monkeypatch.setattr(universal, "_plain_copy_refused", lambda: "")
    app = FastAPI()
    app.include_router(settings.create_settings_router(None, store, None))
    register_backup_routes(SimpleNamespace(app=app))
    http = AsyncMock()
    http.__aenter__.return_value = http
    http.request.return_value = http.put.return_value = SimpleNamespace(status_code=200)
    monkeypatch.setattr(cloud_sync.httpx, "AsyncClient", lambda **kw: http)
    return TestClient(app), data, http


def test_form_and_test(site):
    client, data, http = site
    form = client.get(API).json()
    assert "alice" not in str(form) and "p%40ss" not in str(form)
    assert "alice" not in client.get("/api/settings").text
    shown = form["webdav"]["url"]
    assert "nas.test/folder" in shown and "****" in shown
    payload = dict(provider="webdav", webdav_url=shown, rclone_remote=form["rclone_remote"],
                   ftp_host=form["ftp"]["host"], s3_endpoint=form["s3"]["endpoint"])
    assert client.put(API, json=payload).status_code == 200
    assert data[KEY] == URL and data["backups.offsite.rclone_remote"] == OLD
    for address in (shown, URL.replace("nas.test", "new.test")):
        payload["webdav_url"] = address
        reply = client.post(API + "/test", json=payload).json()
        assert reply["ok"] and ".test/folder" in reply["message"] and "alice" not in str(reply)
        assert http.request.call_args.args[1] == data[KEY] == (URL if address == shown else address)


@pytest.mark.parametrize("lang,word", [("en", "password"), ("ar", "كلمة المرور")])
@pytest.mark.parametrize("provider,field", [("webdav", "webdav_url"), ("", "rclone_remote"), ("webdav", "locked")])
def test_changed_mask(site, monkeypatch, lang, word, provider, field):
    from kazma_core import host_programs

    client, data, http = site
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    monkeypatch.setattr(host_programs, "find", lambda name: pytest.fail("attempted rclone"))
    before = data.copy()
    payload = {"provider": provider, field: ("https://" if provider else "webdav:") + "****@new.test/folder"}
    if field == "locked":
        monkeypatch.setattr(vault, "vault_disabled", lambda: False)
        payload = dict(provider=provider, webdav_url="https://other.test")
    save = client.put(API, json=payload)
    test = client.post(API + "/test", json=payload).json()
    assert save.status_code == 400 and word in save.json()["detail"]
    assert ("Nothing was saved" if lang == "en" else "لم يُحفظ شيء") in save.json()["detail"]
    assert not test["ok"] and word in test["error"]
    assert data == before
    http.request.assert_not_called()


def test_history_and_status(site, tmp_path):
    client, _, _ = site
    for n, remote in enumerate((OLD, OLD.replace("alice:p%40ss", "alice"), URL.replace("https:", "http:"))):
        folder = tmp_path / str(n)
        folder.mkdir()
        row = {"offsite": {"ok": True, "remote": remote}}
        (folder / "manifest.json").write_text(json.dumps(row), encoding="utf8")
        universal._set_progress("done", result=row)
        status = client.get("/api/backup/status").text
        assert "nas.test/folder" in status and "alice" not in status
    rows = client.get("/api/backup/list").json()["backups"]
    assert len(rows) == 3 and "alice" not in str(rows)
    assert all("nas.test/folder" in row["cloud_remote"] for row in rows)


def test_upload_and_log(site, tmp_path, monkeypatch, caplog):
    _, _, http = site
    monkeypatch.setattr(universal, "_offsite_config", lambda: dict(enabled=True, provider="webdav",
                                                                  rclone_remote="", keep=0))
    archive = tmp_path / "copy.zip"
    archive.touch()
    monkeypatch.setattr(universal, "_zip_backup_dir", lambda dest: archive)
    with caplog.at_level(logging.INFO, logger=universal.__name__):
        result = universal._offsite_sync(tmp_path)
    assert result["ok"] and http.put.call_args.args[0].startswith(URL + "/")
    assert "nas.test/folder" in caplog.text and "alice" not in caplog.text
    assert "alice" not in result["remote"]

    # A provider returning a raw label must not affect the result or log.
    monkeypatch.setattr(cloud_sync.WebDAVSync, "upload_file", AsyncMock(return_value={"ok": True, "remote": OLD}))
    archive.touch()
    with caplog.at_level(logging.INFO, logger=universal.__name__):
        result = universal._offsite_sync(tmp_path)
    assert "alice" not in result["remote"] and "alice" not in caplog.text


def test_rclone_manifest(site, tmp_path, monkeypatch, caplog):
    import subprocess
    from unittest.mock import Mock

    from kazma_core.backup import neo4j_backup, rclone_policy

    client, _, _ = site
    monkeypatch.setattr(universal, "_backup_progress", {"phase": "idle"})
    monkeypatch.setattr(universal, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(universal, "selectable_databases", lambda data: [])
    monkeypatch.setattr(universal, "_copy_assets", lambda data, dest: [])
    monkeypatch.setattr(universal, "_copy_root_artifacts", lambda dest: {})
    monkeypatch.setattr(universal, "_pg_dump_state", lambda: None)
    monkeypatch.setattr(universal, "_snapshot_to_restic", lambda dest: None)
    monkeypatch.setattr(universal, "_alert_on_backup_gaps", lambda *args, **kw: False)
    monkeypatch.setattr(neo4j_backup, "export_graph", lambda dest: SimpleNamespace(as_dict=dict))
    monkeypatch.setattr(universal, "_offsite_config", lambda: dict(enabled=True, provider="", rclone_remote=OLD, keep=0))
    monkeypatch.setattr(universal, "_rclone_exe", lambda: "fake-rclone")
    monkeypatch.setattr(rclone_policy, "remote_env", lambda: {})
    runner = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", runner)
    with caplog.at_level(logging.INFO, logger=universal.__name__):
        summary = universal.perform_universal_backup(retention=1)
    assert runner.call_args.args[0][-1].startswith(OLD + "/")
    assert summary["offsite"]["ok"] and "alice" not in str(summary)
    manifest = (tmp_path / str(summary["timestamp"]) / "manifest.json").read_text(encoding="utf8")
    for text in (manifest, caplog.text, client.get("/api/backup/status").text):
        assert "nas.test/folder" in text and "alice" not in text and "p%40ss" not in text
    with monkeypatch.context() as patch:
        patch.setattr(universal, "_offsite_sync", lambda dest: {"ok": True, "remote": OLD})
        summary = universal.perform_universal_backup(retention=1)
        saved = (tmp_path / str(summary["timestamp"]) / "manifest.json").read_text(encoding="utf8")
        assert "nas.test/folder" in saved and "alice" not in saved
    runner.return_value = SimpleNamespace(returncode=1, stderr=f"cannot reach {OLD}")
    failed = universal._offsite_sync(tmp_path)
    assert not failed["ok"] and "alice" not in str(failed) and "alice" not in caplog.text


def test_address_table(site):
    client, data, _ = site
    cases = [
        ("https://alice:P@a#ss@nas.test/f", False, "https://****@nas.test/f"),
        ("https://to#ken@nas.test/f", False, "https://****@nas.test/f"),
        ("nas:5005/dav/me@work", False, None),
        ("drive:folder#1/me@work", True, None),
        ("drive:folder/me@work", True, None),
        ("me@work/backups", True, None),
        ("https://nas.test/dav/me@work", False, None),
        ("https://[::1]:5005/me@x", False, None),
        ("https://nas.test/f", False, None),
        ("drive:token@host", True, "drive:****@host"),
        ("https://git@host/f", False, None),
        ("secret:kazma", True, None),  # the name rclone's guide gives an encrypted remote
        ("https://nas.test/f?token=abc", False, "https://nas.test/f?token=****"),
        ("سالم:١٢٣/ab@nas.test/f", False, "****@nas.test/f"),
    ]
    for prefix in ("", "https://", "webdav:", "drive:https://"):
        for name in ("alice", "me@example.com"):
            for password in ("Pa#ss", "Pa/ss", "Pa?ss", "Pa ss", "1#23", "p" * 600):
                cases.append((f"{prefix}{name}:{password}@nas.test/f", prefix.endswith(":") or
                              prefix.startswith("drive:"), prefix + "****@nas.test/f"))
    for value, remote, expected in cases:
        if remote:
            shown = universal._display_remote(value)
        else:
            data[KEY] = value
            shown = client.get(API).json()["webdav"]["url"]
        assert shown == (expected or value), value


def test_switch_off(site):
    client, data, http = site
    payload = dict(provider="webdav", enabled=False, webdav_url="https://****@new.test", keep=3, webdav_username="bob",
                   webdav_password="new", s3_endpoint="https://****@s3.test", s3_access_key="new", s3_secret_key="new")
    assert not client.post(API + "/test", json=payload).json()["ok"]
    http.request.assert_not_called()
    assert client.put(API, json=payload).status_code == 200
    shown = client.get(API).json()
    assert not shown["enabled"] and shown["keep"] == 3 and data[KEY] == URL
    # The name and the password for the new server stay out with its address.
    assert not {"backups.offsite.webdav.username", "backups.offsite.s3.access_key"} & data.keys()


def test_folder_and_spaces(site):
    client, data, _ = site
    # FTP paths and S3 buckets are names, not login authorities.
    data.update({KEY: " " + URL + " ", "backups.offsite.ftp.path": "me@work/backups",
                 "backups.offsite.s3.bucket": "me@work"})
    shown = client.get(API).json()
    assert shown["ftp"]["path"] == "me@work/backups" and shown["s3"]["bucket"] == "me@work"
    for value in (shown["webdav"]["url"], URL.replace("p%40ss", "****")):
        assert client.put(API, json=dict(provider="webdav", webdav_url=value)).status_code == 200
        assert data[KEY].strip() == URL


def test_error_words():
    words = r"C:\Users\me@work\x: mailto:me@x.com"
    assert universal._copy_message(words) == words
    sign_in = "alice:" + "p" * 600 + "@nas.test/folder"
    repo = "rclone:webdav:" + sign_in
    message = restic._meaningful_error(json.dumps({"message": f"Fatal: {sign_in}"}), None, repo)
    assert "****@nas.test" in message and "alice" not in message
    record = restic.ResticResult(repo=repo, error=repo, skipped=repo).as_dict()
    assert {record[key] for key in ("repo", "error", "skipped")} == {"rclone:webdav:****@nas.test/folder"}
    folder = r"D:\me@work\restic"
    assert restic.ResticResult(repo=folder, error=folder).as_dict() == dict(ok=False, action="", repo=folder, error=folder)


def test_upload_label(site, tmp_path):
    import asyncio

    archive = tmp_path / "copy.zip"
    archive.touch()
    result = asyncio.run(cloud_sync.WebDAVSync().upload_file(archive, archive.name))
    assert "alice" not in result["remote"] and "nas.test/folder" in result["remote"]


def test_prune_errors(monkeypatch):
    import asyncio
    import subprocess

    monkeypatch.setattr(universal, "_rclone_exe", lambda: "fake")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stderr=OLD))
    for reply in (asyncio.run(universal._rclone_list_copies(OLD)),
                  asyncio.run(universal._rclone_delete_copy(OLD, "123/"))):
        assert "alice" not in reply["error"] and "nas.test" in reply["error"]


@pytest.mark.parametrize("remote", ["rclone:" + OLD, "s3:" + URL, "rclone:webdav:سالم:١٢٣@nas.test/folder"])
def test_repository_labels(remote, monkeypatch):
    error = f"cannot open {remote} ({remote.removeprefix('rclone:')})"
    run = Mock(return_value=SimpleNamespace(returncode=1, stderr=error, stdout=""))
    alert = Mock()
    monkeypatch.setattr(restic, "restic_available", lambda: True)
    monkeypatch.setattr(restic, "remote_writable", lambda repo: (True, ""))
    monkeypatch.setattr(restic, "child_env", lambda repo, password: {"RESTIC_REPOSITORY": repo})
    monkeypatch.setattr(restic.subprocess, "run", run)
    monkeypatch.setattr(ops_alerts, "alert", alert)
    result = restic._run(["check"], remote, "sample", action="check")
    assert run.call_args.kwargs["env"]["RESTIC_REPOSITORY"] == remote
    assert restic._repo_lock(remote) is not restic._repo_lock(remote.replace("alice", "bob").replace("سالم", "علي"))
    assert restic.alert_read_only_remote(remote, error)
    for text in (result.error, str(result.as_dict()), str(alert.call_args)):
        assert "****@nas.test/folder" in text
        assert not any(word in text for word in ("alice", "p%40ss", "سالم", "١٢٣"))


@pytest.fixture
def kept(site, monkeypatch, tmp_path, request):
    monkeypatch.setenv("KAZMA_VAULT_KEY", "test-only-not-a-secret")
    box = vault.SecretVault(db_path=str(tmp_path / "vault.db"))
    request.addfinalizer(box.close)
    monkeypatch.setattr(vault, "get_vault", lambda: box)
    connect = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(cloud_sync, "get_sync_provider", lambda name: SimpleNamespace(test_connection=connect))
    return site[0], site[1], connect


@pytest.mark.parametrize("lang,word", [("en", "password"), ("ar", "كلمة المرور")])
@pytest.mark.parametrize("provider,initial,same,other", [
    ("webdav", dict(url="https://nas.test"), dict(url="https://NAS.test:443/d", username="bob"),
     dict(url="http://nas.test/d")),
    ("webdav", dict(url="http://nas.test"), dict(url="http://NAS.test:80/d"), dict(url="http://other.test/d")),
    ("ftp", dict(host="nas.test"), dict(host="NAS.test", port=21, path="d"), dict(port=2121, host="nas.test")),
    ("ftp", dict(host="nas.test"), dict(username="bob"), dict(host="other.test")),
    ("s3", dict(endpoint="https://nas.test"), dict(bucket="b", region="us-west-1"), dict(endpoint="https://nas.test:8443")),
])
def test_server_and_password(kept, monkeypatch, lang, word, provider, initial, same, other):
    client, data, connect = kept
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    secret = "secret_key" if provider == "s3" else "password"
    key = f"backups.offsite.{provider}.{secret}"

    def form(fields, password=""):
        return {"provider": provider, f"{provider}_{secret}": password,
                **{f"{provider}_{k}": v for k, v in fields.items()}}

    for payload in (form(initial), form(initial, "first"), form(same)):
        assert client.put(API, json=payload).status_code == 200
    assert vault.retrieve_scoped(key) == "first"
    before = data.copy()
    save = client.put(API, json=form(other))
    test = client.post(API + "/test", json=dict(form(other, "****"), enabled=False)).json()
    assert save.status_code == 400 and word in save.json()["detail"]
    assert not test["ok"] and word in test["error"]
    connect.assert_not_called()
    assert data == before
    assert client.put(API, json=dict(form(other), enabled=False)).status_code == 200
    assert data == {**before, "backups.offsite.enabled": False}
    assert client.post(API + "/test", json=form(other, "second")).json()["ok"]
    connect.assert_awaited_once()
    assert vault.retrieve_scoped(key) == "second"
    assert all(data[f"backups.offsite.{provider}.{k}"] == str(v) for k, v in other.items())


def test_same_check_for_settings_and_import(saved):
    client, data = saved
    other = "https://elsewhere.test"
    with pytest.raises(SettingRejected, match="password"):
        validate_setting("backups", {"offsite": {"webdav": {"url": other}}})
    refused = []
    assert validate_import_rows([(KEY, other, "backups")], refused.append) == [] and refused == [KEY]
    backup = json.dumps({settings_restore.BACKUP_MARKER: 1, "settings": {KEY: other}})
    store = config_store.get_config_store()
    plan = settings_restore._plan_restore(backup, store)
    assert "with its password" in plan.refused[KEY] and not plan.writes
    row = {"key": KEY, "value": other}
    assert client.put("/api/settings", json=[row]).status_code == 400
    assert client.put("/api/settings/single", json=row).status_code == 400
    assert validate_setting(KEY, data[KEY])[0] == data[KEY]

    for before, keep in [(None, True), (other, True), ("https://NAS.test:443/d", False)]:
        entry = {"existed": before is not None, "before": before, "after": data[KEY]}
        data[settings_restore.UNDO_KEY] = json.dumps({"keys": {KEY: entry}})
        undo = settings_restore.undo(store, dry_run=True)["plan"]
        assert undo["kept_keys"] == ([KEY] if keep else [])
        assert undo["reverted"] == ([] if keep else [KEY])

    store._stored_raw = data.get
    data[KEY] = "vault://cfg:" + KEY
    store.get = lambda key: URL if key == KEY else data.get(key)
    plan = settings_restore._plan_restore(backup.replace(other, data[KEY]), store, vault_has=lambda _: True)
    assert KEY not in plan.refused and not plan.writes
    with pytest.raises(SettingRejected, match="password"):
        validate_setting(KEY, "vault://cfg:another")


def test_move_offsite(saved, tmp_path, monkeypatch):
    client, data = saved
    monkeypatch.setattr("kazma_core.paths.data_dir", lambda **kw: tmp_path)
    vars(config_store.get_config_store()).update(snapshot=lambda *_: {}, export_yaml=lambda: json.dumps(data))
    form = dict(webdav_url="https://second.test", ftp_host="files.test", ftp_port=2121,
                s3_endpoint="https://bucket.test", webdav_password="a", ftp_password="b", s3_secret_key="c")
    monkeypatch.setattr("kazma_core.spaces.scope._enforced", True)
    assert client.put(API, json=form).status_code == 200
    for name in ("good", "changed", "older"):
        if name == "older":
            vault.get_vault()._conn.execute("UPDATE secrets SET metadata = '{}'")
            del data["backups.offsite.ftp.port"], data["backups.offsite.s3.endpoint"]
        export_bundle(tmp_path / (name + ".zip"), include_assets=False)
        result = _run(f"""
            import json
            from kazma_core.migration.importer import import_bundle
            from kazma_core.backup.cloud_sync import _read_config, _read_vault
            from kazma_core.config_store import get_config_store
            get_config_store().batch_set([("backups.offsite." + k, "9", "backups") for k in ("ftp.port", "s3.endpoint")])
            r = import_bundle("{name}.zip", server_stopped=True)
            print(json.dumps([r.ok, r.errors, r.ok and
                [_read_config("backups.offsite." + k, "") for k in ("webdav.url","ftp.host","ftp.port","s3.endpoint")] +
                [_read_vault("backups.offsite." + k) for k in ("webdav.password","ftp.password","s3.secret_key")]]))
        """, tmp_path / name, tmp_path)
        assert (tmp_path / name / "vault.db").exists() == (name != "changed")
        if name == "changed":
            assert not result[0] and KEY in str(result[1])
        else:
            assert result == [True, [], [data[KEY], "files.test", *(("2121", "https://bucket.test") if name == "good" else ("21", "")), "a", "b", "c"]]
        data[KEY] = "https://elsewhere.test"


@pytest.fixture
def saved(kept):
    assert kept[0].put(API, json=dict(provider="webdav", webdav_url="https://nas.test", webdav_password="a")).status_code == 200
    return kept[:2]


def test_legacy_move(saved, tmp_path, monkeypatch):
    _, data = saved
    other, pointer = "https://other.test", "vault://cfg:" + KEY
    for own, address in [(True, URL), (False, URL), (False, other), (True, other), (True, pointer), (True, None)]:
        data.pop(KEY, None)
        if address is None:
            monkeypatch.setattr("kazma_core.settings_validation._offsite_rows", Mock(side_effect=OSError))
        (tmp_path / "config.yaml").write_text(json.dumps({KEY: address or URL}))
        report = ImportReport()
        _restore_settings(tmp_path, SimpleNamespace(has_file=lambda f: own and f == "data/vault.db"), report, print)
        ok = own and address in (URL, pointer)
        assert bool(report.errors) != ok and data.get(KEY) == (address if ok else None) and data["backups.offsite.s3.endpoint"] == URL
        assert ok or ("then import again" if not own else KEY if address else "could not check") in str(report.errors)


@pytest.mark.parametrize("state", ["none", "wrong", "locked"])
def test_inaccessible_password(saved, tmp_path, monkeypatch, state, request):
    client, data = saved
    monkeypatch.setenv("KAZMA_VAULT_KEY", "different" if state == "wrong" else "")
    box = vault.SecretVault(str(tmp_path / "vault.db")) if state == "wrong" else None
    monkeypatch.setattr(vault, "get_vault", lambda: box)
    monkeypatch.setattr(vault, "vault_disabled", lambda: state == "none")
    if box:
        request.addfinalizer(box.close)
    reply = client.put(API, json=dict(webdav_url="https://other.test"))
    assert reply.status_code == 400 and reply.json()["detail"] and data[KEY] == "https://nas.test"
