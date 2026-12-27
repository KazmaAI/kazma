"""A missing provider credential is actionable before transport starts."""

from __future__ import annotations

import httpx
import pytest

from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider
from kazma_core.provider_adapters import build_client
from kazma_core.providers import GOOGLE_API_KEY_HEADER
from kazma_core.retry import friendly_llm_error


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["", "****private-tail", "vault://private-tail", "not-needed"])
@pytest.mark.parametrize(("name", "variable"), [
    ("deepseek", "DEEPSEEK_API_KEY"),
    ("anthropic", "ANTHROPIC_API_KEY"),
    ("azure", "AZURE_API_KEY"),
    ("google", "GOOGLE_API_KEY"),
    ("", "KAZMA_API_KEY"),
    ("openai", "OPENAI_API_KEY"),
    ("vertex", "VERTEX_API_KEY"),
])
async def test_missing_key_stops_before_transport(monkeypatch, name, variable, key):
    monkeypatch.setattr(LLMProvider, "_egress_target", lambda self: None)
    for env in (variable, "AZURE_OPENAI_API_KEY", "GEMINI_API_KEY", "KAZMA_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    url = "https://api.openai.com/v1" if name == "openai" else "https://model.example/v1"
    config = LLMConfig(base_url=url, api_key=key)
    if name == "vertex":
        config.auth_header = GOOGLE_API_KEY_HEADER
        client = LLMProvider(config)
    else:
        client = build_client(name, config, {"google_mode": "ai_studio"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: pytest.fail("transport constructed"))
    with pytest.raises(LLMError) as caught:
        await client.get_client()
    error = caught.value
    assert error.kind == "auth" and not error.transient
    for prompt, word, other in [("What time is it?", "Settings", "الإعدادات"),
                                ("كم الساعة الآن؟", "الإعدادات", "Settings")]:
        message = friendly_llm_error(error, user_text=prompt)
        assert variable in message
        assert word in message and other not in message
        assert "private-tail" not in message + str(error)
    assert variable in friendly_llm_error(error)


def test_provider_rejection_keeps_credentials_private():
    error = LLMError("HTTP 401: private-tail", kind="auth")
    message = friendly_llm_error(error, base_url="https://user:private-tail@model.example/v1?key=private-tail")
    assert "rejected" in message and "private-tail" not in message
    assert "الإعدادات" in friendly_llm_error(error, user_text="كم الساعة الآن؟")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_google_chat_checks_the_key_on_every_call(monkeypatch, stream):
    client = build_client("google", LLMConfig(api_key="fake-value"), {"google_mode": "ai_studio"})
    client.config.api_key = "adc-placeholder"
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: pytest.fail("transport constructed"))
    monkeypatch.setattr("kazma_core.llm_stream.stream_enabled", lambda: True)
    messages = [{"role": "user", "content": "Hello"}]
    with pytest.raises(LLMError) as caught:
        if stream:
            await anext(client.chat_stream(messages))
        else:
            await client.chat(messages)
    assert "GOOGLE_API_KEY" in friendly_llm_error(caught.value)


def test_no_prompt_uses_the_interface_language(monkeypatch):
    from kazma_ui import i18n

    monkeypatch.setattr(i18n, "current_language", lambda: "ar")
    error = LLMError("HTTP 401", kind="auth", missing_key_env="EXAMPLE_API_KEY")
    message = friendly_llm_error(error)
    assert "الإعدادات" in message and "EXAMPLE_API_KEY" in message
    assert "Settings" not in message


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "header", "value"), [
    ("anthropic", "x-api-key", "****private-tail"),
    ("azure", "api-key", ""),
    ("deepseek", "Authorization", "Bearer not-needed"),
])
async def test_placeholder_header_cannot_override_a_key(monkeypatch, name, header, value):
    monkeypatch.setattr(LLMProvider, "_egress_target", lambda self: None)
    config = LLMConfig(base_url="https://model.example/v1", api_key="fake-value",
                       extra_headers={header: value})
    client = build_client(name, config)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: pytest.fail("transport constructed"))
    with pytest.raises(LLMError) as caught:
        await client.get_client()
    assert "private-tail" not in friendly_llm_error(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "field"), [
    ("azure", "Authorization"), ("anthropic", "x-api-key"), ("anthropic", "X-API-Key"),
])
async def test_native_header_only(monkeypatch, name, field):
    for env in ("AZURE_OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    value = "Bearer demo-token" if name == "azure" else "demo-token"
    config = LLMConfig(base_url="https://model.example", extra_headers={field: value})
    client = build_client(name, config)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: httpx.Headers(kw["headers"]))
    sent = await client.get_client()
    assert sent.get_list(field) == [value]
    assert "api-key" not in sent


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://192.168.1.50:8080", "http://localhost:8080", "http://gateway.internal"])
async def test_an_own_azure_gateway_may_need_no_key(monkeypatch, url):
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    client = build_client("azure", LLMConfig(base_url=url, extra_headers={"Ocp-Apim-Subscription-Key": "demo"}))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: httpx.Headers(kw["headers"]))
    assert (await client.get_client())["Ocp-Apim-Subscription-Key"] == "demo"


def test_a_key_shaped_host_stays_out_of_the_error():
    from kazma_core.llm_provider import require_usable_key

    config = LLMConfig(base_url="https://sk-" + "a1b2" * 8 + ".gw.example.org/v1", api_key="")
    with pytest.raises(LLMError) as caught:
        require_usable_key(build_client("openai", config), config, cloud=True)
    assert "a1b2" not in str(caught.value) and "example.org" in str(caught.value)


def test_standalone_core_explains_the_missing_key(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "kazma_ui.i18n", None)
    error = LLMError("HTTP 401", kind="auth", missing_key_env="EXAMPLE_API_KEY")
    assert friendly_llm_error(error).endswith(
        "This model's provider has no API key. Add it in Settings > Providers & Connectors, or set EXAMPLE_API_KEY."
    )


def test_vertex_adc_uses_a_token_instead_of_an_api_key():
    from kazma_core.llm_provider import require_usable_key

    config = LLMConfig()
    client = build_client("google", config, {"google_mode": "vertex_ai", "project_id": "demo"})
    assert require_usable_key(client, config, cloud=True) == "adc-placeholder"
