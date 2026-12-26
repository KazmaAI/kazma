"""The chat of the terminal app against a Kazma that answers, refuses, or is not running.

What can go wrong for the owner: his message is sent twice, or never while the screen tells him to look for its
reply; after one failure the chat takes no more messages. The keys are pressed on the real screen, and the
Kazma it talks to is a small one of the test on a free port of this machine.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from kazma_core.agent.slash_turns import rewrite_work_slash
from kazma_tui.chat import ChatPanel
from kazma_tui.client import TerminalClient
from kazma_tui.turn import Turn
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


class _Cut(_Kazma):
    """Takes the message and then goes away: before any answer, or in the middle of one."""

    how = "in the middle"

    def do_POST(self) -> None:  # noqa: N802
        self.sent.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["message"])
        self.close_connection = True
        if self.how == "in the middle":
            half = _frame_from_journaled({"type": "token", "seq": 1, "data": {"turn_id": "mine", "content": "half"}},
                                         replay=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(half) + 100))
            self.end_headers()
            self.wfile.write(half)


@pytest.fixture
def port(monkeypatch) -> int:
    """A port of this machine that nothing listens on, which the terminal app takes for Kazma's."""
    free = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Kazma)
    free.server_close()
    monkeypatch.setenv("KAZMA_PORT", str(free.server_port))
    monkeypatch.delenv("KAZMA_BASE_URL", raising=False)
    monkeypatch.setattr(_Kazma, "sent", [])
    return free.server_port


@pytest.mark.parametrize("how", ["before an answer", "in the middle"])
async def test_a_message_that_arrived_is_never_called_unsent(monkeypatch, port, how) -> None:
    """Put back in the box, it would be sent a second time."""
    monkeypatch.setattr(_Cut, "how", how)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _Cut)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        async with _Terminal().run_test(size=(120, 40)) as pilot:
            await pilot.click("#chat-input")
            shown = await _send(pilot, "pay")
            assert _Kazma.sent == ["pay"] and "was not sent" not in shown, shown
            assert pilot.app.query_one("#chat-input", Input).value == ""
    finally:
        _stopped(server)


@pytest.mark.parametrize("first, state", [
    (httpx.ConnectError, "unsent"), (httpx.ConnectTimeout, "unsent"), (httpx.ReadError, "recover"),
    (httpx.WriteError, "recover"), (httpx.ReadTimeout, "recover"), (httpx.RemoteProtocolError, "recover"),
])
async def test_only_a_connection_that_never_was_means_unsent(first, state) -> None:
    turn = Turn("s")
    turn._read = AsyncMock(side_effect=first("x"))
    client = Mock(http_client=AsyncMock(), json=AsyncMock(return_value={}))
    await turn.run(client, text="t", model="", workspace_id="", paint=Mock())
    assert turn.state == state


async def test_kazma_gone_while_its_answer_is_picked_up_is_not_unsent() -> None:
    turn = Turn("s")

    async def read(_http, body, _paint) -> None:
        if "message" not in body:
            raise httpx.ConnectError("gone")
        turn.turn_id, turn.cursor = "mine", 1
        raise httpx.ReadError("cut")

    turn._read = read
    client = Mock(http_client=AsyncMock(), json=AsyncMock(return_value={"generating": True}))
    await turn.run(client, text="t", model="", workspace_id="", paint=Mock())
    assert turn.state == "recover"


@pytest.mark.parametrize("status, answer, why", [
    (401, "", "did not accept the sign-in"), (413, "", "too long for Kazma"), (503, "", "cannot take messages"),
    (403, "", "may not send"), (404, "", "does not have this chat"), (429, "", "Too many messages"),
    (500, "", ""), (502, "", ""), (503, "config_store_unavailable", ""),
])
async def test_a_message_kazma_did_not_take_comes_back_with_the_reason(monkeypatch, port, status, answer, why) -> None:
    """The text was gone and a refused sign-in was not named. Where it may have arrived, it does not come back."""
    monkeypatch.setattr(_Kazma, "status", status)
    monkeypatch.setitem(globals(), "ANSWERED", answer)
    kazma = _started(port)
    try:
        async with _Terminal().run_test(size=(120, 40)) as pilot:
            await pilot.click("#chat-input")
            shown = " ".join((await _send(pilot, "pay")).split())
            kept = pilot.app.query_one("#chat-input", Input).value
            assert (why in shown and "not sent" in shown and kept == "pay") if why else (
                "not sent" not in shown and kept == ""), shown
    finally:
        _stopped(kazma)


async def test_a_message_not_sent_is_not_lost_when_newer_text_was_typed_meanwhile(monkeypatch, port) -> None:
    """On Windows a closed port takes seconds to be refused: time enough to type the next message."""
    typed, run = asyncio.Event(), Turn.run  # Linux refuses at once: there the try waits for the typing

    async def after_the_typing(*args, **kwargs) -> None:
        await typed.wait()
        await run(*args, **kwargs)

    monkeypatch.setattr(Turn, "run", after_the_typing)
    async with _Terminal().run_test(size=(120, 40)) as pilot:
        await pilot.click("#chat-input")
        await pilot.press(*"first", "enter", *"newer")
        typed.set()
        shown = await _send_nothing(pilot)
        box = pilot.app.query_one("#chat-input", Input).value
        assert box == "first newer" and "back in the box below, in front of what you typed" in shown, shown
        await pilot.press("!")
        assert pilot.app.query_one("#chat-input", Input).value == "first newer!", "the cursor stays where it was"


@pytest.mark.parametrize("typed", ["/research cats", "use the swarm to paint"])
async def test_what_comes_back_in_the_box_is_what_was_typed(port, typed) -> None:
    """Kazma's own instruction came back, and Enter wrapped it in a second one."""
    async with _Terminal().run_test(size=(120, 40)) as pilot:
        box = pilot.app.query_one("#chat-input", Input)
        await pilot.click("#chat-input")
        box.value = typed
        await pilot.press("enter")
        await _send_nothing(pilot)
        assert box.value == typed
        kazma = _started(port)
        try:
            await pilot.press("enter")
            await _send_nothing(pilot)
            assert _Kazma.sent == [rewrite_work_slash(typed)] and box.value == ""
        finally:
            _stopped(kazma)


async def _send_nothing(pilot) -> str:
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()
    return " ".join(word for line in pilot.app.query_one("#chat-log", RichLog).lines for word in line.text.split())


@pytest.mark.parametrize("status", [401, 403, 404, 413, 429, 503])
async def test_a_refusal_while_its_answer_is_picked_up_is_not_unsent(status) -> None:
    """The message was taken and began to be answered. Put back in the box, it would be sent a second time."""
    begun = _frame_from_journaled({"type": "token", "seq": 1, "data": {"turn_id": "mine", "content": "half"}}, replay=False)
    answers = [httpx.Response(200, headers={"content-type": "text/event-stream"}, text=begun), httpx.Response(status, json={})]
    turn = Turn("s")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: answers.pop(0)), base_url="http://kazma") as http:
        client = Mock(http_client=AsyncMock(return_value=http), json=AsyncMock(return_value={"generating": True}))
        await turn.run(client, text="pay", model="", workspace_id="", paint=Mock())
    assert not answers and turn.state != "unsent"


async def test_what_comes_back_keeps_its_letters_and_the_cursor_where_it_was(monkeypatch, port) -> None:
    tried, run = asyncio.Event(), Turn.run

    async def later(*args, **kwargs) -> None:
        await tried.wait()
        await run(*args, **kwargs)

    monkeypatch.setattr(Turn, "run", later)
    async with _Terminal().run_test(size=(120, 40)) as pilot:
        box = pilot.app.query_one("#chat-input", Input)
        await pilot.click("#chat-input")
        await pilot.press("space", *("space" if key == " " else key for key in "Call Ali"), "enter", *"now", "left", "left")
        tried.set()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        await pilot.press("X")
        assert box.value == " Call Ali nXow"
