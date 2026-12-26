"""Compare asks each model through chat's own client. Vertex AI has a built-in model list."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
from kazma_core.config_store import ConfigStore
from kazma_core.model_registry import ModelRegistry
from kazma_core.providers import GEMINI_MODELS, get_base_url
from kazma_core.settings_manager import SettingsManager

_REAL_CLIENT = httpx.AsyncClient
_OPENAI_ROW = {"name": "openai", "base_url": get_base_url("openai"), "models": ["gpt-x"], "api_key": "openai-row"}


@pytest.fixture
def asked(monkeypatch):
    """Every request a provider gets. A model named "refused" gets HTTP 401."""
    for name in ("KAZMA_PROVIDER", "KAZMA_MODEL", "KAZMA_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ModelRegistry, "_default_provider_entries", lambda self: [])
    monkeypatch.setattr("kazma_core.model_registry_store.detect_gcp_project_id", lambda: "")
    monkeypatch.setattr("kazma_core.llm_provider.LLMProvider._egress_target", lambda self: None)
    requests: list[httpx.Request] = []

    def answer(request):
        requests.append(request)
        if b"refused" in request.content:
            return httpx.Response(401, json={"error": {"message": "no such key: chosen-key"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 3}})

    def client(*args, **kwargs):
        return _REAL_CLIENT(*args, **{**kwargs, "transport": httpx.MockTransport(answer)})

    monkeypatch.setattr("kazma_core.llm_provider.httpx.AsyncClient", client)
    return requests


def _manager(tmp_path, *rows):
    store = ConfigStore(db_path=str(tmp_path / "settings.db"), yaml_path=str(tmp_path / "none.yaml"))
    store.set("providers.list", list(rows))
    store.set("registry.active_provider", rows[0]["name"] if rows else "")
    for name, value in (("base_url", "https://owner.example/v1"), ("api_key", "generic"), ("model", "other")):
        store.set(f"llm.{name}", value)
    return SettingsManager(store)


@pytest.mark.parametrize("saved,sent", [("chosen-key", "chosen-key"), ("", "variable")])
async def test_compare_asks_each_model_at_its_provider(asked, monkeypatch, tmp_path, saved, sent):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "variable")
    row = {"name": "deepseek", "base_url": get_base_url("deepseek"), "models": ["one"], "api_key": saved}
    manager = _manager(tmp_path, row, _OPENAI_ROW)
    results = await manager.compare_models("sample", ["one", "openai:gpt-x"])
    assert not manager._registry._all_clients
    assert [(r["response"], r["tokens"]["total_tokens"]) for r in results] == [("ok", 3)] * 2
    assert [(str(r.url), r.headers["Authorization"]) for r in asked] == [
        (get_base_url("deepseek") + "/chat/completions", f"Bearer {sent}"),
        (get_base_url("openai") + "/chat/completions", "Bearer openai-row"),
    ]


async def test_compare_asks_azure_the_azure_way(asked, tmp_path):
    row = {"name": "azure", "base_url": "https://mine.openai.azure.com", "models": ["deployed"], "api_key": "azure-key"}
    results = await _manager(tmp_path, row).compare_models("sample", ["deployed"])
    assert results[0]["response"] == "ok"
    assert asked[0].url.path == "/openai/deployments/deployed/chat/completions"
    assert asked[0].url.params["api-version"]
    assert asked[0].headers["api-key"] == "azure-key" and "Authorization" not in asked[0].headers


async def test_compare_without_a_provider_uses_the_generic_profile(asked, tmp_path):
    results = await _manager(tmp_path).compare_models("sample", ["one"])
    assert results[0]["response"] == "ok"
    assert str(asked[0].url) == "https://owner.example/v1/chat/completions"
    assert asked[0].headers["Authorization"] == "Bearer generic"


async def test_compare_says_why_one_model_failed_and_asks_the_next(asked, tmp_path):
    row = {"name": "deepseek", "base_url": get_base_url("deepseek"), "models": ["refused", "one"], "api_key": "chosen-key"}
    failed, answered = await _manager(tmp_path, row).compare_models("sample", ["refused", "one"])
    assert "HTTP 401" in failed["error"] and "chosen-key" not in failed["error"]
    assert answered["response"] == "ok"


@pytest.mark.parametrize("fields", [
    {"google_mode": "vertex_ai", "api_key": "studio"},
    {"google_mode": "VERTEX_AI", "api_key": "studio"},
    {"google_mode": "vertex_ai", "base_url": "https://region.example", "models": ["old"]},
])
async def test_vertex_models_come_from_the_built_in_list(asked, tmp_path, fields):
    registry = ModelRegistry(_manager(tmp_path, {"name": "google", "base_url": "", **fields})._cs)
    with patch("httpx.AsyncClient", side_effect=AssertionError):
        result = await registry.discover("google")
    assert (result.source, result.models) == ("built_in", list(GEMINI_MODELS))
