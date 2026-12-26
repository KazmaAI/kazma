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
from kazma_core.providers import PROVIDER_PRESETS, default_model_for, env_key_for, get_base_url

_defaults = ModelRegistry._default_provider_entries

@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in list(os.environ):
        if name.endswith("_API_KEY") or name in ("KAZMA_PROVIDER", "KAZMA_MODEL"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(ModelRegistry, "_default_provider_entries", lambda self: [])
    monkeypatch.setattr("kazma_core.model_registry_store.detect_gcp_project_id", lambda: "")
    monkeypatch.setattr(LLMProvider, "_egress_target", lambda self: None)
    monkeypatch.setattr("kazma_core.observability.model_fallback.report_provider_usable", lambda name: None)

@pytest.fixture
def openai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "openai-only")

def _registry(name, url, **fields):
    row = {"name": name, "base_url": url, "models": ["one"], **fields}
    return ModelRegistry({"providers.list": [row], "llm.base_url": "https://owner.example/v1",
                          "llm.model": "other", "llm.api_key": "generic-saved"})

@patch.dict(os.environ, KAZMA_PROVIDER="Z.AI", KAZMA_API_KEY="general")
@pytest.mark.parametrize("saved,variable,expected", [("saved", "own", "saved"), ("", "own", "own"), ("", "", "general")])
def test_provider_model_and_startup_agree(openai, monkeypatch, saved, variable, expected):
    monkeypatch.setenv("Z_AI_API_KEY", variable)
    reg = _registry("Z.AI", get_base_url("zai"), api_key=saved, preset="zai")
    reg._deserialize()
    for client in (reg.get_client_by_provider("Z.AI", "one"), reg.get_model("one"),
                   reg.get_model("Z.AI:one"), reg.get_client()):
        assert client.config.api_key == expected
        assert client.config.base_url == get_base_url("zai")
        assert client.config.model != "other"

def test_keyless_bearer_provider_refuses_before_sending(openai, monkeypatch):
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
def test_openai_key_requires_an_openai_address(openai, monkeypatch, url):
    assert LLMProvider(LLMConfig(base_url=url)).config.api_key == ""
    reg = _registry("openai", url)
    assert reg.resolve_provider_credentials("openai") == (url, "")
    assert reg.get_model("one").config.api_key == ""

def test_openai_addresses_and_owner_llm_profile(openai, monkeypatch):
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
def test_startup_selects_a_catalog_provider_without_a_saved_row(openai, monkeypatch, pin):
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


@pytest.mark.parametrize("pin,model,expected,url,key,active,preset", [
    pytest.param("deepseek", "", "deepseek-flash", None, "", "", "", id="empty-store"),
    *(pytest.param("deepseek", m, "deepseek-flash", _deep, "", "", "", id=f"shipped-{m}")
      for m in ("", default_model_for("openai"), "gpt-4o-mini")),
    *(pytest.param(p, None, (get_base_url(p), ""), _owner, k, "", "", id=f"native-{p}-{k}")
      for p in ("vertex_key", "anthropic", "google") for k in ("saved", "general")),
    *(pytest.param("cerebras", None, (get_base_url("cerebras"), k), u, k, "", "", id=f"catalog-{u}-{k}")
      for u in (_deep, get_base_url("groq")) for k in ("own", "")),
    *(pytest.param("moonshot", None, (_lan, k), _lan, k, "", "", id=f"private-{k}") for k in ("saved", "general", "")),
    pytest.param("openai", None, (_owner, "saved"), _owner, "saved", "", "", id="openai-address"),
    pytest.param("deepseek", "mine", "mine", "", "", "", "", id="empty-address"),
    pytest.param("deepseek", "mine", "deepseek-flash", "https://elsewhere.example", "", "", "", id="different-address"),
    pytest.param("deepseek", "deepseek-reasoner", "deepseek-reasoner", None, "", "", "", id="owner-model"),
    pytest.param("deepseek", "deepseek-reasoner", "deepseek-reasoner", _deep, "", "", "", id="without-variable"),
    pytest.param("ollama", "llama3.2", "ollama/llama3.2", "", "", "", "", id="ollama"),
    pytest.param("lm-studio", "local", "openai/local", "", "", "", "", id="studio"),
    pytest.param("azure", "deployment", "deployment", "", "", "", "", id="deployment"),
    pytest.param("xiaomi", "mine", "mine", None, "", "Xiaomi MiMo", "", id="same-row"),
    pytest.param("Ollama", "my-local", "ollama/my-local", None, "", "ollama", "", id="restart"),
    pytest.param("DeepSeek", "mine", "mine", None, "", "deepseek", "", id="same-name"),
    pytest.param("deepseek", "gpt-x", "deepseek-flash", None, "", "openai", "", id="different-row"),
    pytest.param("ollama", "gpt-x", "ollama/gpt-x", None, "", "openai", "", id="no-default"),
    pytest.param("deepseek", "mine", "mine", None, "", "DeepSeek team", "deepseek", id="same-row-default"),
    pytest.param("deepseek", "mine", "mine", "https://unavailable.example", "", "", "", id="unavailable-settings"),
    pytest.param("custom", "mine", "mine", _owner, "", "", "", id="custom-variable"),
    *(pytest.param(p, "mine", "mine", _owner, "saved", "", "", id=p) for p in ("mycorp", "litellm", "gemini")),
    pytest.param("vllm", "local", None, _lan, "", "", "", id="private-server"),
    *(pytest.param("moonshot", "mine", default_model_for("moonshot"), _owner, k, "", "", id=f"owner-{k}") for k in ("saved", "")),
    pytest.param("deepseek", "", "deepseek-flash", None, "", "", "custom", id="row-name"),
    pytest.param("work", "", "deepseek-flash", None, "", "", "deepseek", id="row-preset"),
    *(pytest.param(p, "", PROVIDER_PRESETS[p]["default_model"], get_base_url(p), "saved", "", "",
                   id=f"stored-address-{p}") for p in ("deepseek", "groq", "anthropic")),
])
def test_pinned_start(tmp_path, monkeypatch, pin, model, expected, url, key, active, preset):
    from kazma_core.config_store import ConfigStore

    store = ConfigStore(db_path=str(tmp_path / "settings.db"))
    store.reconcile_from_yaml()
    if model is not None and pin not in ("vllm", "moonshot", "DeepSeek") and active != "DeepSeek team":
        monkeypatch.setattr(ModelRegistry, "_default_provider_entries", _defaults)
    if preset or active == "Xiaomi MiMo":
        store.set("providers.list", [{"name": active or pin, "preset": preset, "base_url": _deep}])
    if active:
        ModelRegistry(store).set_active_provider(active, model=model)
    elif model:
        store.set("llm.model", model)
    if url is not None:
        stored = "saved" if pin == "cerebras" or key == "saved" else ""
        store.batch_set([("llm.base_url", url, "llm"), ("llm.api_key", stored, "llm")])
    if pin == "moonshot" and not key:
        with patch.dict(os.environ, CUSTOM_API_KEY="generic"):
            assert ModelRegistry(store).resolve_provider_credentials("deepseek") == (url, "generic")
    monkeypatch.setenv("KAZMA_PROVIDER", pin)
    monkeypatch.setenv("KAZMA_API_KEY", "general" if key == "general" else "")
    if key == "own" or (model is not None and not (model == "deepseek-reasoner" and url) and pin != "vllm"):
        monkeypatch.setenv(env_key_for(pin), "own")
    if model is not None and url in (_owner, _lan):
        monkeypatch.setenv("OPENAI_API_KEY", "openai-only")
    reg = ModelRegistry(store)
    with patch.object(store, "_stored_raw", wraps=store._stored_raw) as raw:
        if url == "https://unavailable.example":
            raw.side_effect = RuntimeError
        reg._deserialize()
        if active == "DeepSeek team":
            raw.assert_called_with("providers.list")
    if model is None:
        assert reg.resolve_provider_credentials(pin) == expected
        return
    config = reg.get_client().config
    if pin == "Ollama":
        reg.serialize()
        assert store.get("registry.active_model") == model
        restarted = ModelRegistry(store)
        restarted._deserialize()
        assert restarted.get_client().config.model == expected
    if pin == "moonshot":
        assert (config.base_url, config.api_key, config.model) == (get_base_url(pin), "own", expected)
        return
    assert not expected or config.model == expected
    if url in (_owner, _lan):
        assert config.base_url == url
        assert config.api_key in (("", "not-needed") if pin == "vllm" else (key or "own",))


def test_web_startup_leaves_generic_credentials_to_the_registry():
    def sets_key(source):
        return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr in {"set", "batch_set"}
                   and any(isinstance(arg, ast.Constant) and arg.value == "llm.api_key"
                           for arg in ast.walk(node)) for node in ast.walk(ast.parse(source)))

    assert sets_key('store.batch_set([("llm.api_key", key, "llm")])')
    app = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/app.py"
    assert not sets_key(app.read_text(encoding="utf-8"))

async def test_discovery_uses_the_saved_address_and_its_key(openai, monkeypatch):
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

@patch.dict(os.environ, KAZMA_API_KEY="general", ANTHROPIC_API_KEY="native")
def test_native_preset_under_a_row_name_uses_its_own_auth():
    assert _registry("studio", get_base_url("anthropic"), preset="anthropic").get_client_by_provider("studio", "one").config.api_key == "native"

@pytest.mark.parametrize("name,expected", [("google", "general"), ("anthropic", ""), ("azure", "")])
def test_general_key_follows_provider_auth(monkeypatch, name, expected):
    monkeypatch.setenv("KAZMA_API_KEY", "general")
    assert _registry(name, get_base_url(name)).resolve_provider_credentials(name)[1] == expected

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


async def test_vertex_discovery_is_builtin(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "studio")
    with patch("httpx.AsyncClient", side_effect=AssertionError) as http:
        assert (await _registry("google", "", google_mode="vertex_ai").discover("google")).source == "built_in"
        http.assert_not_called()
