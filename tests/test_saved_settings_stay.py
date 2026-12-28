"""Settings read by a fresh reader after the page reports success."""
from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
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

        for organization in ("org", "operator"):  # OneDrive reads the same one, the variable first
            with monkeypatch.context() as patch:
                if organization == "operator":
                    patch.setenv(key, organization)
                patch.setenv("EMAIL_MS_ACCESS_TOKEN", "")
                patch.setenv("EMAIL_MS_REFRESH_TOKEN", "fake-refresh")
                captured = []
                _install_mock_transport(patch, lambda request: httpx.Response(
                    401 if request.url.host.startswith("graph") else 200, json={"access_token": "fake"}), captured)
                assert asyncio.run(cloud_sync.OneDriveSync()._get_access_token()) == "fake"
                assert captured[-1].url.path.startswith(f"/{organization}/")

        monkeypatch.setenv(key, "operator")
        assert status_summary()["ms_tenant_fixed"]  # the page's field is closed, and says why
        answer = json.loads(ms_set_client(MsClientBody(client_id="sample-app", tenant_id="operator")).body)
        assert answer["tenant_id"] == oauth_ms._tenant() == "operator"
        assert json.loads(ms_disconnect().body)["ok"]
        monkeypatch.delenv(key)
        assert oauth_ms_browser._tenant() == "org"  # what was typed before the variable is kept
        assert not status_summary()["ms_tenant_fixed"]
    finally:
        store.close()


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
    assert ':disabled="!!emailStatus.ms_tenant_fixed"' in page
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
