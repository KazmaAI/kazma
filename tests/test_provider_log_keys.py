"""Provider diagnostics keep status and reason while masking echoed credentials."""
from __future__ import annotations

import logging
import traceback

import httpx
import pytest

from kazma_core.anthropic_llm import AnthropicProvider
from kazma_core.azure_llm import AzureProvider
from kazma_core.bedrock_llm import BedrockProvider
from kazma_core.google_llm import GeminiProvider
from kazma_core.provider_keys import key_failure
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider, never_connected

FIRST = "fakeFirstWord"
NEXT = "fakeNextWord"


@pytest.mark.parametrize("provider,case", [
    (kind, case) for kind in (LLMProvider, AnthropicProvider, AzureProvider, GeminiProvider)
    for case in "fallback body connect read encode unexpected stream stream_read switch switch_error quota protocol filter credit".split()
] + [(LLMProvider, case) for case in ("unread", "html", "empty", "recovery", "field")] + [(BedrockProvider, "credentials")])
async def test_echo(provider, case, monkeypatch, caplog):
    if case == "fallback" and provider is AnthropicProvider:
        case = "stream_unexpected"
    caplog.set_level(logging.DEBUG)
    echo = f"refused {FIRST}\r\npassword=hiddenword"
    seen = []
    if case == "credentials":
        client = provider(LLMConfig(api_key=FIRST), aws_access_key_id=NEXT, aws_secret_access_key="fake-third-word")
        assert client._log_text("x" * 494 + "fake-third-word") == "x" * 494
        return

    def switch(key, exc):
        if case == "switch_error":
            raise RuntimeError(echo)
        return NEXT if case == "switch" and key == FIRST else None

    def reply(request):
        seen.append(client.config.api_key)
        if case == "field" and len(seen) == 1:
            return httpx.Response(400, text="unsupported temperature " + echo)
        if case == "credit":
            return httpx.Response(429, text="insufficient balance " + echo)
        if case == "switch" and len(seen) == 2:
            client.reconfigure(api_key="fake-third-word")
        if case == "quota":
            return httpx.Response(401, text=f"{FIRST} api_key: insufficient_quota")
        if case == "filter":
            return httpx.Response(400, json={"error": {"code": "content_filter", "message": echo}})
        if case in ("html", "empty"):
            return httpx.Response(200, text="\r\n" + ("<html>" + echo if case == "html" else ""))
        if case == "recovery" and len(seen) == 1:
            raise RuntimeError("Event loop is closed")
        if case == "protocol":
            raise httpx.RemoteProtocolError(echo)
        if case == "unexpected":
            raise RuntimeError(echo) from OSError("x" * 600 + FIRST)
        if case == "stream_unexpected":
            raise RuntimeError(echo)
        if case == "unread":
            response = httpx.Response(503, request=request, stream=httpx.ByteStream(b""))
            raise httpx.HTTPStatusError(echo, request=request, response=response)
        if case == "encode":
            raise UnicodeEncodeError("ascii", "é", 0, 1, echo)
        if case in ("read", "stream_read", "connect", "unexpected") or (case == "fallback" and len(seen) > 1):
            raise {"connect": httpx.ConnectError, "unexpected": RuntimeError}.get(case, httpx.ReadError)(echo)
        return httpx.Response(401 if case.startswith("switch") else 503,
                              text=echo + (f" {NEXT}" if case == "switch" and len(seen) > 1 else ""))

    async with httpx.AsyncClient(base_url="https://fake.example", transport=httpx.MockTransport(reply)) as http:
        async def get_client():
            return http

        client = provider(LLMConfig(api_key=FIRST, model="fake-model", key_switch=switch,
                                    fallback_model=FIRST if case == "fallback" else ""))
        monkeypatch.setattr(client, "_get_client", get_client)
        async def no_wait(delay):
            return None
        monkeypatch.setattr("asyncio.sleep", no_wait)
        monkeypatch.setattr(client, "_egress_target", lambda: None)
        monkeypatch.setattr("kazma_core.llm_stream.stream_enabled", lambda: True)
        with pytest.raises(LLMError) as caught:
            if case.startswith("stream"):
                async for _ in client.chat_stream([{"role": "user", "content": "hello"}]):
                    pytest.fail("unexpected delta")
            else:
                await client.chat([{"role": "user", "content": "hello"}])
    count = 2 if case in ("fallback", "stream_unexpected", "recovery", "field") else 1
    if case == "credit" and provider == AnthropicProvider:
        count = 4
    assert seen == ([FIRST, NEXT] if case == "switch" else [FIRST] * count)
    assert never_connected(caught.value) == (case == "connect")
    assert not getattr(client, "_call_keys", {})
    if case == "unexpected" and provider != AnthropicProvider:
        assert "RuntimeError: refused" in caplog.text and "llm_provider.py:" in caplog.text
    if case == "quota":
        assert key_failure(caught.value)[0] == "no_credit"
    if case in ("html", "empty"):
        assert ("an HTML page" if case == "html" else "an empty body") in str(caught.value)
    if case in ("body", "stream"):
        assert "503" in str(caught.value) and caught.value.transient
    for output in (str(caught.value), caplog.text, "".join(traceback.format_exception(caught.value))):
        for secret in (FIRST, NEXT, "hiddenword"):
            assert secret not in output
    assert all(len(r.getMessage().splitlines()) == 1 and not r.exc_info
               for r in caplog.records if r.name.startswith("kazma_core.") and "llm" in r.name)


def test_key_forms():
    from kazma_core.errors import redact_provider_keys as mask
    for dummy in ("ollama", "lm-studio", "null"):
        assert mask(dummy, dummy) == dummy
    for word in ("fake\npart", "fake\tpart", "fake\\part"):
        assert mask(repr(word)[1:-1], word) == "<redacted>"
    assert mask("fake%2bword/part%3dtail", "fake+word/part=tail") == "<redacted>"

    assert mask("prefox fox_fox fox2", "fox") == "prefox <redacted>_<redacted> fox2"
    for echo in ("fake/word", r"fake\/word", "fake%2fword", "fake%2Fword"):
        assert mask(echo, "fake/word\u200f") == "<redacted>"
        assert mask("x" * 297 + echo, "fake/word") == "x" * 297
