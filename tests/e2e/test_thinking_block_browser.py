"""The model's thinking text shows in its own "Thinking" block above the
answer, in English and Arabic, and nowhere when the setting is off.

The owner's request of 2026-11-25 (``kazma_core/agent/show_thinking.py``).
The scripted model streams thinking text (``StreamDelta.thinking``, the
shape every provider client now yields) before its answer. Driven through
the real app and the real chat page, reached by the sidebar, in both
languages:

- with ``agent.show_thinking`` on, the block fills live, sits right above
  the answer, holds the thinking text as plain text (an HTML tag in it is
  text, not markup) in its own direction, with the catalog's label; the
  answer holds none of it; a reload draws the same block from the stored
  turn; it is open while the turn runs, closed by its end, and a click opens it;
- with the setting off (the negative control), no block and the same
  answer.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest import mock

import pytest

pytest.importorskip("playwright")
pytest.importorskip("uvicorn")

from tests.e2e._unified_turn_harness import (  # noqa: E402
    HARNESS_MODEL,
    Harness,
    Script,
    unified_turn_server,
)

from kazma_ui.turn_document import bounded_turn_thinking  # noqa: E402
from tests.e2e._waits import at_rest, eventually  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

ANSWER = "The meeting is on Thursday at ten."
THINKING = {
    "en": "The user asks when the meeting is. <b>bold?</b> I will check.",
    "ar": "يسأل المستخدم عن موعد الاجتماع. <b>غامق؟</b> سأتحقق.",
}
class _ThinkingScript(Script):
    def respond(self, messages: list[dict[str, Any]]) -> Any:
        resp = super().respond(messages)
        resp.model = HARNESS_MODEL
        return resp


def _asked(messages: Any) -> str:
    return next((str(m.get("content") or "") for m in reversed(list(messages or []))
                 if isinstance(m, dict) and m.get("role") == "user"), "")


@pytest.fixture(scope="module")
def harness() -> Iterator[Harness]:
    from kazma_core.llm_provider import LLMProvider
    from kazma_core.llm_stream import StreamDelta

    script = _ThinkingScript(steps=[], final=ANSWER)

    async def _chat_stream(self: Any, messages: Any, *a: Any, **kw: Any) -> Any:
        resp = script.respond(list(messages or []))
        thought = THINKING["ar" if "عربي" in _asked(messages) else "en"]
        for i in range(0, len(thought), 9):
            yield StreamDelta(thinking=thought[i:i + 9])
        text = str(resp.content or "")
        for i in range(0, len(text), 12):
            yield StreamDelta(content=text[i:i + 12])
        yield StreamDelta(response=resp)

    with unified_turn_server(script) as h, mock.patch.object(LLMProvider, "chat_stream", _chat_stream):
        yield h


def _setting(on: bool) -> None:
    from kazma_core.config_store import get_config_store

    get_config_store().set("agent.show_thinking", on, category="agent")


def _open(p, harness: Harness, lang: str, size: tuple[int, int] = (1280, 900)):
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": size[0], "height": size[1]})
    context.add_cookies([{"name": "kazma-lang", "value": lang, "url": harness.base}])
    page = context.new_page()
    # A new install's setup guide would cover the chat.
    page.route("**/api/setup/status", lambda route: route.fulfill(json={"ready": True}))
    # By the sidebar, as a person arrives: a soft navigation re-runs the
    # page's scripts and fetches the page the setting is drawn into.
    page.goto(f"{harness.base}/memory", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_function("() => !!window.Alpine", timeout=30000)
    page.evaluate("() => document.querySelector('.sidebar .nav-links a[href=\"/chat\"]').click()")
    page.wait_for_function("() => location.pathname === '/chat'", timeout=20000)
    page.locator("#chat-input").wait_for(state="visible", timeout=30000)
    page.wait_for_function("() => !!window.KazmaChat && !!window.KazmaStream", timeout=20000)
    return browser, page


_BLOCK_JS = """() => {
  const all = Array.from(document.querySelectorAll('.message-assistant'));
  const b = all[all.length - 1];
  if (!b) return null;
  const content = b.querySelector('.message-content');
  const kids = Array.from((content || b).children).map((n) => n.className.split(' ')[0]);
  const box = b.querySelector('.turn-flow-think');
  const body = box && box.querySelector('.turn-flow-think-body');
  const text = b.querySelector('.message-text');
  return {
    kids: kids,
    has: !!box,
    label: box ? box.querySelector('.turn-flow-think-title').textContent : '',
    body: body ? body.textContent : '',
    bodyHtml: body ? body.innerHTML : '',
    boldTags: body ? body.querySelectorAll('b').length : 0,
    dir: body ? body.getAttribute('dir') : '',
    shownDir: body ? (body.matches(':dir(rtl)') ? 'rtl' : 'ltr') : '',
    collapsed: box ? (!box.classList.contains('is-open') && !box.classList.contains('is-live')) : null,
    bodyVisible: body ? !body.hidden : false,
    answer: text ? text.textContent : '',
  };
}"""


def _ask(page, text: str) -> dict:
    page.wait_for_function("() => !window.KazmaChat.isGenerating()", timeout=30000)
    before = page.evaluate("() => document.querySelectorAll('.message-assistant').length")
    page.fill("#chat-input", text)
    page.evaluate("() => window.KazmaChat.sendMessage()")
    try:
        page.wait_for_function(
            "(n) => { const b = document.querySelectorAll('.message-assistant');"
            " const last = b[b.length - 1];"
            " return b.length > n && !!last.querySelector('.turn-header.is-completed'); }",
            arg=before, timeout=60000,
        )
    except Exception as exc:  # say what the page showed instead
        raise AssertionError(f"the turn did not finish: {page.evaluate(_BLOCK_JS)}") from exc
    page.wait_for_timeout(800)  # the post-turn resync and its render pass
    return page.evaluate(_BLOCK_JS)


def _reloaded(page) -> dict:
    page.reload(wait_until="domcontentloaded")
    page.wait_for_function(
        "() => !!document.querySelector('.message-assistant .message-text')"
        " && (document.querySelector('.message-assistant .message-text').textContent || '').length > 0",
        timeout=30000,
    )
    page.wait_for_timeout(800)
    return page.evaluate(_BLOCK_JS)


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_the_thinking_block_in_each_language(harness: Harness, lang: str) -> None:
    from playwright.sync_api import sync_playwright

    _setting(True)
    with sync_playwright() as p:
        browser, page = _open(p, harness, lang)
        try:
            live = _ask(page, "when is it?" if lang == "en" else "متى الاجتماع؟ عربي")
            want = THINKING[lang]
            assert live and live["has"], live
            assert live["body"] == want, live
            # Plain text: the tag in the thinking is text, never markup.
            assert live["boldTags"] == 0 and "&lt;b&gt;" in live["bodyHtml"], live
            assert live["dir"] == "auto" and live["shownDir"] == ("rtl" if lang == "ar" else "ltr"), live
            # In the flow, immediately above the answer, and never inside it.
            kids = live["kids"]
            assert kids.index("turn-flow-think") < kids.index("message-text"), kids
            assert live["answer"].strip() == ANSWER and "<b>" not in live["answer"], live
            assert want not in live["answer"], live
            assert live["collapsed"] is True and not live["bodyVisible"], live
            page.locator(".message-assistant .turn-flow-think-toggle").last.click()
            eventually(page, lambda page: page.evaluate(_BLOCK_JS),
                       lambda opened: opened["bodyVisible"] and opened["body"] == want)
            # A reload draws the same block. The closed duration is stored
            # on the thinking part, so the label is the catalog's thought_for.
            again = _reloaded(page)
            closed = "Thought for" if lang == "en" else "فكّر لمدة"
            assert again["has"] and again["body"] == want and again["label"].startswith(closed), again
            assert again["answer"].strip() == ANSWER, again
            assert again["collapsed"] is True and not again["bodyVisible"], again
            page.locator(".message-assistant .turn-flow-think-toggle").last.click()
            eventually(page, lambda page: page.evaluate(_BLOCK_JS),
                       lambda opened: opened["bodyVisible"] and opened["body"] == want)
        finally:
            browser.close()


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_negative_control_the_setting_off_shows_no_block(harness: Harness, lang: str) -> None:
    from playwright.sync_api import sync_playwright

    _setting(False)
    with sync_playwright() as p:
        browser, page = _open(p, harness, lang)
        try:
            live = _ask(page, "when is it?" if lang == "en" else "متى الاجتماع؟ عربي")
            assert live and not live["has"], live
            assert "turn-flow-think" not in live["kids"], live
            assert "turn-thinking" not in live["kids"], live
            assert live["answer"].strip() == ANSWER, live
            again = _reloaded(page)
            assert not again["has"] and again["answer"].strip() == ANSWER, again
        finally:
            browser.close()


# Steady while the turn runs, closed at its end (owner, 2026-12-27).
CALLS = {lang: [" ".join([said] * 120) for said in calls] for lang, calls in {
    "en": ["First I check the date.", "Now I read the calendar.", "It is Tuesday, so I answer."],
    "ar": ["أتحقق أولاً من التاريخ.", "الآن أقرأ التقويم.", "اليوم الثلاثاء، إذن أجيب."],
}.items()}
SIZES = {"phone": (390, 800), "desktop": (1280, 800)}

_STEADY_JS = r"""(calls) => {
  let seq = 0, turn = 'steady'; const problems = [], chat = document.getElementById('chat-messages');
  const last = (what) => [...chat.querySelectorAll('.message-assistant')].pop()?.querySelectorAll(what) || [];
  const toggles = () => [...last('.turn-flow-think-toggle')];
  const box = (i) => toggles()[i].parentNode.querySelector('.turn-flow-think-body');
  const shown = () => toggles().map((b, i) => (box(i).checkVisibility() ? box(i).textContent.trim() : ''));  // '' while closed
  const send = (type, more) => window.KazmaChat.applyTurnEvent({ turn_id: turn, seq: ++seq, type, ...more });
  const next = (id) => { turn = id; window.KazmaChat.beginVoiceTurn('And today?'); };
  const step = (type, more) => {  // while the turn runs, a block's text only grows
    const was = shown(); send(type, more); const now = shown();
    was.forEach((text, i) => { if (!(now[i] || '').startsWith(text)) problems.push([type, text.slice(-24), now[i]]); });
  };
  const think = (call) => calls[call].match(/.{1,60}/g).forEach((content) => step('thinking', { segment: 's#' + call, content }));
  const tool = (call, row = { tool_name: 'current_datetime', tool_call_id: 'c' + call }) => [['token', { content: `Step ${call}. ` }],
    ['tool_start', row], ['tool_result', { ...row, result: 'ok' }]].forEach((one) => step(...one));
  const run = () => { think(0); tool(0); think(1); tool(1); think(2); step('token', { content: 'Tuesday.' }); };
  const now = () => {  // of the answer, its last line: narration until the end
    const range = document.createRange(), room = parseFloat(chat.firstElementChild.style.marginTop) || 0;
    range.selectNodeContents([...last('.message-text, .turn-narration')].pop());
    const below = chat.scrollHeight - chat.scrollTop - chat.clientHeight;
    return { words: range.getBoundingClientRect().bottom, shown: shown(), below, top: chat.scrollTop, room };
  };
  window.steady = { send, next, step, think, tool, run, now, shown, toggles, box, problems, chat };
}"""


@contextmanager
def _steady(harness: Harness, lang: str, size: str = "phone") -> Iterator[Any]:
    from playwright.sync_api import sync_playwright
    _setting(True)
    with sync_playwright() as p:
        browser, page = _open(p, harness, lang, size=SIZES[size])
        with browser:
            page.evaluate(_STEADY_JS, CALLS[lang])
            yield page


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_steady_thoughts_by_events(harness: Harness, lang: str) -> None:
    """Whole and open through text, tools and an approval, closed by the end; one click opens
    the whole text, and nothing late closes or cuts it. The reader's click while it runs holds."""
    one, two, three = calls = CALLS[lang]
    stored = bounded_turn_thinking([{"type": "thinking", "segment": f"s#{n}", "text": text} for n, text in enumerate([one, two, "x" * 15_000])])
    with _steady(harness, lang) as page:
        got = page.evaluate("""(parts) => { const s = window.steady, out = { problems: s.problems };
            const card = { interrupt_id: 'i1', tool: 'shell_exec', payload: { interrupt_id: 'i1' } };
            s.run(); s.step('hitl', { state: 'pending', ...card }); out.paused = s.shown();
            s.send('hitl', { state: 'approved', ...card }); s.send('done', { content: 'Tuesday.' }); out.ended = s.shown();
            s.toggles()[0].click(); out.opened = s.shown(); s.send('thinking', { segment: 's#2', content: 'late' });
            s.send('hydrate', { rev: 9, content: 'Tuesday.', parts }); out.late = s.shown();
            s.next('stored'); s.send('hydrate', { rev: 1, content: 'Tuesday.', parts }); out.stored = s.toggles().length;
            s.next('clicks'); s.think(0); s.toggles()[0].click(); s.tool(0);
            s.think(1); s.toggles()[1].click(); s.toggles()[1].click(); s.tool(1); s.think(2); out.running = s.shown();
            const text = s.box(2).firstChild; getSelection().setBaseAndExtent(text, 2, text, 12);
            s.step('thinking', { segment: 's#2', content: ' More.' }); out.marked = getSelection().toString().length;
            s.send('stopped'); out.stopped = s.shown(); return out; }""", stored)
        assert got == {"problems": [], "paused": calls, "ended": ["", "", ""], "opened": [one, "", ""], "late": [one, "", ""], "stored": 2,
                       "running": ["", two, three], "marked": 10, "stopped": ["", two, ""]}


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("earlier", [0, 200], ids=["new chat", "long chat"])
@pytest.mark.parametrize(("end", "lang"), [("done", "en"), ("done", "ar"), ("stopped", "en")])
def test_the_end_does_not_move_the_answer(harness: Harness, size: str, earlier: int, end: str, lang: str) -> None:
    """The blocks close above the answer; its lines stay where they are. A click that opens one moves no reader, nor a lower view."""
    with _steady(harness, lang, size) as page:
        def seen(height: int = 800) -> dict[str, Any]:
            page.set_viewport_size({"width": SIZES[size][0], "height": height})
            at_rest(page)
            return page.evaluate("() => window.steady.now()")
        page.evaluate("""(n) => { const s = window.steady;
            if (n) { s.next('before'); s.send('token', { content: 'An older line.\\n\\n'.repeat(n) }); s.send('done'); s.next('steady'); }
            s.run(); }""", earlier)
        before = seen()
        page.evaluate("(end) => window.steady.send(end, { content: 'Tuesday.' })", end)
        after = seen()
        assert (before["shown"], before["below"] <= 2, after["shown"]) == (CALLS[lang], True, ["", "", ""]), (before, after)
        assert abs(after["words"] - before["words"]) <= 2, (before, after)
        lower, click = seen(700), "() => window.steady.toggles().pop().click()"
        assert (lower["top"], round(lower["room"])) == (after["top"], round(max(0, after["room"] - 100))), (after, lower)
        assert (seen(), page.evaluate(click), seen())[2]["top"] == after["top"]
        for move in (0, 600, -640, -900) if earlier else (0, 600):  # in the open thought; after it closed, further up
            page.evaluate("(by) => { const s = window.steady; if (by === -640) s.toggles().pop().click(); s.chat.scrollTop += by; }", move)
            assert max(places := [seen(height)["words"] for height in (800, 480, 800)]) - min(places) <= 1, (move, places)
        page.evaluate("() => { const s = window.steady; s.next('late'); s.tool(0); }") or seen()
        page.evaluate("() => { window.steady.send('done', { content: 'A new line.\\n\\n'.repeat(60) }); }")
        assert seen()["below"] <= 2, "an answer that comes only with the end is followed, as ever"
