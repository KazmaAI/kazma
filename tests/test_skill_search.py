"""A failed Skills search is distinct from an empty result."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from kazma_ui.skills_ui import create_skills_router

    app = FastAPI()
    app.include_router(create_skills_router(SimpleNamespace(), Jinja2Templates(directory=".")))
    return TestClient(app)


@pytest.mark.parametrize("status,headers,body,error", [
    (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "reset"}, {}, "rate_limited"),
    (429, {"Retry-After": "25"}, {}, "rate_limited"),
    (429, {}, {}, "rate_limited"),
    (500, {}, {}, "failed"),
    (403, {"Retry-After": "25"}, {}, "rate_limited"),
    (403, {}, {"message": "You have exceeded a secondary RATE LIMIT. fake-private"}, "rate_limited"),
    (403, {}, {}, "failed"),
    (429, {"Retry-After": "Sun, 27 Dec 2026 18:00:00 GMT", "X-RateLimit-Reset": "9"}, {}, "rate_limited"),
    (429, {"X-RateLimit-Reset": "9999999999"}, {}, "rate_limited"),
    (401, {}, {}, "failed"),
    (200, {}, {"items": [], "incomplete_results": True}, "failed"),
    (200, {}, {"items": [{"name": "a"}]}, "failed"),
    (200, {}, None, "failed"),
    (200, {}, {}, "failed"),
    (0, {}, {}, "unreachable"),
    (200, {}, {"items": []}, ""),
    (200, {}, {"items": [{"full_name": "a/b"}]}, ""),
])
def test_marketplace(client, monkeypatch, caplog, status, headers, body, error):
    from kazma_core.agent_skills.tools import search_agent_skills

    def reply(request):
        if not status:
            raise httpx.ReadTimeout("fake-private")
        if body is None:
            return httpx.Response(status, text="fake-private")
        if headers.get("X-RateLimit-Reset") == "reset":
            headers["X-RateLimit-Reset"] = str(int(time.time()) + 25)
        return httpx.Response(status, headers=headers, json=body or {"message": "fake-private"})

    monkeypatch.setattr("kazma_core.spaces.connected_accounts.owners_environment", lambda key: "fake-private")
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(reply), **kw))
    response = client.get("/api/skills/marketplace/search?q=tide")
    tool = asyncio.run(search_agent_skills("tide"))
    assert "fake-private" not in response.text + caplog.text + tool
    if error:
        assert response.status_code == (429 if error == "rate_limited" else 502)
        assert response.json()["error"] == error
        assert tool.startswith("Error:") and (f"(HTTP {status})" if status >= 400 else " failed (") in tool
        assert response.json().get("retry_after", 0) in ((24, 25) if "25" in headers.values() or status == 403 and "X-RateLimit-Reset" in headers else (0,))
        assert ("GITHUB_TOKEN" in caplog.text) == (status == 401)
    else:
        assert response.status_code == 200
        assert [r["name"] for r in response.json()] == [i["full_name"] for i in body["items"]]
        assert ("a/b" if body["items"] else "No matching") in tool


def test_hub_failure(client, monkeypatch, caplog):
    hub = AsyncMock()
    hub.search.side_effect = RuntimeError("fake-private")
    monkeypatch.setattr("kazma_core.hub.registry.KazmaHub", lambda: hub)
    response = client.get("/api/skills/hub/search?q=tide")
    assert response.status_code == 502 and response.json()["error"] == "failed"
    assert "fake-private" not in response.text + caplog.text
    hub.close.assert_awaited_once()
