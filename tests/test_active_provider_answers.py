"""Compare asks each model at its own provider, once. Vertex AI has a built-in model list."""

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
    """Every request a provider gets. A model named "refused" gets HTTP 401, "cut" half an answer."""
    for name in ("KAZMA_PROVIDER", "KAZMA_MODEL", "KAZMA_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ModelRegistry, "_default_provider_entries", lambda self: [])
    monkeypatch.setattr("kazma_core.model_registry_store.detect_gcp_project_id", lambda: "")
    monkeypatch.setattr("kazma_core.llm_provider.LLMProvider._egress_target", lambda self: None)
    requests: list[httpx.Request] = []

    def answer(request):
        requests.append(request)
        if b"refused" in request.content:
            sent = request.headers["Authorization"].removeprefix("Bearer ")
            return httpx.Response(401, json={"error": {"message": f"Invalid credential {sent}"}})
        choice = {"message": {"content": "ok"}, "finish_reason": "length" if b"cut" in request.content else "stop"}
        return httpx.Response(200, json={"choices": [choice], "usage": {"total_tokens": 3}})

    def client(*args, **kwargs):
        return _REAL_CLIENT(*args, **{**kwargs, "transport": httpx.MockTransport(answer)})

    monkeypatch.setattr("kazma_core.llm_provider.httpx.AsyncClient", client)
    return requests


def _manager(tmp_path, *rows, active=None, generic="generic"):
    store = ConfigStore(db_path=str(tmp_path / "settings.db"), yaml_path=str(tmp_path / "none.yaml"))
    store.set("providers.list", list(rows))
    store.set("registry.active_provider", active or (rows[0]["name"] if rows else ""))
    for name, value in (("base_url", "https://owner.example/v1"), ("api_key", generic), ("model", "other")):
        store.set(f"llm.{name}", value)
    return SettingsManager(store)


@pytest.mark.parametrize("saved,sent", [("chosen-key", "chosen-key"), ("", "variable")])
async def test_compare_asks_each_model_at_its_provider(asked, monkeypatch, tmp_path, saved, sent):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "variable")
    row = {"name": "deepseek", "base_url": get_base_url("deepseek"), "models": ["one"], "api_key": saved}
    manager = _manager(tmp_path, row, _OPENAI_ROW)
    results = await manager.compare_models("sample", ["one", "openai:other", "gpt-x"])
    assert not manager._registry._all_clients
    assert [(r["response"], r["tokens"]["total_tokens"]) for r in results] == [("ok", 3)] * 3
    openai = (get_base_url("openai") + "/chat/completions", "Bearer openai-row")
    assert [(str(r.url), r.headers["Authorization"]) for r in asked] == [
        (get_base_url("deepseek") + "/chat/completions", f"Bearer {sent}"), openai, openai,
    ]


@pytest.mark.parametrize("key", ["openai-row", ""])
@pytest.mark.parametrize("active,model", [("deepseek", "openai:gpt-x"), ("openai", "listed-nowhere")])
async def test_compare_asks_nobody_in_place_of_a_provider_that_is_off(asked, tmp_path, active, model, key):
    row = {"name": "deepseek", "base_url": get_base_url("deepseek"), "models": ["one"], "api_key": "deepseek-row"}
    manager = _manager(tmp_path, row, {**_OPENAI_ROW, "api_key": key, "enabled": False}, active=active)
    off, answered = await manager.compare_models("sample", [model, "one"])
    assert "openai is switched off" in off["error"] and "response" not in off
    assert answered["response"] == "ok" and len(asked) == 1


async def test_compare_asks_nobody_in_place_of_a_profile_without_a_key(asked, tmp_path):
    manager = _manager(tmp_path, _OPENAI_ROW, active="custom", generic="")
    results = await manager.compare_models("sample", ["listed-nowhere"])
    assert results[0]["error"] == "custom has no usable API key."
    assert not asked and not manager._registry._all_clients


async def test_compare_sends_a_cut_answer_once(asked, tmp_path):
    results = await _manager(tmp_path, {**_OPENAI_ROW, "models": ["cut"]}).compare_models("sample", ["cut"])
    assert results[0]["response"] == "ok" and len(asked) == 1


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


async def test_compare_says_why_one_model_failed_and_asks_the_next(asked, monkeypatch, tmp_path):
    async def no_close(self):
        raise OSError("connection already gone")

    monkeypatch.setattr("kazma_core.llm_provider.LLMProvider.close", no_close)
    row = {**_OPENAI_ROW, "models": ["refused", "one"], "api_key": "firstcredential",
           "api_keys": [{"id": "b", "label": "", "api_key": "bananaorange"}]}
    manager = _manager(tmp_path, row)
    failed, answered = await manager.compare_models("sample", ["refused", "one"])
    assert [r.headers["Authorization"][7:] for r in asked][:2] == ["firstcredential", "bananaorange"]
    assert "HTTP 401" in failed["error"] and "Invalid credential" in failed["error"]
    assert "bananaorange" not in failed["error"] and "firstcredential" not in failed["error"]
    assert answered["response"] == "ok" and not manager._registry._all_clients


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
