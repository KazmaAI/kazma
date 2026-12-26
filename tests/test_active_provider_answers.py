"""Compare models and the model list ask the provider that is in use."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from kazma_core.model_registry import ModelRegistry
from kazma_core.providers import get_base_url
from kazma_core.settings_manager import SettingsManager


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in ("KAZMA_PROVIDER", "KAZMA_MODEL", "KAZMA_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ModelRegistry, "_default_provider_entries", lambda self: [])
    monkeypatch.setattr("kazma_core.model_registry_store.detect_gcp_project_id", lambda: "")


def _settings(name, url, **fields):
    row = {"name": name, "base_url": url, "models": ["one"], **fields}
    return {"providers.list": [row], "registry.active_provider": name, "llm.model": "other",
            "llm.base_url": "https://owner.example/v1", "llm.api_key": "generic"}


@pytest.mark.parametrize("fields,key", [({"api_key": "chosen"}, "chosen"), ({}, "own")])
async def test_compare_asks_the_active_provider(monkeypatch, fields, key):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "own")
    url = get_base_url("deepseek")
    manager = SettingsManager(ModelRegistry(_settings("deepseek", url, **fields)).config_store)
    with patch("httpx.AsyncClient") as http:
        post = http.return_value.__aenter__.return_value.post
        post.return_value.raise_for_status = lambda: None
        post.return_value.json = lambda: {"choices": [{"message": {"content": "ok"}}]}
        results = await manager.compare_models("sample", ["one"])
    assert post.call_args.args == (url + "/chat/completions",)
    assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {key}"
    assert results[0]["response"] == "ok"


async def test_vertex_models_come_from_the_built_in_list():
    registry = ModelRegistry(_settings("google", "", google_mode="vertex_ai", api_key="studio"))
    with patch("httpx.AsyncClient", side_effect=AssertionError) as http:
        result = await registry.discover("google")
    http.assert_not_called()
    assert result.source == "built_in"
