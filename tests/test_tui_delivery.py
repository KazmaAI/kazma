"""One original POST, cursor-only recovery, and a single authoritative answer."""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from kazma_tui.client import TerminalClient
from kazma_tui.turn import Turn
from kazma_ui.sse_chat._streaming import _frame_from_journaled
from tests.e2e._unified_turn_harness import Script, new_session_id, sse_frames

logger = logging.getLogger(__name__)


def frame(kind, seq, content="", **kw):
    return _frame_from_journaled(dict(type=kind, seq=seq, data=dict(turn_id="mine", content=content, **kw)),
                                 replay=False)


def stream(text):
    return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["complete", "dropped", "timeout", "pause", "gap", "incomplete", "shutdown"])
async def test_delivery(end):
    turn = Turn(new_session_id())
    final = Script([], final="authoritative").respond([]).content
    bodies, paints = [], []

    def server(req):
        if req.url.path.endswith("/status"):
            return httpx.Response(200, json={"generating": end != "incomplete", "paused": end == "pause"})
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json=[
                dict(role="assistant", turn_id="previous", content="wrong", lifecycle="closed"),
                dict(role="assistant", turn_id="mine", content=final, lifecycle="closed" if end == "gap" else "open"),
            ])
        bodies.append(json.loads(req.content))
        if len(bodies) == 1:
            if end == "timeout":
                raise httpx.ReadTimeout("fixture")
            data = frame("token", 1, "draft")
            if end == "complete":
                data += frame("done", 2, "interim") + frame("turn_complete", 3, final)
            if end == "pause":
                data += frame("approval_required", 2, interrupt_id="gate")
            if end == "shutdown":
                data += frame("done", 2, stopped_for_shutdown=True)
            return stream(data)
        if end == "pause":
            return stream("")
        if end == "gap":
            return stream(frame("resumed", 5, gap=True))
        return stream(frame("token", 1, "draft") + frame("done", 2, final))

    client = TerminalClient()
    async with httpx.AsyncClient(transport=httpx.MockTransport(server), base_url="http://test") as http:
        client.http = http
        await turn.run(client, text="hi", model="p:m", workspace_id="w",
                       paint=lambda: paints.append((turn.state, turn.draft)))
    assert sum("message" in b for b in bodies) == 1
    assert bodies[0]["model"] == "p:m" and bodies[0]["workspace_id"] == "w"
    if end in ("dropped", "gap"):
        assert bodies[1:] == [{"session_id": turn.session, "last_event_id": 1}]
    if end in ("timeout", "incomplete", "shutdown"):
        assert turn.state == "recover" and not turn.answer
    elif end == "pause":
        assert bodies[1:] == [{"session_id": turn.session, "last_event_id": 2}]
        assert turn.state == "wait" and ("wait", "draft") in paints
    else:
        assert turn.answer == final and turn.state == "closed"
        assert paints[0] == ("open", "draft") and turn.draft == "draft"


def test_turn_identity_and_replay():
    turn = Turn("s", turn_id="mine")
    raw = frame("token", 1, "a")
    for record in sse_frames(stream(raw)):
        turn.apply(record["event"], record["data"])
    turn.apply("token", {"turn_id": "other", "content": "wrong"})
    turn.apply("approval_required", {"replay": True, "interrupt_id": "expired"})
    assert turn.state == "open" and turn.draft == "a"


@pytest.mark.asyncio
async def test_visible_draft_pause_and_resume():
    import asyncio
    from textual.app import App
    from kazma_tui.chat import ChatPanel
    from kazma_tui.i18n import word

    draft, resume, paused, finish = (asyncio.Event() for _ in range(4))

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield frame("token", 1, "[preview]").encode()
            draft.set()
            await resume.wait()
            yield frame("approval_required", 2, interrupt_id="g", thread_id="t").encode()
            yield frame("turn_complete", 3, interrupted=True).encode()
            paused.set()
            await finish.wait()
            yield frame("turn_complete", 4, "wrong").replace("mine", "another").encode()
            yield frame("turn_complete", 5, "answer").encode()

    class Shell(App):
        def compose(self):
            yield ChatPanel()

    def server(req):
        assert req.url.path == "/api/chat/stream"
        return httpx.Response(200, stream=Body(), headers={"content-type": "text/event-stream"})

    app = Shell()
    app.terminal_client = TerminalClient()
    async with httpx.AsyncClient(transport=httpx.MockTransport(server), base_url="http://test") as http:
        app.terminal_client.http = http
        async with app.run_test() as pilot:
            chat = app.query_one(ChatPanel)
            chat._workspace_id, chat._session_id = "w", new_session_id()
            worker = chat.run_worker(chat.write_stream("question"))
            await asyncio.wait_for(draft.wait(), 4)
            await pilot.pause()
            preview = chat.query_one("#chat-draft")
            assert preview.region.height and "[preview]" in str(preview.render())
            assert not chat._last_response
            resume.set()
            await asyncio.wait_for(paused.wait(), 4)
            assert chat._turn.state == "wait" and word("turn.wait") in str(preview.render())
            finish.set()
            await worker.wait()
            assert chat._last_response == "answer" and "[preview]" not in str(preview.render())
            assert [m["content"] for m in chat._messages] == ["question", "answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("case", [
    "large", "empty", "deleted", "yolo", "reset", "compact", "model", "waiting",
    "answering", "key", "budget", "steer", "deleted_at_write", "attach",
])
async def test_route_refusal(monkeypatch, case, lang):
    from contextlib import ExitStack
    from unittest.mock import AsyncMock, Mock

    from fastapi import FastAPI
    from kazma_core import config_store
    from kazma_core.spaces import scope
    from kazma_ui import i18n, session_manager, sse_chat

    monkeypatch.setattr(i18n, "_install_lang", lang)
    sid = new_session_id()
    store = Mock()
    store.get.return_value = Mock(session_id=sid, thread_id=sid, messages=[])
    if case in ("deleted", "attach"):
        store.get.side_effect = session_manager.ChatDeleted(sid)
    monkeypatch.setattr(session_manager, "get_session_manager", lambda: store)
    monkeypatch.setattr(config_store, "_config_store", Mock())
    monkeypatch.setattr("kazma_core.spaces.features.command_refusal", lambda *_: "disabled")
    monkeypatch.setattr("kazma_core.spaces.person_models.refusal", lambda *_: True)
    monkeypatch.setattr("kazma_ui.sse_chat._capacity.yolo_turn_open", lambda _: True)
    refused = {"message": "busy"}
    monkeypatch.setattr(sse_chat, "_turn_control", AsyncMock(
        return_value=refused if case in ("reset", "compact", "answering") else None))
    monkeypatch.setattr(sse_chat, "_card_waits_on_someone_else",
                        AsyncMock(return_value="Sam" if case == "waiting" else None))
    monkeypatch.setattr(sse_chat, "_steer_chat_task", AsyncMock(return_value=refused if case == "steer" else False))
    mutate = Mock(return_value=None)
    monkeypatch.setattr(sse_chat, "_mutate_session", mutate)
    persist = Mock()
    monkeypatch.setattr(sse_chat, "_persist_instant_turn", persist)
    breaker = Mock()
    breaker.should_halt.return_value = case == "budget"
    app = FastAPI()
    app.include_router(sse_chat.create_sse_chat_router(
        cost_breaker=breaker, provider_profile={"base_url": "https://example.invalid"} if case == "key" else {},
    ))
    msg = {"large": "x" * 512001, "empty": "", "yolo": "/yolo", "reset": "/reset",
           "compact": "/compact", "key": "hi" if lang == "en" else "مرحبا"}.get(case, "hi")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        body = {"last_event_id": 1, "session_id": sid} if case == "attach" else {
            "message": msg, "session_id": sid, "model": "blocked" if case == "model" else "",
        }
        with ExitStack() as context:
            if case in ("model", "yolo"):
                context.enter_context(scope.as_if_enforced())
                context.enter_context(scope.bind_scope("team", "member"))
            response = await http.post("/api/chat/stream", json=body)
    assert response.status_code == 200
    assert mutate.call_count == int(case == "deleted_at_write") and not persist.called
    event, = sse_frames(response)
    if case == "attach":
        assert event["data"]["code"] == "chat_deleted" and "taken" not in event["data"]
        return
    assert event["event"] == "error" and event["data"]["taken"] is False
    reason = {"large": "chat.message_too_large", "empty": "chat.message_empty",
              "budget": "chat.budget_used_up"}.get(case)
    if reason or case == "key":  # the missing key's sentence follows the message's language
        said = event["data"]["content"]
        assert "{" not in said and (case == "key" or said == i18n.t(reason, lang))
        assert any("\u0600" <= letter <= "\u06ff" for letter in said) is (lang == "ar")
    turn = Turn(sid)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: stream(response.text)),
                                 base_url="http://test") as http:
        await turn._read(http, {"message": msg}, lambda: None)
    assert turn.state == "unsent" and turn.error == event["data"]["content"]


@pytest.mark.asyncio
async def test_a_turn_that_fails_after_the_save_is_not_given_back(monkeypatch):
    """The message is saved: sending it again would run it twice."""
    from unittest.mock import AsyncMock, Mock

    from fastapi import FastAPI
    from kazma_ui import session_manager, sse_chat

    async def attach(*_args, **_kwargs):
        raise RuntimeError("broker gone")
        yield

    monkeypatch.setattr(sse_chat, "_drive_graph_to_journal", AsyncMock())
    monkeypatch.setattr(sse_chat, "_sse_attach_stream", attach)
    app, sid = FastAPI(), new_session_id()
    app.include_router(sse_chat.create_sse_chat_router(graph=Mock(aget_state=AsyncMock(return_value=None))))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.post("/api/chat/stream", json={"message": "hi", "session_id": sid})
    event = [e for e in sse_frames(response) if e["event"] == "error"][-1]
    assert event["data"]["content"] and "taken" not in event["data"]
    rows = session_manager.get_session_manager().get(sid).messages
    assert [r["content"] for r in rows if r["role"] == "user"] == ["hi"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["old", "kept", "restore", "refused", "http", "resume", "zero", "late"])
async def test_error_reason_and_history(monkeypatch, case):
    from unittest.mock import Mock

    from kazma_tui.chat import ChatPanel
    from kazma_tui.i18n import word
    from kazma_ui import session_manager, sse_chat
    from textual.app import App
    from textual.widgets import Input, RichLog

    class Shell(App):
        def compose(self):
            yield ChatPanel()

    sid = new_session_id()
    reason = "[bold]رفض[/bold]\x1b\x07\r\n password=hidden123 " + "z" * 2000
    payload = {"content": reason}
    if case in ("refused", "resume", "late", "zero"):
        payload["taken"] = 0 if case == "zero" else False
    raw = sse_chat._sse_frame("error", payload)
    if case in ("kept", "restore"):
        store = Mock()
        store.chat_deleted.return_value = case == "kept"
        monkeypatch.setattr(session_manager, "get_session_manager", lambda: store)
        raw = sse_chat._not_run_frame(sid, sid, -1)
        assert "taken" not in next(sse_frames(stream(raw)))["data"]
    if case == "late":
        raw = frame("token", 1, "started") + raw

    def server(req):
        if req.method == "GET":
            raise httpx.ReadTimeout("workspace unavailable")
        return httpx.Response(403) if case == "http" else stream(raw)

    app = Shell()
    app.terminal_client = TerminalClient()
    async with httpx.AsyncClient(transport=httpx.MockTransport(server), base_url="http://test") as http:
        app.terminal_client.http = http
        if case == "resume":
            turn = Turn(sid)
            await turn._read(http, {"last_event_id": 1}, lambda: None)
            assert turn.state == "failed" and turn.error
            return
        async with app.run_test(size=(120, 40)):
            chat = app.query_one(ChatPanel)
            box = chat.query_one("#chat-input", Input)
            box.value = "next"
            prior = {"role": "user", "content": "hello"}
            chat._messages.append(prior)
            await chat.write_stream("hello", " hello")
            shown = "".join(line.text for line in chat.query_one("#chat-log", RichLog).lines)
            returned = case in ("refused", "http")
            assert box.value == (" hello next" if returned else "next")
            assert chat._messages[0] is prior and len(chat._messages) == (1 if returned else 2)
            if case in ("kept", "restore"):
                assert next(sse_frames(stream(raw)))["data"]["content"] in shown
            elif case != "http":
                assert "[bold]رفض[/bold]" in shown and "hidden123" not in shown
                assert len(chat._turn.error) <= 600 and chat._turn.error.isprintable()
                words = " ".join(" ".join(line.text for line in chat.query_one("#chat-log", RichLog).lines).split())
                assert (word("turn.message_back_in_front") in words) is returned


def test_server_error_is_bounded_plain_text():
    from unittest.mock import Mock
    from kazma_tui.chat import ChatPanel

    turn = Turn("s")
    turn.apply("error", {})
    assert not turn.error
    turn.apply("error", {"content": "[bold]literal[/bold] " + "x" * 5000})
    assert len(turn.error) <= 1000
    panel = Mock()
    ChatPanel.write(panel, "error", turn.error)
    shown = panel.query_one.return_value.write.call_args.args[0]
    assert "[bold]literal[/bold]" in shown.plain
