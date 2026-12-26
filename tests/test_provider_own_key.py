"""Provider keys at client construction, model lookup and startup."""

from __future__ import annotations

import ast
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider
from kazma_core.model_registry import ModelRegistry
from kazma_core.provider_endpoints import ENDPOINTS
from kazma_core.providers import PROVIDER_PRESETS, env_key_for, get_base_url


_defaults = ModelRegistry._default_provider_entries


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in list(os.environ):
        if name.endswith("_API_KEY") or name in ("KAZMA_PROVIDER", "KAZMA_MODEL"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(ModelRegistry, "_default_provider_entries", lambda self: [])
    monkeypatch.setattr(LLMProvider, "_egress_target", lambda self: None)
    monkeypatch.setattr("kazma_core.observability.model_fallback.report_provider_usable", lambda name: None)


def _registry(name, url, **fields):
    row = {"name": name, "base_url": url, "models": ["one"], **fields}
    return ModelRegistry({"providers.list": [row], "llm.base_url": "https://owner.example/v1",
                          "llm.model": "other", "llm.api_key": "generic-saved"})


@pytest.mark.parametrize("saved,variable,expected", [
    ("saved", "own", "saved"), ("", "own", "own"), ("", "", "general"),
])
def test_provider_model_and_startup_agree(monkeypatch, saved, variable, expected):
    monkeypatch.setenv("KAZMA_PROVIDER", "Z.AI")
    monkeypatch.setenv("Z_AI_API_KEY", variable)
    monkeypatch.setenv("KAZMA_API_KEY", "general")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    reg = _registry("Z.AI", get_base_url("zai"), api_key=saved, preset="zai")
    reg._deserialize()
    for client in (reg.get_client_by_provider("Z.AI", "one"), reg.get_model("one"),
                   reg.get_model("Z.AI:one"), reg.get_client()):
        assert client.config.api_key == expected
        assert client.config.base_url == get_base_url("zai")
        assert client.config.model != "other"


def test_each_bearer_provider_names_its_missing_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    for name, preset in PROVIDER_PRESETS.items():
        if name == "openai" or preset["auth"] != "bearer" or not preset["base_url"]:
            continue
        reg = _registry(name, preset["base_url"])
        for client in (reg.get_client_by_provider(name, "one"), reg.get_model("one")):
            assert client.config.api_key == "", name
            with pytest.raises(LLMError) as error:
                client._require_usable_key()
            assert error.value.kind == "auth" and not error.value.transient
            assert env_key_for(name) in str(error.value)
            assert "openai-only" not in str(error.value)


@pytest.mark.parametrize("language", ["en", "ar"])
def test_missing_key_uses_the_provider_catalog_message(monkeypatch, language):
    from kazma_ui import i18n

    monkeypatch.setattr(i18n, "current_language", lambda: language)
    monkeypatch.setenv("KAZMA_PROVIDER", "deepseek")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    reg = _registry("deepseek", get_base_url("deepseek"))
    reg._deserialize()
    with pytest.raises(LLMError) as error:
        reg.get_client()._require_usable_key()
    assert i18n.t("settings.provider_check.api_key_required", language) in str(error.value)
    assert "DEEPSEEK_API_KEY" in str(error.value)


@pytest.mark.parametrize("url", ["https://api.openai.com.example/v1", "https://api.openai.com@other.example/v1",
                                 "http://api.openai.com/v1", "https://other.example/openai/v1"])
def test_openai_key_requires_an_openai_address(monkeypatch, url):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    assert LLMProvider(LLMConfig(base_url=url)).config.api_key == ""
    reg = _registry("openai", url)
    assert reg.resolve_provider_credentials("openai") == (url, "")
    assert reg.get_model("one").config.api_key == ""


def test_openai_addresses_and_owner_llm_profile(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    for _, url in ENDPOINTS["openai"]:
        assert LLMProvider(LLMConfig(base_url=url)).config.api_key == "openai-only"
    for settings in ({}, {"llm.base_url": "https://owner.example/v1", "llm.model": "mine"}):
        reg = ModelRegistry(settings)
        reg._deserialize()
        client = reg.get_client()
        assert client.config.base_url == settings.get("llm.base_url", get_base_url("openai"))
        assert client.config.api_key == "openai-only"
        assert client.config.model


def test_startup_selects_a_catalog_provider_without_a_saved_row(monkeypatch):
    monkeypatch.setenv("KAZMA_PROVIDER", "cerebras")
    monkeypatch.setenv("CEREBRAS_API_KEY", "own")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    reg = ModelRegistry({"llm.base_url": get_base_url("openai"), "llm.model": "other"})
    reg._deserialize()
    client = reg.get_client()
    assert client.config.base_url == get_base_url("cerebras")
    assert client.config.api_key == "own"


def test_web_startup_leaves_generic_credentials_to_the_registry():
    def sets_key(source):
        return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr in {"set", "batch_set"}
                   and any(isinstance(arg, ast.Constant) and arg.value == "llm.api_key"
                           for arg in ast.walk(node)) for node in ast.walk(ast.parse(source)))

    assert sets_key('store.batch_set([("llm.api_key", key, "llm")])')
    app = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/app.py"
    assert not sets_key(app.read_text(encoding="utf-8"))


async def test_discovery_uses_the_saved_address_and_its_key(monkeypatch):
    monkeypatch.setenv("Z_AI_API_KEY", "own")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    monkeypatch.setattr("kazma_core.security.ssrf._resolve_host_ips", lambda host: ["93.184.216.34"])
    reg = _registry("Z.AI", get_base_url("zai"), preset="zai")
    with patch("kazma_core.model_registry.httpx.AsyncClient") as http:
        get = http.return_value.__aenter__.return_value.get
        get.return_value.json = lambda: {"data": [{"id": "one"}]}
        get.return_value.raise_for_status = lambda: None
        assert (await reg.discover("Z.AI")).ok
        assert get.call_args.kwargs["headers"].get("Authorization") == "Bearer own"
        candidate = {"name": "Z.AI", "base_url": "https://typed.example/v1"}
        assert (await reg.discover("Z.AI", candidate=candidate)).ok
        assert "Authorization" not in get.call_args.kwargs["headers"]


def test_native_preset_under_a_row_name_uses_its_own_auth(monkeypatch):
    monkeypatch.setenv("KAZMA_API_KEY", "general")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "native")
    reg = _registry("studio", get_base_url("anthropic"), preset="anthropic")
    assert reg.get_client_by_provider("studio", "one").config.api_key == "native"


def test_saved_local_model_survives_pinned_restarts(tmp_path, monkeypatch):
    from kazma_core.config_store import ConfigStore

    monkeypatch.setattr("kazma_core.model_registry_store.detect_gcp_project_id", lambda: "")
    with patch.object(ModelRegistry, "_default_provider_entries", _defaults):
        store = ConfigStore(db_path=str(tmp_path / "settings.db"), yaml_path=str(tmp_path / "none.yaml"))
        ModelRegistry(store).set_active_provider("ollama", model="my-local")
        monkeypatch.setenv("KAZMA_PROVIDER", "Ollama")
        for _ in range(2):
            reg = ModelRegistry(store)
            reg._deserialize()
            assert reg.get_client().config.model == "ollama/my-local"
            reg.serialize()
            assert store.get("registry.active_model") == "my-local"


@pytest.mark.parametrize("pin", ["mycorp", "litellm", "gemini"])
def test_generic_pin_uses_llm(monkeypatch, pin):
    monkeypatch.setenv("KAZMA_PROVIDER", pin)
    reg = _registry("elsewhere", "https://elsewhere.example")
    reg._deserialize()
    assert reg.get_client().config.api_key == "generic-saved"


@pytest.mark.parametrize("name,expected", [("google", "general"), ("anthropic", ""), ("azure", "")])
def test_general_key_follows_provider_auth(monkeypatch, name, expected):
    monkeypatch.setenv("KAZMA_API_KEY", "general")
    assert _registry(name, get_base_url(name)).resolve_provider_credentials(name)[1] == expected


def test_generic_openai_hint():
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        ModelRegistry({"llm.base_url": get_base_url("openai")}).get_client()._require_usable_key()


@pytest.mark.parametrize("name,preset", [("OpenAI work", "openai"), ("Xiaomi MiMo", "deepseek")])
def test_preset_key_follows_host(monkeypatch, name, preset):
    monkeypatch.setenv(env_key_for(preset), "preset")
    monkeypatch.setenv("KAZMA_API_KEY", "general")
    reg = _registry(name, get_base_url(preset), preset=preset)
    assert _registry(name, get_base_url(preset)).get_model("one").config.api_key == "preset"
    assert reg.get_client_by_provider(name.split()[0], "one").config.api_key == "preset"
    assert _registry(name, "https://moved.example", preset=preset).get_model("one").config.api_key == "general"
    monkeypatch.setenv(env_key_for(name), "row")
    assert reg.get_model("one").config.api_key == "row"


async def test_vertex_discovery_is_builtin(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "studio")
    with patch("httpx.AsyncClient", side_effect=AssertionError) as http:
        result = await _registry("google", "", google_mode="vertex_ai").discover("google")
        http.assert_not_called()
        assert result.source == "built_in"


async def test_compare_uses_active_credentials(monkeypatch):
    from kazma_core.settings_manager import SettingsManager

    monkeypatch.setenv("KAZMA_PROVIDER", "deepseek")
    url = get_base_url("deepseek")
    manager = SettingsManager(_registry("deepseek", url, api_key="chosen").config_store)
    with patch("httpx.AsyncClient") as http:
        post = http.return_value.__aenter__.return_value.post
        post.return_value.raise_for_status = lambda: None
        post.return_value.json = lambda: {"choices": [{"message": {"content": "ok"}}]}
        results = await manager.compare_models("sample", ["one"])
        assert post.call_args.args == (url + "/chat/completions",)
        assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer chosen"
        assert results[0]["response"] == "ok"
