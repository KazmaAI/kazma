"""Delivery boundaries for the terminal's editable draft."""
from __future__ import annotations

import json
import logging
from unittest.mock import Mock

import httpx
import pytest
from textual._context import active_app

from kazma_tui.chat import ChatPanel
from kazma_tui.client import TerminalClient
from kazma_tui.i18n import word

logger = logging.getLogger(__name__)

BUDGET = "Session budget exceeded. Please restart."
SIZE = "Message too large (over 512,000 characters). Split it into parts."


@pytest.mark.asyncio
@pytest.mark.parametrize(("lang", "typed"), [("en", "  first\nsecond  "), ("ar", "  أول\nثان  ")])
@pytest.mark.parametrize("case", [
    "deleted", "budget", "size", "offline", "timeout", "403",
    "token", "tool_call", "hitl", "unknown", "journal", "cut",
])
async def test_terminal_delivery(monkeypatch, lang, typed, case):
    calls = []
    online = False

    def server(req):
        calls.append((req.method, req.url.host))
        if case == "offline" and not online:
            raise httpx.ConnectError("offline")
        if case == "timeout" and req.url.path == "/api/status":
            raise httpx.ReadTimeout("probe")
        if req.method == "GET":
            return httpx.Response(200, json={})
        if case == "cut":
            raise httpx.ReadError("after send")
        if case == "403":
            return httpx.Response(403)
        error = {
            "deleted": {"code": "chat_deleted", "content": "gone"},
            "size": {"content": SIZE},
            "journal": {"turn_id": "mine", "seq": 1, "content": BUDGET},
            "unknown": {"content": "Unexpected failure"},
        }.get(case, {"content": BUDGET})
        prefix = ""
        if case in ("token", "tool_call", "hitl"):
            prefix = f'event: {case}\ndata: {{"content":"started"}}\n\n'
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              text=prefix + f"event: error\ndata: {json.dumps(error)}\n\n")

    monkeypatch.setattr("kazma_tui.client._open", lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)))
    monkeypatch.setattr("kazma_tui.client.local_api.candidate_api_bases", lambda: ["http://local", "http://other"])
    pool = TerminalClient()
    panel = Mock(spec=ChatPanel)
    panel.app.terminal_client = pool
    panel._session_id = panel._thread_id = "chat"
    panel._session_model = ""
    panel._ensure_workspace_id.return_value = ""
    earlier = {"role": "user", "content": typed.strip()}
    panel._messages = [earlier]
    box = panel.query_one.return_value
    box.value, box.cursor_position = "", 0
    panel.app.theme_manager.language = lang
    token = active_app.set(panel.app)
    try:
        await ChatPanel.write_stream(panel, typed.strip(), typed)
        shown = " ".join(call.args[1] for call in panel.write.call_args_list)
        if case in ("deleted", "budget", "size", "offline", "timeout", "403"):
            assert box.value == typed
            assert panel._messages == [earlier] and panel._messages[0] is earlier
            assert word("turn.back") in shown and word("turn.recover") not in shown
        else:
            assert box.value == "" and len(panel._messages) == 2
            assert word("turn.recover") in shown and word("turn.back") not in shown
        if case in ("offline", "timeout"):
            assert all(method == "GET" for method, _ in calls)
            if case == "offline":
                online = True
                assert (await pool.http_client()).base_url.host == "local"
        else:
            assert calls.count(("POST", "local")) == 1
    finally:
        active_app.reset(token)
        await pool.close()
