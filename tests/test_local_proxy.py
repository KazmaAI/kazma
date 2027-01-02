"""Only the final dial is redirected to 127.0.0.1. HTTPX chooses the port."""
from __future__ import annotations

import os
import urllib.request

import anyio
import httpx
import pytest

from kazma_core.llm_provider import LLMConfig, LLMProvider
from kazma_core.voice.tts import _nvidia_tts_provider
from tests.test_proxy_gets_the_checked_address import _Site


@pytest.mark.parametrize("source", ["http_proxy", "HTTP_PROXY", "ALL_PROXY", "system"])
async def test_proxy(monkeypatch, source):
    tcp = anyio.connect_tcp
    monkeypatch.setattr(anyio, "connect_tcp", lambda remote_host, **kw: tcp("127.0.0.1", **kw))
    monkeypatch.setattr(LLMProvider, "_sync_gateway", lambda self: None)
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            monkeypatch.delenv(key)
    async with _Site("direct") as origin, _Site("proxy") as proxy:
        address = f"http://127.0.0.1:{proxy.port}"
        if source == "system":
            monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": address})
            monkeypatch.setattr(httpx._utils, "getproxies", urllib.request.getproxies)  # imported by value
        else:
            monkeypatch.setenv(source, address)
        local = "localhost LoCaLhOsT. x.y.LOCALHOST. 127.0.0.1 127.8.9.10. [::1] [::ffff:127.1.2.3] 0.0.0.0".split()
        for host in ("192.168.1.5", "localhost.example.org", *local):
            url = f"http://{host}:{origin.port}/v1"
            async with await LLMProvider(LLMConfig(url, "dummy"))._get_client() as http:
                await http.post("chat/completions", json={"messages": []})
            monkeypatch.setenv("NVIDIA_TTS_URL", url)
            assert await _nvidia_tts_provider()("test", api_key="dummy")
            assert (len(origin.got), len(proxy.got)) == ((2, 0) if host in local else (0, 2)), host
            origin.got.clear()
            proxy.got.clear()
