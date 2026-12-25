"""The chat of the terminal app against a Kazma that answers, refuses, or is not running.

What can go wrong for the owner: his message is sent twice, or never while the screen tells him to look for its
reply; after one failure the chat takes no more messages. The keys are pressed on the real screen, and the
Kazma it talks to is a small one of the test on a free port of this machine.
"""

from __future__ import annotations

import http.server
import json
import threading

import pytest
from kazma_tui.chat import ChatPanel
from kazma_tui.client import TerminalClient
from kazma_ui.sse_chat._streaming import _frame_from_journaled
from textual.app import App
from textual.widgets import Input, RichLog

pytestmark = pytest.mark.asyncio

ASKED, ANSWERED = "متى موعدنا", "موعدنا [الأحد] at 10."


class _Kazma(http.server.BaseHTTPRequestHandler):
    """Takes chat messages; ``sent`` is every one that arrived, ``status`` what each is answered with."""

    sent: list[str] = []
    status = 200

    def do_POST(self) -> None:  # noqa: N802
        self.sent.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["message"])
        said = {"turn_id": "mine", "content": ANSWERED}
        frames = "".join(_frame_from_journaled({"type": kind, "seq": seq, "data": said}, replay=False)
                         for seq, kind in enumerate(("done", "turn_complete"), 1))
        self._answer(self.status, "text/event-stream", frames.encode())

    def do_GET(self) -> None:  # noqa: N802
        self._answer(200, "application/json", b"{}")

    def _answer(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        return None


def _started(port: int = 0) -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _Kazma)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _stopped(server: http.server.ThreadingHTTPServer) -> None:
    server.shutdown()
    server.server_close()


class _Terminal(App):
    def __init__(self) -> None:
        super().__init__()
        self.terminal_client = TerminalClient()

    def compose(self):
        yield ChatPanel()

    async def on_unmount(self) -> None:
        await self.terminal_client.close()


async def _send(pilot, text: str) -> str:
    """Type *text*, press Enter; what the chat then shows."""
    await pilot.press(*("space" if key == " " else key for key in text), "enter")
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()
    return "\n".join(line.text for line in pilot.app.query_one("#chat-log", RichLog).lines)


async def test_messages_are_sent_once_and_one_that_was_not_is_said_and_kept(monkeypatch) -> None:
    monkeypatch.setattr(_Kazma, "sent", [])
    kazma = _started()
    port = kazma.server_port
    monkeypatch.setenv("KAZMA_PORT", str(port))
    monkeypatch.delenv("KAZMA_BASE_URL", raising=False)
    try:
        async with _Terminal().run_test(size=(120, 40)) as pilot:
            box = pilot.app.query_one("#chat-input", Input)
            await pilot.click("#chat-input")
            shown = await _send(pilot, ASKED)
            assert _Kazma.sent == [ASKED] and ASKED in shown and ANSWERED in shown and box.value == ""

            monkeypatch.setattr(_Kazma, "status", 500)
            assert "The turn failed." in await _send(pilot, "second")
            _stopped(kazma)
            shown = await _send(pilot, "third")
            assert "the message was not sent" in shown and box.value == "third", shown

            monkeypatch.setattr(_Kazma, "status", 200)
            kazma = _started(port)
            assert (await _send(pilot, "!")).count(ANSWERED) == 2
            assert _Kazma.sent == [ASKED, "second", "third!"]
    finally:
        _stopped(kazma)
