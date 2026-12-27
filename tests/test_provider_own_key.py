"""Provider keys at client construction, model lookup and startup."""

from __future__ import annotations

import ast
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from kazma_core.config_store import ConfigStore
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider
from kazma_core.model_registry import ModelRegistry
from kazma_core.provider_endpoints import ENDPOINTS
from kazma_core.providers import PROVIDER_PRESETS, default_model_for, env_key_for, get_base_url

_defaults = ModelRegistry._default_provider_entries

@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in list(os.environ):
        if name.endswith("_API_KEY") or name in ("KAZMA_PROVIDER", "KAZMA_MODEL"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    monkeypatch.setattr(ModelRegistry, "_default_provider_entries", lambda self: [])
    monkeypatch.setattr("kazma_core.model_registry_store.detect_gcp_project_id", lambda: "")
    monkeypatch.setattr(LLMProvider, "_egress_target", lambda self: None)
    monkeypatch.setattr("kazma_core.observability.model_fallback.report_provider_usable", lambda name: None)

def _registry(name, url, **fields):
    row = {"name": name, "base_url": url, "models": ["one"], **fields}
    return ModelRegistry({"providers.list": [row], "llm.base_url": _owner, "llm.model": "other", "llm.api_key": "generic-saved"})

@patch.dict(os.environ, KAZMA_PROVIDER="Z.AI", KAZMA_API_KEY="general")
@pytest.mark.parametrize("saved,variable,expected", [("saved", "own", "saved"), ("", "own", "own"), ("", "", "general")])
def test_provider_model_and_startup_agree(monkeypatch, saved, variable, expected):
    monkeypatch.setenv("Z_AI_API_KEY", variable)
    reg = _registry("Z.AI", get_base_url("zai"), api_key=saved, preset="zai")
    reg._deserialize()
    for client in (reg.get_client_by_provider("Z.AI", "one"), reg.get_model("one"),
                   reg.get_model("Z.AI:one"), reg.get_client()):
        assert client.config.api_key == expected
        assert client.config.base_url == get_base_url("zai")
        assert client.config.model != "other"

def test_keyless_bearer_provider_refuses_before_sending(monkeypatch):
    for name, preset in PROVIDER_PRESETS.items():
        if name == "openai" or preset["auth"] != "bearer" or not preset["base_url"]:
            continue
        reg = _registry(name, preset["base_url"])
        for client in (reg.get_client_by_provider(name, "one"), reg.get_model("one")):
            assert client.config.api_key == "", name
            with pytest.raises(LLMError) as error:
                client._require_usable_key()
            assert error.value.kind == "auth" and not error.value.transient

@pytest.mark.parametrize("url", ["https://api.openai.com.example/v1", "https://api.openai.com@other.example/v1",
                                 "http://api.openai.com/v1", "https://other.example/openai/v1"])
def test_openai_key_requires_an_openai_address(monkeypatch, url):
    assert LLMProvider(LLMConfig(base_url=url)).config.api_key == ""
    reg = _registry("openai", url)
    assert reg.resolve_provider_credentials("openai") == (url, "")
    assert reg.get_model("one").config.api_key == ""

def test_openai_addresses_and_owner_llm_profile(monkeypatch):
    for _, url in ENDPOINTS["openai"]:
        assert LLMProvider(LLMConfig(base_url=url)).config.api_key == "openai-only"
        with patch.dict(os.environ, KAZMA_API_KEY="general"):
            assert _registry("OpenAI work", url, preset="openai").get_model("one").config.api_key == "openai-only"
    for settings in ({}, {"llm.base_url": "https://owner.example/v1", "llm.model": "mine"}):
        reg = ModelRegistry(settings)
        reg._deserialize()
        client = reg.get_client()
        assert client.config.base_url == settings.get("llm.base_url", get_base_url("openai"))
        assert client.config.api_key == "openai-only"
        assert client.config.model

@patch.dict(os.environ, CEREBRAS_API_KEY="own", VERTEX_API_KEY="vertex", VERTEX_PROJECT_ID="example-project")
@pytest.mark.parametrize("pin", sorted(PROVIDER_PRESETS.keys() - {"custom"}))
def test_startup_selects_a_catalog_provider_without_a_saved_row(monkeypatch, pin):
    monkeypatch.setenv("KAZMA_PROVIDER", pin)
    reg = ModelRegistry({"llm.base_url": get_base_url("openai"), "llm.model": "other", "llm.api_key": "saved"})
    reg._deserialize()
    config = reg.get_client().config
    assert pin != "cerebras" or config.base_url == get_base_url(pin)
    expected = {"openai": "openai-only", "cerebras": "own", "vertex_key": "vertex"}
    assert config.api_key == expected[pin] if pin in expected else config.api_key not in ("openai-only", "saved")

_deep = get_base_url("deepseek")
_owner = "https://owner.example/v1"
_lan = "http://192.168.1.20:8000/v1"


@pytest.mark.parametrize("pin,model,url,expected,settings", [
    pytest.param("deepseek", "mine", "", "deepseek-flash", {"own": True}, id="empty-address"),
    pytest.param("deepseek", "deepseek-reasoner", None, "deepseek-flash", {"own": True}, id="owner-model"),
    *(pytest.param("deepseek", "deepseek-reasoner", url, "deepseek-reasoner", {"row": "DeepSeek team", "address": _owner},
                   id=f"{kind}-address") for kind, url in (("preset", _deep), ("row", _owner))),
    pytest.param("deepseek", "mine", _lan, "deepseek-flash", {"row": "deepseek"}, id="different-address"),
    pytest.param("cerebras", "mine", None, "mine", {"active": "Cerebras"}, id="same-no-row"),
    pytest.param("vertex_key", "mine", _lan, default_model_for("vertex_key"), {"own": True}, id="vertex-model"),
    pytest.param("deepseek", "mine", _deep, "deepseek-flash", {"general": True}, id="general-default"),
    pytest.param("deepseek", "mine", _deep, "forced", {"override": "forced"}, id="explicit-model"),
    pytest.param("deepseek", "deepseek-reasoner", None, "deepseek-reasoner", {"active": "DeepSeek", "own": True}, id="same-name"),
    pytest.param("deepseek", "mine", None, "mine", {"active": "DeepSeek team", "row": "DeepSeek team"}, id="same-row"),
    pytest.param("deepseek", "mine", None, "deepseek-flash", {"active": "openai"}, id="different-row"),
    pytest.param("deepseek", "mine", _owner, "mine", {"offline": True}, id="unavailable-settings"),
    pytest.param("deepseek", "", None, "deepseek-flash", {"row": "deepseek", "preset": "custom"}, id="row-name"),
    pytest.param("work", "", None, "deepseek-flash", {"row": "work", "preset": "deepseek"}, id="row-preset"),
    pytest.param("openai", "gpt-4o-mini", None, "gpt-4o-mini", {"row": "openai"}, id="stored-openai"),
    *(pytest.param("ollama", "local", "", "ollama/local", {"active": p}, id=f"restart-{p}") for p in ("openai", "ollama")),
    pytest.param("lm-studio", "local", "", "openai/local", {}, id="studio"),
    *(pytest.param("azure", m, "", m, {}, id=f"azure-{m}") for m in ("deployment", "gpt-4o-mini", default_model_for("openai"))),
    *(pytest.param("deepseek", "gpt-4.1", None, "deepseek-flash", opt, id=f"foreign-{i}")
      for i, opt in enumerate(({"own": True}, {"row": "deepseek"}))),
    *(pytest.param(p, "", get_base_url(p), default_model_for(p), {"own": True, "key": "saved"}, id=f"upgrade-{p}")
      for p in ("deepseek", "groq", "anthropic")),
    *(pytest.param("vllm", "local", _lan, (_lan, k if k in ("saved", "own") else ""), {"key": "saved" if k == "own" else k, "own": k == "own"},
                   id=f"server-{k}") for k in ("", "saved", "foreign", "row", "vertex", "azure", "own")),
    pytest.param("localai", "", get_base_url("localai"), (get_base_url("localai"), "saved"), {"key": "saved"}, id="shared"),
    pytest.param("cerebras", "", _owner, (get_base_url("cerebras"), ""), {"row": "team", "address": _owner, "key": "saved"}, id="other-row"),
    *(pytest.param("vllm", "local", _lan, (_lan, k or "general"), {"general": True, "key": k}, id=f"server-general-{k}") for k in ("saved", "")),
    *(pytest.param(p, "", _owner, (get_base_url(p), ""), {"general": k, "key": "" if k else "saved"}, id=f"native-{p}-{k}")
      for p in ("vertex_key", "anthropic", "google") for k in (True, False)),
    *(pytest.param("cerebras", "mine", u, (get_base_url("cerebras"), k), {"key": "saved", "own": bool(k)}, id=f"catalog-{u}-{k}")
      for u in (_deep, get_base_url("vllm"), "https://eu.api.openai.com/v1") for k in ("own", "")),
    *(pytest.param("moonshot", "mine", u, (get_base_url("moonshot") if k else u, k or s), {k: True, "key": s}, id=f"{label}-{k}-{s}".rstrip("-"))
      for label, u in (("private", _lan), ("owner", _owner)) for k in ("own", "general", "") for s in ("saved", "")),
    *(pytest.param(p, "mine", _owner, (_owner, "saved"), {"key": "saved"}, id=p) for p in ("openai", "mycorp", "litellm", "gemini")),
    pytest.param("custom", "mine", _owner, (_owner, "own"), {"own": True}, id="custom-variable"),
])
@patch.dict(os.environ, AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com", AZURE_OPENAI_API_KEY="azure", VERTEX_API_KEY="vertex")
def test_pinned_start(tmp_path, monkeypatch, pin, model, url, expected, settings):
    store = ConfigStore(db_path=str(tmp_path / "settings.db"))
    store.reconcile_from_yaml()
    if pin in ("deepseek", "ollama", "groq", "lm-studio") and "row" not in settings:
        monkeypatch.setattr(ModelRegistry, "_default_provider_entries", _defaults)
    if name := settings.get("row") or ("deepseek" if settings.get("key") == "row" else ""):
        store.set("providers.list", [{"name": name, "preset": settings.get("preset"), "base_url": settings.get("address") or get_base_url(name) or _deep, "api_key": "row"}])
    if active := settings.get("active"):
        ModelRegistry(store).set_active_provider(active, model=model)
    elif model:
        store.set("llm.model", model)
    if url is not None:
        store.batch_set([("llm.base_url", url, "llm"), ("llm.api_key", settings.get("key", ""), "llm")])
    monkeypatch.setenv("KAZMA_PROVIDER", pin)
    monkeypatch.setenv("OPENAI_API_KEY", "foreign" if pin == "vllm" else "")
    monkeypatch.setenv("KAZMA_API_KEY", "general" if settings.get("general") else "")
    monkeypatch.setenv("VERTEX_API_KEY" if pin == "vertex_key" else env_key_for(pin), "own" if settings.get("own") else "")
    reg = ModelRegistry(store)
    monkeypatch.setenv("KAZMA_MODEL", settings.get("override", ""))
    with patch.object(store, "_stored_raw", side_effect=RuntimeError if settings.get("offline") else store._stored_raw) as raw:
        reg._deserialize()
        if settings.get("row") == "DeepSeek team":
            raw.assert_called_with("providers.list")
    if isinstance(expected, tuple):
        assert reg.resolve_provider_credentials(pin) == expected
        if pin not in ("vllm", "moonshot", "cerebras"):
            return
        expected = model if expected[0] == url else default_model_for(pin)
    assert reg.get_client().config.model == expected
    if pin == "ollama":
        reg.serialize()
        assert store.get("registry.active_model") == model
        restarted = ModelRegistry(store)
        restarted._deserialize()
        assert restarted.get_client().config.model == expected

def test_web_startup_leaves_generic_credentials_to_the_registry():
    def sets_key(source):
        return any(isinstance(arg, ast.Constant) and arg.value == "llm.api_key"
                   for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)
                   and getattr(node.func, "attr", "") in {"set", "batch_set"} for arg in ast.walk(node))

    assert sets_key('store.batch_set([("llm.api_key", key, "llm")])')
    app = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/app.py"
    assert not sets_key(app.read_text(encoding="utf-8"))

async def test_discovery_uses_the_saved_address_and_its_key(monkeypatch):
    monkeypatch.setenv("Z_AI_API_KEY", "own")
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
        monkeypatch.setenv("GOOGLE_API_KEY", "studio")
        http.reset_mock()
        assert (await _registry("google", "", google_mode="vertex_ai").discover("google")).source == "built_in"
        http.assert_not_called()

@patch.dict(os.environ, KAZMA_API_KEY="general")
def test_general_key_follows_provider_auth(monkeypatch):
    for name in ("google", "anthropic", "azure"):
        assert _registry(name, get_base_url(name)).resolve_provider_credentials(name)[1] == ("general" if name == "google" else "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "native")
    assert _registry("studio", get_base_url("anthropic"), preset="anthropic").get_client_by_provider("studio", "one").config.api_key == "native"

@pytest.mark.parametrize("name,preset", [("OpenAI work", "openai"), ("Xiaomi MiMo", "deepseek")])
def test_preset_key_follows_host(monkeypatch, name, preset):
    monkeypatch.setenv(env_key_for(preset), "preset")
    monkeypatch.setenv("KAZMA_API_KEY", "general")
    reg = _registry(name, get_base_url(preset), preset=preset)
    assert _registry(name, get_base_url(preset)).get_model("one").config.api_key == "preset"
    assert reg.get_client_by_provider(name.split()[0], "one").config.api_key == "preset"
    assert _registry(name, "https://moved.example", preset=preset).get_model("one").config.api_key == "general"
    assert _registry(name, get_base_url(preset).replace("https:", "http:"), preset=preset).get_model("one").config.api_key == "general"
    monkeypatch.setenv(env_key_for(name), "row")
    assert reg.get_model("one").config.api_key == "row"
