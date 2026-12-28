"""Discovery before the terminal sends a message."""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import Mock

import httpx
import pytest
from textual._context import active_app

from kazma_tui.chat import ChatPanel
from kazma_tui.client import TerminalClient, Unavailable
from kazma_tui.i18n import word

logger = logging.getLogger(__name__)
pytestmark = pytest.mark.asyncio


@pytest.fixture
async def discovery(monkeypatch):
    bases = ["http://local", "http://other"]
    server = Mock(side_effect=httpx.ConnectError("offline"))

    monkeypatch.setattr("kazma_tui.client._open", lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)))
    monkeypatch.setattr("kazma_tui.client.local_api.candidate_api_bases", lambda: bases)
    pool = TerminalClient()
    try:
        yield pool, bases, server
    finally:
        await pool.close()


@pytest.mark.parametrize(("lang", "typed"), [("en", "  first\nsecond  "), ("ar", "  أول\nثان  ")])
@pytest.mark.parametrize("case", ["offline", "timeout", "invalid"])
async def test_unreachable(discovery, lang, typed, case):
    pool, bases, server = discovery
    if case == "timeout":
        server.side_effect = httpx.ReadTimeout("probe")
    if case == "invalid":
        bases[1] = "http://host:port"
    panel = Mock(spec=ChatPanel, _session_id="chat", _thread_id="chat", _messages=[])
    panel.app.terminal_client = pool
    panel._session_model = panel._ensure_workspace_id.return_value = ""
    box = panel.query_one.return_value
    box.value, box.cursor_position = "", 0
    panel.app.theme_manager.language = lang
    token = active_app.set(panel.app)
    try:
        await ChatPanel.write_stream(panel, typed.strip(), typed)
        assert box.value == typed
        panel.write.assert_called_once_with("error", word("turn.unreachable") + " " + word("turn.back"))
        hosts = ["local", "other"] if case == "offline" else ["local"]
        requests = [call.args[0] for call in server.call_args_list]
        assert [(r.method, r.url.host, r.url.path) for r in requests] == [("GET", host, "/api/status") for host in hosts]
    finally:
        active_app.reset(token)


async def test_waiters_share_failure_then_search_again(discovery):
    pool, _, server = discovery
    results = await asyncio.gather(*(pool.http_client() for _ in range(5)), return_exceptions=True)
    assert all(isinstance(result, Unavailable) for result in results)
    assert server.call_count == 2
    server.side_effect = [httpx.ConnectError("offline"), httpx.Response(502), httpx.ConnectError("gone")]
    assert (await pool.http_client()).base_url.host == "other"
    with pytest.raises(Unavailable):
        await pool.json("GET", "/api/status")
    assert (await pool.http_client()).base_url.host == "other"
    assert server.call_count == 5


async def test_a_cancelled_search_is_not_a_failed_one(discovery):
    pool, _, server = discovery
    probing = asyncio.Event()

    async def hang(request):
        if probing.is_set():
            return httpx.Response(200)
        probing.set()
        await asyncio.Event().wait()

    server.side_effect = hang
    first = asyncio.create_task(pool.http_client())
    await probing.wait()
    waiting = asyncio.create_task(pool.http_client())
    await asyncio.sleep(0)  # it now stands behind the first search
    first.cancel()
    assert (await waiting).base_url.host == "local"
    with pytest.raises(asyncio.CancelledError):
        await first


async def test_a_mistyped_address_is_unavailable(discovery):
    pool, bases, _ = discovery
    bases[:] = ["http://host:port"]
    with pytest.raises(Unavailable):
        await pool.json("GET", "/api/status")


async def test_single_address_needs_no_probe(discovery):
    pool, bases, server = discovery
    bases.pop()
    assert (await pool.http_client()).base_url.host == "local"
    server.assert_not_called()
