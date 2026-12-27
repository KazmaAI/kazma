"""Settings read by a fresh reader after the page reports success."""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from kazma_core.swarm import SwarmConfig, get_swarm_engine, registry
from tests._secured_app import SECRET, VAULT_KEY, secured_app


def _owner(monkeypatch):
    return TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1",
                      headers={"x-kazma-secret": SECRET, "x-requested-with": "XMLHttpRequest"})


def test_microsoft_restart(tmp_path, monkeypatch):
    from kazma_core.backup import cloud_sync
    from kazma_core.security import vault
    from kazma_core.spaces import scope
    from kazma_skills.native.email_manager import oauth_ms, oauth_ms_browser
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
        answer = json.loads(ms_set_client(MsClientBody(client_id="sample-app", tenant_id="new")).body)
        assert answer["tenant_id"] == oauth_ms._tenant() == "operator"
        assert json.loads(ms_disconnect().body)["ok"]
        monkeypatch.delenv(key)
        assert oauth_ms_browser._tenant() == "new"  # it stays with the app's id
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
    change = {"tools": ["file_write"]} if action == "tools" else {"model": "edited"}
    answer = owner.delete(url) if action == "remove" else owner.put(url, json=change)
    assert answer.json()["status"] == "ok", answer.text
    if action == "tools":
        assert get_swarm_engine().get_worker("chosen").capabilities.tools == ["file_write"]
    restart("second", "renamed")
    get = get_swarm_engine().get_worker
    assert get("untouched").model == "second" and get("renamed") and not get("old")
    if action == "remove":
        assert get("chosen") is None
    elif action == "edit":
        assert get("chosen").model == "edited"
        assert get("chosen").capabilities.tools == ["file_read"]
    else:
        assert get("chosen").capabilities.tools == ["file_write"]


def test_retention_override(monkeypatch):
    owner = _owner(monkeypatch)
    url = "/api/settings/backup/retention"
    assert owner.put(url, json={"retention": 0}).json()["status"] == "error"
    monkeypatch.setenv("KAZMA_BACKUP_RETENTION", "12")
    assert owner.get(url).json() == {"retention": 12, "overridden": True}
    assert owner.put(url, json={"retention": 4}).json()["overridden"]
    from pathlib import Path

    from kazma_ui.i18n.catalog.settings import TRANSLATIONS

    ui = Path(__file__).resolve().parents[1] / "kazma-ui" / "kazma_ui"
    page = (ui / "templates/settings.html").read_text(encoding="utf-8")
    assert page.count(':disabled="backupRetentionOverridden"') == 2
    assert "settings.backup_retention_env" in page
    script = (ui / "static/js/settings_ops.js").read_text(encoding="utf-8")
    assert "this.backupRetentionOverridden = !!d.overridden" in script

    for language in ("en", "ar"):
        assert "KAZMA_BACKUP_RETENTION" in TRANSLATIONS["settings.backup_retention_env"][language]


@pytest.mark.parametrize("source", ["KAZMA_BACKUP_RETENTION", "backups.retention"])
def test_zero_warns_once(tmp_path, monkeypatch, caplog, source):
    from kazma_core import config_store
    from kazma_core.backup import universal

    monkeypatch.setattr(universal, "_retention_warned", False, raising=False)
    monkeypatch.delenv("KAZMA_BACKUP_RETENTION", raising=False)
    path = str(tmp_path / "settings.db")
    store = config_store.ConfigStore(path)
    if source == "backups.retention":
        store.set(source, 0, category="backups")
    else:
        monkeypatch.setenv(source, "0")
    store.close()
    store = config_store.ConfigStore(path)
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    try:
        with caplog.at_level(logging.WARNING):
            assert universal._read_retention() == universal._read_retention() == 1
        assert len([m for m in caplog.messages if source in m and "1" in m]) == 1
    finally:
        store.close()
