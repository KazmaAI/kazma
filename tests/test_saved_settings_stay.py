"""Settings read by a fresh reader after the page reports success."""
from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from kazma_core.swarm import SwarmConfig, get_swarm_engine, registry
from kazma_core.swarm.config import WorkerConfig
from tests._secured_app import SECRET, VAULT_KEY, secured_app


def _owner(monkeypatch):
    return TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1",
                      headers={"x-kazma-secret": SECRET, "x-requested-with": "XMLHttpRequest"})


def test_microsoft_restart(tmp_path, monkeypatch):
    from kazma_core.backup import cloud_sync
    from kazma_core.security import vault
    from kazma_core.spaces import scope
    from kazma_skills.native.email_manager import oauth_ms, oauth_ms_browser
    from kazma_skills.native.email_manager.credentials import status_summary
    from kazma_ui.email_api import MsClientBody, ms_disconnect, ms_set_client
    from tests.test_cloud_sync import _install_mock_transport

    monkeypatch.setenv("KAZMA_VAULT_KEY", VAULT_KEY)
    key = "EMAIL_MS_TENANT_ID"
    monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EMAIL_MS_CLIENT_ID", "")
    path = str(tmp_path / "vault.db")
    store = vault.SecretVault(path)
    monkeypatch.setattr(vault, "get_vault", lambda: store)
    try:
        assert json.loads(ms_set_client(MsClientBody(client_id="sample-app", tenant_id="org")).body)["ok"]
        store.close()
        store = vault.SecretVault(path)
        monkeypatch.delenv(key, raising=False)
        assert oauth_ms._tenant() == oauth_ms_browser._tenant() == "org"
        with monkeypatch.context() as patch:
            patch.setattr(scope, "_enforced", True)
            for person in (("other", "member"), (scope.OWNER_SPACE_ID, scope.OWNER_ACCOUNT_ID)):
                with scope.bind_scope(*person):  # one app registration for every space
                    assert oauth_ms._tenant() == "org"

        with monkeypatch.context() as patch:
            patch.setenv("EMAIL_MS_ACCESS_TOKEN", "")
            patch.setenv("EMAIL_MS_REFRESH_TOKEN", "fake-refresh")
            captured = []
            _install_mock_transport(patch, lambda _: httpx.Response(200, json={"access_token": "fake"}), captured)
            assert asyncio.run(cloud_sync.OneDriveSync()._get_access_token()) == "fake"
            assert captured[0].url.path.startswith("/org/")

        monkeypatch.setenv(key, "operator")
        assert status_summary()["ms_tenant_fixed"]  # the page's field is closed, and says why
        answer = json.loads(ms_set_client(MsClientBody(client_id="sample-app", tenant_id="new")).body)
        assert answer["tenant_id"] == oauth_ms._tenant() == "operator"
        assert json.loads(ms_disconnect().body)["ok"]
        monkeypatch.delenv(key)
        assert oauth_ms_browser._tenant() == "new"  # it stays with the app's id
        assert not status_summary()["ms_tenant_fixed"]
    finally:
        store.close()


@pytest.mark.parametrize("action", ["edit", "remove", "tools"])
def test_yaml_restart(tmp_path, monkeypatch, action):
    path = tmp_path / "kazma.yaml"
    saved = tmp_path / "workers.json"
    read = SwarmConfig.from_yaml
    monkeypatch.setattr(SwarmConfig, "from_yaml", staticmethod(lambda _: read(path)))

    def restart(model, last):
        workers = [{"name": name, "type": "in_process", "model": model, "provider": "openai",
                    "capabilities": {"role": "writer", "tools": ["file_read"]}}
                   for name in ("chosen", "untouched", last)]
        path.write_text(json.dumps({"swarm": {"enabled": True, "workers": workers}}), encoding="utf-8")
        monkeypatch.setattr(registry, "_REGISTRY_SINGLETON", registry.WorkerRegistry(saved))
        return _owner(monkeypatch)

    owner = restart("first", "old")
    url = "/api/swarm/workers/chosen"
    change = {"tools": ["file_write"]} if action == "tools" else {
        "model": "edited", "provider": "anthropic", "system_prompt": "Be brief", "role": "editor", "expertise": ["news"]}
    answer = owner.delete(url) if action == "remove" else owner.put(url, json=change)
    assert answer.json()["status"] == "ok", answer.text
    if action == "tools":
        assert get_swarm_engine().get_worker("chosen").capabilities.tools == ["file_write"]
    if action == "remove":  # added again and removed again, it stays removed
        entries = registry.get_worker_registry()
        assert entries.update("chosen", initial=registry.WorkerEntry("chosen"), model="late") is None
        entries.register(registry.WorkerEntry("chosen"))
        assert entries.delete("chosen")
        row = json.loads(saved.read_text(encoding="utf-8"))[-1]
        assert (row["name"], row["enabled"]) == ("chosen", False)  # an older version keeps such a row
        assert registry.WorkerEntry.from_dict(row).to_dict() == row
    restart("second", "renamed")
    get = get_swarm_engine().get_worker
    assert get("untouched").model == "second" and get("renamed") and not get("old")
    if action == "remove":
        assert get("chosen") is None
    elif action == "edit":
        assert get("chosen").model == "edited"
        chosen = get("chosen")
        assert chosen.capabilities.tools == ["file_read"] and chosen.capabilities.expertise == ["news"]
        assert (chosen.provider, chosen.system_prompt, chosen.role) == ("anthropic", "Be brief", "editor")
    else:
        assert get("chosen").capabilities.tools == ["file_write"]


@pytest.mark.parametrize("content", ["[5, {}, {\"name\": \"odd\", \"tools\": 5}, {\"name\": \"good\"}]", "كاتب"])
def test_a_broken_worker_file(tmp_path, monkeypatch, caplog, content):
    """The workers of kazma.yaml run, and no row of the file is lost."""
    path, saved = tmp_path / "kazma.yaml", tmp_path / "workers.json"
    read = SwarmConfig.from_yaml
    monkeypatch.setattr(SwarmConfig, "from_yaml", staticmethod(lambda _: read(path)))
    path.write_text(json.dumps({"swarm": {"enabled": True, "workers": [
        {"name": "chosen", "type": "in_process", "model": "first"}]}}), encoding="utf-8")
    saved.write_bytes(content.encode("cp1256"))
    monkeypatch.setattr(registry, "_REGISTRY_SINGLETON", None)
    monkeypatch.setattr(registry, "default_registry_path", lambda: saved)
    monkeypatch.setattr(registry, "_DEFAULT_PATH", saved)
    owner = _owner(monkeypatch)
    assert get_swarm_engine().get_worker("chosen").model == "first"
    assert any("workers.json" in m for m in caplog.messages)
    if content.startswith("["):
        assert get_swarm_engine().get_worker("good")
        assert owner.put("/api/swarm/workers/chosen", json={"model": "edited"}).json()["status"] == "ok"
        assert json.loads(saved.read_text(encoding="utf-8"))[-3:] == json.loads(content)[:3]
        get_swarm_engine().add_worker(WorkerConfig(name="for-one-task", type="in_process"))
        assert owner.put("/api/swarm/workers/for-one-task", json={"model": "x"}).json()["status"] == "ok"
        assert registry.get_worker_registry().get("for-one-task") is None
    else:
        assert saved.read_bytes() == content.encode("cp1256")


def test_retention_override(monkeypatch):
    owner = _owner(monkeypatch)
    url = "/api/settings/backup/retention"
    assert owner.put(url, json={"retention": 0}).json()["status"] == "error"
    monkeypatch.setenv("KAZMA_BACKUP_RETENTION", "12")
    assert owner.get(url).json() == {"retention": 12, "overridden": True}
    refused = owner.put(url, json={"retention": 4}).json()
    assert refused["overridden"] and "KAZMA_BACKUP_RETENTION" in refused["error"]
    from pathlib import Path

    ui = Path(__file__).resolve().parents[1] / "kazma-ui" / "kazma_ui"
    page = (ui / "templates/settings.html").read_text(encoding="utf-8")
    assert page.count(':disabled="backupRetentionOverridden"') == 2
    assert "name='KAZMA_BACKUP_RETENTION'" in page and "name='EMAIL_MS_TENANT_ID'" in page
    assert ':disabled="emailStatus.ms_tenant_fixed"' in page
    script = (ui / "static/js/settings_ops.js").read_text(encoding="utf-8")
    assert "this.backupRetentionOverridden = !!d.overridden" in script


def test_settings_that_cannot_be_read_delete_no_backup(monkeypatch):
    from kazma_core import config_store
    from kazma_core.backup import universal

    monkeypatch.delenv("KAZMA_BACKUP_RETENTION", raising=False)
    monkeypatch.setattr(config_store, "get_config_store", Mock(side_effect=OSError("away")))
    assert universal._read_retention() == 3650 and universal.retention_setting() == (7, False)


@pytest.mark.parametrize("value, kept", [("0", 1), ("30 days", 7)])
@pytest.mark.parametrize("source", ["KAZMA_BACKUP_RETENTION", "backups.retention"])
def test_a_number_that_cannot_be_used_warns_once(tmp_path, monkeypatch, caplog, source, value, kept):
    from kazma_core import config_store
    from kazma_core.backup import universal

    monkeypatch.setattr(universal, "_retention_warned", False, raising=False)
    monkeypatch.delenv("KAZMA_BACKUP_RETENTION", raising=False)
    path = str(tmp_path / "settings.db")
    store = config_store.ConfigStore(path)
    if source == "backups.retention":
        store.set(source, value, category="backups")
    else:
        monkeypatch.setenv(source, value)
    store.close()
    store = config_store.ConfigStore(path)
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    try:
        with caplog.at_level(logging.WARNING):
            assert universal._read_retention() == universal._read_retention() == kept
        assert len([m for m in caplog.messages if source in m and str(kept) in m]) == 1
    finally:
        store.close()
