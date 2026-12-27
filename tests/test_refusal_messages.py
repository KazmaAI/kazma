"""MCP and backup routes must answer the refusal's sentence even if its exception text changes."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.errors import refusal_message, refused_sentence
from kazma_core.mcp.oauth import MCPOAuthError
from kazma_core.settings_validation import SettingRejected
from kazma_ui.mcp_ui import create_mcp_router
from kazma_ui.settings import create_settings_router


@pytest.mark.parametrize("refusal", [MCPOAuthError, SettingRejected])
def test_refusal_keeps_its_sentence(refusal) -> None:
    sentence = "Check the address."
    error = refusal(sentence)
    assert error.message == sentence
    assert str(error) == sentence
    assert refusal_message(error) == sentence


@pytest.fixture
def client():
    """Run both buttons through their real routers without starting a server."""
    agent = MagicMock()
    agent.tools._mcp = None
    agent.get_mcp_servers_config.return_value = [{"name": "demo", "transport": "http", "url": "invalid"}]
    app = FastAPI()
    app.include_router(create_mcp_router(agent, MagicMock()))
    app.include_router(create_settings_router(agent, MagicMock(), MagicMock()))
    with TestClient(app) as session:
        yield session


def test_sign_in_answers_the_refusal_even_when_exception_text_differs(client, monkeypatch) -> None:
    monkeypatch.setattr(MCPOAuthError, "__str__", lambda self: "internal diagnostic")
    answer = client.post("/api/mcp/servers/demo/oauth/start")
    assert answer.status_code == 200
    assert answer.json() == {"status": "error", "error": "The MCP server's address is not an http(s) URL"}


def test_backup_answers_the_refusal_even_when_exception_text_differs(client, monkeypatch) -> None:
    monkeypatch.setattr(SettingRejected, "__str__", lambda self: "internal diagnostic")
    form = {"provider": "s3", "keep": -1}
    sentence = "backups.offsite.keep must be 0 (keep every copy) or more"
    offsite = client.post("/api/settings/backup/offsite/test", json=form)
    assert offsite.status_code == 200
    assert offsite.json() == {"ok": False, "error": sentence}
    saved = client.put("/api/settings/backup/offsite", json=form)
    assert saved.status_code == 400
    assert saved.json() == {"detail": sentence}


def test_local_retention_answers_the_refusal_even_when_exception_text_differs(client, monkeypatch) -> None:
    monkeypatch.setattr(SettingRejected, "__str__", lambda self: "internal diagnostic")
    local = client.put("/api/settings/backup/retention", json={"retention": 0})
    assert local.status_code == 200
    assert local.json() == {
        "status": "error", "error": "The number of backups to keep must be a whole number, 1 or more (at most 1000000)",
    }


def test_nested_setting_preserves_the_original_refusal(client, monkeypatch) -> None:
    """The parent validator also catches ValueError, the base of SettingRejected."""
    monkeypatch.setattr(SettingRejected, "__str__", lambda self: "internal diagnostic")
    answer = client.put("/api/settings/single", json={"key": "memory", "value": {"tenant_mode": "wrong"}})
    assert answer.status_code == 400
    assert answer.json() == {
        "detail": "Memory is kept per space now. The per-platform and per-user modes are retired: "
                  "only 'shared' can be saved.",
    }


@pytest.mark.parametrize("missing", [None, MCPOAuthError, SettingRejected])
def test_both_buttons_redact_and_bound_the_public_field(client, monkeypatch, missing) -> None:
    """Returning exc.message directly would expose the path and the entire long message."""
    sentence = "Check /home/demo/kazma-data/state.db " + "x" * 500
    sign_in_error = MCPOAuthError(sentence)
    backup_error = SettingRejected(sentence)
    # Simulate a wrapper changing the exception text, then remove one field at a time.
    for error in (sign_in_error, backup_error):
        error.args = ("internal diagnostic",)
        if type(error) is missing:
            del error.message
    monkeypatch.setattr("kazma_core.mcp.oauth.start_oauth_flow", AsyncMock(side_effect=sign_in_error))
    monkeypatch.setattr("kazma_ui.settings.validate_setting", Mock(side_effect=backup_error))
    sign_in = client.post("/api/mcp/servers/demo/oauth/start")
    backup = client.post("/api/settings/backup/offsite/test", json={"provider": "s3", "keep": 1})
    local = client.put("/api/settings/backup/retention", json={"retention": 1})
    expected = ("Check <redacted> " + "x" * 500)[:300]
    assert sign_in.json() == {"status": "error", "error": refused_sentence() if missing is MCPOAuthError else expected}
    assert backup.json() == {"ok": False, "error": refused_sentence() if missing is SettingRejected else expected}
    assert local.json() == {"status": "error", "error": refused_sentence() if missing is SettingRejected else expected}
