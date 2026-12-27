"""Provider diagnostics keep status and reason while masking echoed credentials."""
from __future__ import annotations

import logging
import traceback
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from kazma_core.anthropic_llm import AnthropicProvider
from kazma_core.azure_llm import AzureProvider
from kazma_core.bedrock_llm import BedrockProvider
from kazma_core.google_llm import GeminiProvider
from kazma_core.provider_keys import key_failure
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider, never_connected

FIRST, NEXT = "fakeFirstWord", "fakeNextWord"


@pytest.mark.parametrize("provider,case", [
    (kind, case) for kind in (LLMProvider, AnthropicProvider, AzureProvider, GeminiProvider)
    for case in "fallback body connect read encode unexpected stream stream_read switch switch_error quota protocol filter credit".split()
] + [(LLMProvider, case) for case in ("unread", "html", "empty", "recovery", "field", "charset", "timeout", "refused", "own")] + [(BedrockProvider, "credentials")])
async def test_echo(provider, case, monkeypatch, caplog):
    if case == "fallback" and provider is AnthropicProvider:
        case = "stream_unexpected"
    caplog.set_level(logging.DEBUG)
    echo = f"refused {FIRST}\r\npassword=hiddenword"
    seen = []
    if case == "credentials":
        client = provider(LLMConfig(api_key=FIRST), aws_access_key_id=NEXT, aws_secret_access_key="fake-third-word")
        assert client._log_text("x" * 494 + "fake-third-word") == "x" * 494
        monkeypatch.setattr(client, "_get_client", lambda: Mock(converse=Mock(side_effect=RuntimeError(echo))))
        with pytest.raises(LLMError) as failure:
            await client.chat([{"role": "user", "content": "hello"}])
        assert failure.value.__context__ is None
        return

    def switch(key, exc):
        if case == "switch_error":
            raise RuntimeError(echo)
        return NEXT if case == "switch" and key == FIRST else None

    def reply(request):
        seen.append(client.config.api_key)
        if case == "charset":
            return httpx.Response(500, headers={"content-type": "text/plain; charset=hex"}, content=b"bad")
        if case == "body":
            return httpx.Response(503, text=echo + "x" * 450 + " insufficient balance " + "x" * 40000)
        if case == "stream" or (case == "switch" and len(seen) == 2):
            client.reconfigure(api_key="fake-third-word")
        if case == "field" and len(seen) == 1:
            return httpx.Response(400, text="unsupported temperature " + echo)
        if case == "credit":
            return httpx.Response(429, text="insufficient balance " + echo)
        if case == "quota":
            return httpx.Response(401, text=f"{FIRST} api_key: insufficient_quota")
        if case == "filter":
            return httpx.Response(400, json={"error": {"code": "content_filter", "message": echo}})
        if case in ("html", "empty"):
            return httpx.Response(200, text="\r\n" + ("<html>" + echo if case == "html" else ""))
        if case == "recovery" and len(seen) == 1:
            raise RuntimeError("Event loop is closed")
        errors = {"protocol": httpx.RemoteProtocolError, "unexpected": RuntimeError, "stream_unexpected": RuntimeError,
                  "timeout": TimeoutError, "refused": ConnectionRefusedError, "connect": httpx.ConnectError,
                  "read": httpx.ReadError, "stream_read": httpx.ReadError}
        if case in errors or (case == "fallback" and len(seen) > 1):
            raise errors.get(case, httpx.ReadError)(echo) from OSError("reason " + FIRST + "x" * 5000)
        if case == "unread":
            response = httpx.Response(503, request=request, stream=httpx.ByteStream(b""))
            raise httpx.HTTPStatusError(echo, request=request, response=response)
        if case == "encode":
            raise UnicodeEncodeError("ascii", "é", 0, 1, echo)
        return httpx.Response(401 if case.startswith("switch") else 402 if case == "own" else 503,
                              text=echo + (f" {NEXT}" if case == "switch" and len(seen) > 1 else ""))

    async with httpx.AsyncClient(base_url="https://fake.example", transport=httpx.MockTransport(reply)) as http:
        client = provider(LLMConfig(api_key=FIRST, model="fake-model", key_switch=switch,
                                    fallback_model=FIRST if case == "fallback" else ""))
        monkeypatch.setattr(client, "_get_client", AsyncMock(return_value=http))
        monkeypatch.setattr("asyncio.sleep", AsyncMock())
        client._carries_own_key = "own" if case == "own" else ""
        monkeypatch.setattr(client, "_egress_target", lambda: None)
        monkeypatch.setattr("kazma_core.llm_stream.stream_enabled", lambda: True)
        with pytest.raises(LLMError) as caught:
            if case.startswith("stream"):
                async for _ in client.chat_stream([{"role": "user", "content": "hello"}]):
                    pytest.fail("unexpected delta")
            else:
                await client.chat([{"role": "user", "content": "hello"}])
    count = 2 if case in ("fallback", "stream_unexpected", "recovery", "field") else 1
    count = 4 if case == "credit" and provider == AnthropicProvider else count
    assert seen == ([FIRST, NEXT] if case == "switch" else [FIRST] * count)
    cause = caught.value.__cause__
    assert caught.value.__context__ in (None, cause) and never_connected(caught.value) == (case in ("connect", "refused"))
    if case in ("timeout", "refused"):
        assert isinstance(cause, TimeoutError if case == "timeout" else ConnectionRefusedError)
    if case in ("field", "own"):
        assert cause.response.status_code == (402 if case == "own" else 503) and "refused" in cause.response.text
    if case == "body":
        assert not key_failure(caught.value)[0] and len(cause.response.text) <= 4000
    assert not getattr(client, "_call_keys", {})
    if case == "unexpected" and provider != AnthropicProvider:
        assert "RuntimeError: refused" in caplog.text and "llm_provider.py:" in caplog.text
        assert "OSError: reason" in caplog.text and "x" * 4100 not in caplog.text
    if case == "quota":
        assert key_failure(caught.value)[0] == "no_credit"
    if case in ("html", "empty"):
        assert ("an HTML page" if case == "html" else "an empty body") in str(caught.value) and str(cause).endswith("(JSONDecodeError)")
    if case in ("body", "stream"):
        assert "503" in str(caught.value) and caught.value.transient
    said = caplog.text + str(caught.value) + "".join(traceback.format_exception(caught.value))
    assert not [secret for secret in (FIRST, NEXT, "hiddenword") if secret in said]
    assert all(len(r.getMessage().splitlines()) == 1 and not r.exc_info
               for r in caplog.records if r.name.startswith("kazma_core.") and "llm" in r.name)


def test_key_forms():
    from kazma_core.errors import redact_provider_keys as mask
    with pytest.raises(LLMError) as bare, LLMProvider(LLMConfig(api_key=FIRST))._call_key():
        raise LLMError("no cause")
    assert bare.value.__cause__ is None and all(mask(d, d) == d for d in ("ollama", "lm-studio", "null", "EMPTY", "test", "local", "localhost", "1"))
    assert all(mask(repr(w)[1:-1], w) == "<redacted>" for w in ("fake\npart", "fake\tpart", "fake\\part"))
    assert mask("fake%2bword/part%3dtail", "fake+word/part=tail") == "<redacted>"

    assert mask("prefox fox_fox fox2", "fox") == "prefox <redacted>_<redacted> fox2"
    for echo in ("fake/word", r"fake\/word", "fake%2fword", "fake%2Fword"):
        assert mask(echo, "fake/word\u200f") == "<redacted>"
        assert mask("x" * 297 + echo, "fake/word") == "x" * 297
