"""Compare asks each model at its own provider, once. Vertex AI has a built-in model list."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
from kazma_core.config_store import ConfigStore
from kazma_core.model_registry import ModelRegistry
from kazma_core.provider_check import failure_sentence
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
    transports = []
    requests: list[httpx.Request] = []

    def answer(request):
        requests.append(request)
        if b"refused" in request.content:
            sent = request.headers["Authorization"].removeprefix("Bearer ")
            return httpx.Response(401, json={"error": {"message": f"Invalid credential {sent} after firstcredential"}})
        choice = {"message": {"content": "ok"}, "finish_reason": "length" if b"cut" in request.content else "stop"}
        return httpx.Response(200, json={"choices": [choice], "usage": {"total_tokens": 3}})

    def client(*args, **kwargs):
        connection = _REAL_CLIENT(*args, **{**kwargs, "transport": httpx.MockTransport(answer)})
        transports.append(connection)
        return connection

    monkeypatch.setattr("kazma_core.llm_provider.httpx.AsyncClient", client)
    yield requests
    assert all(c.is_closed for c in transports)


def _manager(tmp_path, *rows, active=None, generic="generic"):
    store = ConfigStore(db_path=str(tmp_path / "settings.db"), yaml_path=str(tmp_path / "none.yaml"))
    store.set("providers.list", list(rows))
    store.set("registry.active_provider", active if active is not None else (rows[0]["name"] if rows else ""))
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


@pytest.mark.parametrize("model,active,expected", [
    ("shared", "openai", "openai"),
    ("found", "first", "openai"),
    ("llama3:8b", "first", "openai"),
    ("off-only", "first", "off is switched off in Settings."),
    ("shared", "first", "shared is listed by more than one provider; use provider:model."),
    ("unlisted", "first", "first"),
    ("unlisted", "off", "off is switched off in Settings."),
    ("unlisted", "missing", "missing is not configured in Settings."),
    ("openai:other", "first", "openai"),
    ("unknown:other", "first", "No provider in Settings lists unknown:other, and none is named unknown."),
    ("llama3:7b", "first", "No provider in Settings lists llama3:7b, and none is named llama3."),
    ("off:other", "first", "off is switched off in Settings."),
    ("voice:other", "first", "voice is a speech service."),
    ("openai:", "first", "A model name is required."),
    ("", "first", "A model name is required."),
])
async def test_compare_choice(asked, tmp_path, model, active, expected):
    def row(name, models, **extra):
        return {"name": name, "base_url": f"https://{name}.example/v1", "api_key": "some-key",
                "models": models, **extra}

    manager = _manager(tmp_path, row("first", []), row("second", ["shared"]),
                       row("openai", ["shared"]), row("off", ["off-only", "found"], enabled=False),
                       row("voice", ["found"], base_url="https://voice.example/audio/transcriptions"), active=active)
    manager._cs.set("registry.discovered_models", {"openai": ["found", "llama3:8b"]})
    result, = await manager.compare_models("sample", [model])
    if expected.endswith("."):
        assert not asked and result["error"] == expected
    else:
        assert result["response"] == "ok" and [r.url.host for r in asked] == [f"{expected}.example"]


@pytest.mark.parametrize("rows", [[], [
    {**_OPENAI_ROW, "api_key": ""},
    {"name": "deepseek", "base_url": get_base_url("deepseek"), "models": ["one"], "api_key": "other-key"},
]])
async def test_compare_public_without_key(asked, tmp_path, rows):
    manager = _manager(tmp_path, *rows, generic="")
    result, = await manager.compare_models("sample", ["unlisted"])
    assert result["error"] and not asked and not manager._registry._all_clients


async def test_compare_rejects_a_substitute(asked, tmp_path):
    manager = _manager(tmp_path, _OPENAI_ROW, active="", generic="")
    result, = await manager.compare_models("sample", ["unlisted"])
    assert result["error"] == "custom has no usable API key."
    assert not asked and not manager._registry._all_clients


async def test_compare_sends_a_cut_answer_once(asked, tmp_path):
    results = await _manager(tmp_path, {**_OPENAI_ROW, "models": ["cut"]}).compare_models("sample", ["cut"])
    assert results[0]["response"] == "ok" and len(asked) == 1


@pytest.mark.parametrize("name,base,model,header,value", [
    ("azure", "https://mine.openai.azure.com", "deployed", "api-key", "azure-key"),
    ("google", get_base_url("google"), "gemini-x", "Authorization", "Bearer studio"),
])
async def test_compare_active_adapter(asked, tmp_path, name, base, model, header, value):
    row = {"name": name, "base_url": base, "models": [model], "api_key": value.removeprefix("Bearer ")}
    result, = await _manager(tmp_path, row).compare_models("sample", [model])
    assert result == {"model": model, "response": "ok", "latency_ms": result["latency_ms"], "tokens": {"total_tokens": 3}}
    assert isinstance(result["latency_ms"], int) and result["latency_ms"] >= 0
    request, = asked
    assert request.headers[header] == value
    if name == "azure":
        assert str(request.url).split("?")[0] == base + "/openai/deployments/deployed/chat/completions"
        assert request.url.params["api-version"] and "Authorization" not in request.headers
    else:
        assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


@pytest.mark.parametrize("key,echo", [("abc123", "abc123"), ("a/b", "a%2Fb"), ("a/b", "a/b"), ("key", "key"), ("test", "test"), ("a+", "a+")])
def test_failure_hides_standalone_keys(key, echo):
    message = f"Invalid API key ({echo}) _{echo}_ pre{echo} {echo}2"
    response = httpx.Response(401, request=httpx.Request("GET", "https://example.org"), json={"error": message})
    error = httpx.HTTPStatusError("failed", request=response.request, response=response)
    why = failure_sentence(error, key=key, address="")
    label = "<redacted>" if key == "key" else "key"
    assert why.endswith(f"Invalid API {label} (<redacted>) _<redacted>_ pre{echo} {echo}2")


async def test_compare_without_a_provider_uses_the_generic_profile(asked, tmp_path):
    results = await _manager(tmp_path).compare_models("sample", ["one"])
    assert results[0]["response"] == "ok"
    assert str(asked[0].url) == "https://owner.example/v1/chat/completions"
    assert asked[0].headers["Authorization"] == "Bearer generic"


@pytest.mark.parametrize("broken", [False, True])
async def test_compare_says_why_one_model_failed_and_asks_the_next(asked, monkeypatch, tmp_path, broken, caplog):
    from kazma_core.llm_provider import LLMProvider

    close = LLMProvider.close
    closed = []

    async def record_close(self):
        closed.append(self)
        await close(self)
        if broken:
            raise OSError("connection already gone")

    monkeypatch.setattr("kazma_core.llm_provider.LLMProvider.close", record_close)
    row = {**_OPENAI_ROW, "models": ["refused", "one"], "api_key": "firstcredential",
           "api_keys": [{"id": "b", "label": "", "api_key": "banana"}]}
    manager = _manager(tmp_path, row)
    failed, answered = await manager.compare_models("sample", ["refused", "one"])
    assert [r.headers["Authorization"][7:] for r in asked][:2] == ["firstcredential", "banana"]
    assert "HTTP 401" in failed["error"] and "Invalid credential" in failed["error"]
    assert failed["error"].endswith("Invalid credential <redacted> after <redacted>")
    assert answered["response"] == "ok"
    assert caplog.text.count("Invalid credential <redacted> after <redacted>") == 2
    assert ("OSError" in caplog.text) == broken
    assert "firstcredential" not in caplog.text and "banana" not in caplog.text
    assert len(closed) == 2 and len(set(closed)) == 2
    assert manager._registry._all_clients == (set(closed) if broken else set())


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
