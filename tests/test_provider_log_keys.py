"""Provider diagnostics keep status and reason while masking echoed credentials."""
from __future__ import annotations

import logging

import httpx
import pytest

from kazma_core.anthropic_llm import AnthropicProvider
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider

FIRST = "fakeFirstWord"
NEXT = "fakeNextWord"


@pytest.mark.parametrize("provider", [LLMProvider, AnthropicProvider])
@pytest.mark.parametrize("case", ["fallback", "body", "unread", "connect", "read", "encode", "unexpected",
                                  "stream", "stream_read", "switch", "switch_error"])
async def test_echo(provider, case, monkeypatch, caplog):
    if case == "fallback" and provider is AnthropicProvider:
        case = "stream_unexpected"
    caplog.set_level(logging.DEBUG)
    echo = f"refused {FIRST}\r\npassword=hiddenword"
    seen = []

    def switch(key, exc):
        if case == "switch_error":
            raise RuntimeError(echo)
        return NEXT if case == "switch" else None

    def reply(request):
        seen.append(client.config.api_key)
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
                              text=echo + (f" {NEXT}" if len(seen) > 1 else ""))

    async with httpx.AsyncClient(base_url="https://fake.example", transport=httpx.MockTransport(reply)) as http:
        async def get_client():
            return http

        client = provider(LLMConfig(api_key=FIRST, model="fake-model", key_switch=switch,
                                    fallback_model=FIRST if case == "fallback" else ""))
        monkeypatch.setattr(client, "_get_client", get_client)
        monkeypatch.setattr(client, "_egress_target", lambda: None)
        monkeypatch.setattr("kazma_core.llm_stream.stream_enabled", lambda: True)
        with pytest.raises(LLMError) as caught:
            if case.startswith("stream"):
                async for _ in client.chat_stream([{"role": "user", "content": "hello"}]):
                    pytest.fail("unexpected delta")
            else:
                await client.chat([{"role": "user", "content": "hello"}])
    assert seen == ([FIRST, NEXT] if case == "switch" else [FIRST] * (2 if case in ("fallback", "stream_unexpected") else 1))
    if case in ("body", "stream"):
        assert "503" in str(caught.value) and caught.value.transient
    for output in (str(caught.value), caplog.text):
        for secret in (FIRST, NEXT, "hiddenword"):
            assert secret not in output
    assert all(len(r.getMessage().splitlines()) == 1 and not r.exc_info
               for r in caplog.records if r.name.startswith("kazma_core.") and "llm" in r.name)


def test_key_forms():
    from kazma_core.errors import redact_provider_keys as mask

    assert mask("prefox fox_fox fox2", "fox") == "prefox <redacted>_<redacted> fox2"
    for echo in ("fake/word", r"fake\/word", "fake%2fword", "fake%2Fword"):
        assert mask(echo, "fake/word\u200f") == "<redacted>"
        assert mask("x" * 297 + echo, "fake/word") == "x" * 297
