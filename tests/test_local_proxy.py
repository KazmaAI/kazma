"""Only the final dial is redirected to 127.0.0.1. HTTPX chooses the port."""
from __future__ import annotations

import asyncio
import os
import socket
import urllib.request

import anyio
import httpx
import pytest

from kazma_core.llm_provider import LLMConfig, LLMProvider
from kazma_core.memory.embedder import OpenAICompatibleEmbedder
from kazma_core.security.peer_integrity import open_server
from kazma_core.voice.tts import _nvidia_tts_provider
from tests.test_proxy_gets_the_checked_address import _Site


@pytest.mark.parametrize("source", ["http_proxy", "HTTP_PROXY", "ALL_PROXY", "system"])
async def test_proxy(monkeypatch, source):
    tcp, sync = anyio.connect_tcp, socket.create_connection
    monkeypatch.setattr(socket, "create_connection", lambda addr, *a, **kw: sync(("127.0.0.1", addr[1]), *a, **kw))
    monkeypatch.setattr(anyio, "connect_tcp", lambda remote_host, **kw: tcp("127.0.0.1", **kw))
    monkeypatch.setattr(LLMProvider, "_sync_gateway", lambda self: None)
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            monkeypatch.delenv(key)
    reply = '{"data":[{"embedding":[1]}]}'
    async with _Site(reply) as origin, _Site(reply) as proxy:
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
            embed = OpenAICompatibleEmbedder(url, "dummy", "test", 1)
            with embed._ensure_client():
                assert await asyncio.to_thread(embed.encode, "test") == [1]
            assert (len(origin.got), len(proxy.got)) == ((3, 0) if host in local else (0, 3)), host
            origin.got.clear()
            proxy.got.clear()


class _Elsewhere(_Site):
    """Sends every request on to the address in its name."""

    async def _serve(self, reader, writer) -> None:
        self.got.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(f"HTTP/1.1 302 Found\r\nLocation: {self.name}\r\nContent-Length: 0\r\n\r\n".encode())
        await writer.drain()
        writer.close()


async def test_a_proxys_sign_in_stays_with_the_proxy(monkeypatch):
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            monkeypatch.delenv(key)
    async with _Site("here") as origin, _Elsewhere(f"http://127.0.0.1:{origin.port}/") as proxy:
        monkeypatch.setenv("http_proxy", f"http://me:word@127.0.0.1:{proxy.port}")

        def read() -> bytes:
            with open_server(urllib.request.Request("http://192.168.1.5/"), timeout=10) as answer:
                return answer.read()

        assert await asyncio.to_thread(read) == b"here"
    assert b"proxy-authorization" in proxy.got[0].lower()
    assert b"proxy-authorization" not in origin.got[0].lower()
