"""A later turn that pauses, or is stopped, shows its own words and no others.

Live 2026-12-16, every time after a chat's first message: while a turn waited
for an approval its reply read the PREVIOUS turn's answer -- under a card
asking to delete a file, "Done. I wrote ..." -- and it was saved, so a reload
showed it too. Answered, the turn's real answer was printed twice, above and
below its approvals. Stopped, the turn kept the previous answer for good, the
page went on saying "Kazma is thinking..." until a reload, and the reload
called the stopped turn "Completed".

Every other approval test has one turn, so the last answer of the chat was
always this turn's. These have two, through the real graph and page. Run from
``tests/e2e/test_steady_turn_steps_browser.py``, which the browser CI job names.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

pytest.importorskip("playwright")
pytest.importorskip("httpx")
pytest.importorskip("uvicorn")

from tests.e2e._unified_turn_harness import (  # noqa: E402
    Harness,
    Script,
    Step,
    api_client,
    unified_turn_server,
)

from tests.e2e._waits import eventually, expect, keeps  # noqa: E402

FIRST, SECOND = "Kuwait City is the capital.", "The note is written."


class TwoTurns(Script):
    """"Capital?" is answered at once; the next message needs an approved
    file_write first. Counts the tool results of the running turn only."""

    def respond(self, messages: list[dict[str, Any]]) -> Any:
        from kazma_core.llm_provider import LLMResponse

        rows = [m for m in messages or [] if isinstance(m, dict)]
        roles = [str(m.get("role") or m.get("type") or "").lower() for m in rows]
        asked = max((i for i, r in enumerate(roles) if r in ("user", "human")), default=-1)
        if asked >= 0 and "capital" in str(rows[asked].get("content") or "").lower():
            return LLMResponse(content=FIRST, finish_reason="stop", model="harness")
        return super().respond(rows[asked + 1:])


#: The page's console and its turn requests, for a failure's message.
_LOG: list[str] = []


def _log_of(pg: Any) -> None:
    _LOG.clear()
    pg.on("console", lambda m: _LOG.append(f"{m.type}: {m.text}"[:300]))
    pg.on("pageerror", lambda e: _LOG.append(f"pageerror: {e}"[:300]))
    pg.on("request", lambda r: _LOG.append(f"{r.method} {r.url.split('/', 3)[-1]}"[:120])
          if r.method == "POST" else None)


def _send(pg: Any, text: str) -> None:
    pg.fill("#chat-input", text)
    pg.evaluate("() => window.KazmaChat.sendMessage()")


#: The last turn as the page draws it.
_LAST = """() => {
  const all = document.querySelectorAll('.message-assistant');
  const last = all[all.length - 1];
  if (!last) return {count: 0, text: '', header: '', live: 0};
  return {
    count: all.length,
    text: (last.innerText || '').replace(/\\s+/g, ' '),
    header: ((last.querySelector('.turn-header') || {}).innerText || '').replace(/\\s+/g, ' '),
    cls: (last.querySelector('.turn-header') || {}).className || '',
    live: last.querySelectorAll('.hitl-approval-card button:not([disabled])').length,
    running: last.querySelectorAll('.is-running, .state-running, .is-animated').length,
    spinning: [...last.querySelectorAll('.is-running, .state-running, .is-animated')].map((e) => e.outerHTML.slice(0, 300)),
  };
}"""


def _until(pg: Any, what: str, ready: Any, timeout: float = 60.0) -> dict[str, Any]:
    try:
        return eventually(pg, _last, ready, what, timeout=timeout * 1000)
    except AssertionError as exc:
        raise AssertionError(f"{exc}\nthe page's log:\n" + "\n".join(_LOG[-40:])) from None


def _last(pg: Any) -> dict[str, Any]:
    return pg.evaluate(_LAST)


def _stays_stopped(pg: Any) -> None:
    """Through the page's own 6 s status read, which must not undo it."""
    keeps(pg, _last, lambda seen: "Stopped" in seen["header"], "the stopped turn did not stay stopped", for_ms=7000)


def _paused_second_turn(pg: Any) -> dict[str, Any]:
    _send(pg, "What is the capital?")
    _until(pg, "the first turn ends", lambda s: FIRST in s["text"] and "is-completed" in s["cls"], 120)
    _send(pg, "Now write a note.")
    return _until(pg, "the second turn asks", lambda s: s["count"] == 2 and s["live"] > 0)


def _stored_last(harness: Harness, pg: Any) -> dict[str, Any]:
    sid = pg.evaluate("() => window.KazmaChat.currentSessionId()")
    with api_client(harness.base) as client:
        answer = client.get(f"{harness.base}/api/chat/sessions/{sid}/messages").json()
    messages = answer if isinstance(answer, list) else answer["messages"]
    return messages[-1]


LONG = ("The note is written and checked against what you asked for. It holds one line, the folder has "
        "nothing else in it, and nothing was sent anywhere.")


#: How long the model holds its answer back while the person presses Stop.
HELD_S = 30.0


def _held_after_a_tool() -> Any:
    """The model answers a tool's result only after :data:`HELD_S`: a turn
    with a step done, and the next thinking."""
    from kazma_core.llm_provider import LLMProvider

    inner = LLMProvider.chat_stream

    async def chat_stream(self, messages, *a, **kw):
        if str((messages or [{}])[-1].get("role") or "").lower() == "tool":
            await asyncio.sleep(HELD_S)
        async for delta in inner(self, messages, *a, **kw):
            yield delta

    return mock.patch.object(LLMProvider, "chat_stream", chat_stream)


def _result_after_the_stop() -> Any:
    """The running tool's result is sent only once the stop has been taken."""
    from kazma_ui import sse_chat
    from kazma_ui.delivery import TurnBroker

    taken = threading.Event()
    emit, cancel = TurnBroker.emit, sse_chat.cancel_turn

    async def held(self, thread_id, frame):
        if frame.get("type") == "tool_result":
            assert await asyncio.to_thread(taken.wait, HELD_S), "nobody pressed Stop"
        return await emit(self, thread_id, frame)

    def cancelled(*args, **kwargs):
        try:
            return cancel(*args, **kwargs)
        finally:
            taken.set()

    return mock.patch.multiple(TurnBroker, emit=held), mock.patch.object(sse_chat, "cancel_turn", cancelled)


#: Notes the frames the socket handled. The page reads the stop's answer only
#: after the tool's result is one of them.
_ANSWER_AFTER_THE_RESULT = """() => {
  const store = window.Alpine.store('agent'), handle = store.handleSocketMessage, real = window.fetch;
  let came; const result = new Promise((done) => { came = done; });
  window.__handled = [];
  store.handleSocketMessage = function (frame) {
    const out = handle.call(this, frame);
    window.__handled.push(frame.type);
    if (frame.type === 'tool_result') came();
    return out;
  };
  window.fetch = async (url, options) => {
    const answer = await real(url, options);
    if (String(url).endsWith('/api/chat/stop')) await result;
    return answer;
  };
}"""


class LaterTurnCases:
    """Two turns in one chat. A class, so its fixtures are its own."""

    @pytest.fixture(params=["", "I will write the note now."], ids=["says nothing first", "says what it will do"])
    def narration(self, request) -> str:
        return request.param

    @pytest.fixture
    def harness(self, narration) -> Iterator[Harness]:
        script = TwoTurns(steps=[Step("file_write", {"path": "note.md", "content": "hello\n"}, narration)], final=SECOND)
        with unified_turn_server(script=script) as made:
            script.steps[0].args["path"] = os.path.join(made.workspace, "note.md")
            yield made

    @pytest.fixture
    def page(self, harness: Harness):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            pg = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
            _log_of(pg)
            try:
                pg.goto(f"{harness.base}/chat", wait_until="domcontentloaded", timeout=30000)
                pg.locator("#chat-input").wait_for(state="visible", timeout=20000)
                yield pg
            finally:
                browser.close()

    def test_a_paused_turn_never_shows_the_answer_before_it(self, page, harness, narration) -> None:
        seen = _paused_second_turn(page)
        assert FIRST not in seen["text"], f"the previous answer under a pending approval: {seen['text']}"
        assert narration in seen["text"]

        page.reload(wait_until="domcontentloaded")
        seen = _until(page, "the turn asks again after a reload", lambda s: s["count"] == 2 and s["live"] > 0)
        assert FIRST not in seen["text"], f"saved as this turn's reply: {seen['text']}"

    def test_an_approved_turn_prints_its_answer_once(self, page, harness, narration) -> None:
        _paused_second_turn(page)
        page.locator(".hitl-approval-card .hitl-approve:not([disabled])").last.click()
        seen = _until(page, "the approved turn ends", lambda s: SECOND in s["text"] and "is-completed" in s["cls"])
        assert seen["text"].count(SECOND) == 1 and FIRST not in seen["text"], seen["text"]

        page.reload(wait_until="domcontentloaded")
        seen = _until(page, "the finished turn after a reload", lambda s: SECOND in s["text"])
        assert seen["text"].count(SECOND) == 1 and FIRST not in seen["text"], seen["text"]

    def test_words_before_and_after_the_approval_keep_their_places(self, page, harness, narration) -> None:
        """A long answer, and a step of its own after the approval: what was said
        before the question, what was said after it, and the answer, each once
        and in that order -- live and after a reload."""
        harness.script.steps.append(Step("file_list", {"path": harness.workspace}, "Now I will look at the folder."))
        harness.script.final = LONG
        _paused_second_turn(page)
        page.locator(".hitl-approval-card .hitl-approve:not([disabled])").last.click()
        said = [t for t in (narration, "Now I will look at the folder.", LONG) if t]

        def in_order(text: str) -> None:
            assert [text.count(t) for t in said] == [1] * len(said), text
            assert sorted(said, key=text.index) == said, text

        in_order(_until(page, "the turn ends", lambda s: LONG in s["text"] and "is-completed" in s["cls"])["text"])
        page.reload(wait_until="domcontentloaded")
        in_order(_until(page, "the finished turn after a reload", lambda s: LONG in s["text"])["text"])

    def test_a_stopped_turn_says_so_at_once_and_after_a_reload(self, page, harness, narration) -> None:
        # A read asks for no approval: the turn is cut while it works.
        harness.script.steps[:] = [Step("file_list", {"path": harness.workspace}, narration)]
        _send(page, "What is the capital?")
        _until(page, "the first turn ends", lambda s: FIRST in s["text"] and "is-completed" in s["cls"], 120)
        with _held_after_a_tool():
            _send(page, "Now look at the folder.")
            _until(page, "the second turn works", lambda s: s["count"] == 2 and "list" in s["text"].lower())
            page.locator("#send-btn").click()  # Stop, while it generates
            stopped = _until(page, "the stopped turn settles without a reload",
                             lambda s: "Stopped" in s["header"] and s["running"] == 0, 20)
            assert FIRST not in stopped["text"] and "thinking" not in stopped["text"].lower(), stopped["text"]
            _stays_stopped(page)

            stored = eventually(page, lambda pg: _stored_last(harness, pg),
                                lambda row: not row.get("open") and not row.get("pending"),
                                "the stopped turn was never closed in the store", timeout=15000)
            assert FIRST not in str(stored.get("content") or ""), stored
            page.reload(wait_until="domcontentloaded")
            again = _until(page, "the stopped turn after a reload", lambda s: s["count"] == 2 and s["running"] == 0)
            assert FIRST not in again["text"], f"saved as the stopped turn's reply: {again['text']}"
            assert "Stopped" in again["header"], again

    @pytest.mark.parametrize("narration", [""], indirect=True, ids=["says nothing first"])
    @pytest.mark.parametrize("lang", ["en", "ar"])
    def test_a_stop_answered_after_the_last_step_settles(self, page, harness, narration, lang) -> None:
        """The order that left "Stopping..." until a reload (CI, 2026-12-25)."""
        from kazma_ui.i18n import t

        words = t("chat.phase_cancelled", lang)
        page.context.add_cookies([{"name": "kazma-lang", "value": lang, "url": harness.base}])
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("() => !!window.KazmaChat && !!window.Alpine", timeout=20000)
        page.evaluate(_ANSWER_AFTER_THE_RESULT)
        harness.script.steps[:] = [Step("file_list", {"path": harness.workspace}, narration)]
        _send(page, "What is the capital?")
        _until(page, "the first turn ends", lambda s: FIRST in s["text"] and "is-completed" in s["cls"], 120)
        page.wait_for_function("() => window.__handled.includes('turn_complete')", timeout=20000)
        tool = page.locator(".message-assistant").nth(1).locator(".turn-tool")
        result_held, stop_seen = _result_after_the_stop()
        with result_held, stop_seen, _held_after_a_tool():
            _send(page, "Now look at the folder.")
            expect(tool).to_have_count(1, timeout=20000)
            page.locator("#send-btn").click()
            stopped = _until(page, "the stopped turn settles without a reload", lambda s: words in s["header"], 20)
            assert FIRST not in stopped["text"], stopped
            expect(tool, "what the turn did is kept").to_have_count(1)

    def test_a_turn_stopped_at_its_approval_is_stopped(self, page, harness, narration) -> None:
        """No run to cancel: the turn waits for a person, who stops it instead."""
        _paused_second_turn(page)
        page.locator(".turn-header-stop:visible").last.click()
        stopped = _until(page, "the stopped turn settles without a reload",
                         lambda s: "Stopped" in s["header"] and s["live"] == 0, 20)
        assert FIRST not in stopped["text"], stopped["text"]
        _stays_stopped(page)
        page.reload(wait_until="domcontentloaded")
        again = _until(page, "the stopped turn after a reload", lambda s: s["count"] == 2)
        assert "Stopped" in again["header"] and again["live"] == 0, again
        assert not os.path.exists(harness.script.steps[0].args["path"]), "a stopped turn wrote its file"

    def test_a_tool_cut_by_a_stop_does_not_go_on_spinning(self, page, harness, narration) -> None:
        """Stop, pressed while a tool ran: no later frame paints the turn, so
        its row spun under "Stopped" until a reload (2026-12-23)."""
        page.wait_for_function("() => !!window.KazmaChat")
        page.evaluate("""() => {
            const emit = (type, more) => window.KazmaChat.applyTurnEvent({turn_id: 'cut-turn', type, ...more});
            emit('tool_start', {seq: 1, tool_call_id: 'c-done', tool_name: 'file_read'});
            emit('tool_result', {seq: 2, tool_call_id: 'c-done', tool_name: 'file_read', result: 'read'});
            emit('tool_start', {seq: 3, tool_call_id: 'c-cut', tool_name: 'file_list'});
        }""")
        state = page.locator(".message-assistant .turn-tool .turn-tool-state")
        expect(state).to_have_count(2)
        expect(state.last).to_have_attribute("data-mark", "run")
        page.evaluate("() => window.KazmaChat.applyTurnEvent({turn_id: 'cut-turn', type: 'stopped', seq: 4})")
        expect(state.last).to_have_attribute("data-mark", "cut")
        expect(state.last).to_have_text("\u2298")
        expect(state.first, "a finished tool keeps its mark").to_have_attribute("data-mark", "ok")
        eventually(page, _last, lambda seen: seen["running"] == 0)

    def test_a_running_turn_can_be_stopped_after_a_reload(self, page, harness, narration) -> None:
        """The composer offered an empty Send over a turn still running."""
        harness.script.steps[:] = [Step("file_list", {"path": harness.workspace}, narration)]
        with _held_after_a_tool():
            _send(page, "Please look at the folder.")
            _until(page, "the turn works", lambda s: s["count"] == 1 and "list" in s["text"].lower(), 120)
            page.reload(wait_until="domcontentloaded")
            page.locator("#send-btn.stop-mode").wait_for(state="visible", timeout=20000)
            page.locator("#send-btn").click()
            _until(page, "the stopped turn says so", lambda s: "Stopped" in s["header"], 20)
