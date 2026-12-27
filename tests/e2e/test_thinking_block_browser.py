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
  turn; it is closed once the answer is finished, and a click opens it;
- while the turn runs every block is open and whole, and its end closes them;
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
            # Open while the turn ran, closed now that the answer is finished.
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


# ── steady while the turn runs, closed at its end (owner, 2026-12-27) ────

CALLS = {lang: [" ".join([said] * 120) for said in calls] for lang, calls in {
    "en": ["First I check the date.", "Now I read the calendar.", "It is Tuesday, so I answer."],
    "ar": ["أتحقق أولاً من التاريخ.", "الآن أقرأ التقويم.", "اليوم الثلاثاء، إذن أجيب."],
}.items()}
SIZES = {"phone": (390, 800), "desktop": (1280, 800)}
WAYS = pytest.mark.parametrize(("lang", "size"), [(lang, size) for lang in CALLS for size in SIZES])

_STEADY_JS = r"""(calls) => {
  let seq = 0; const problems = [], chat = document.getElementById('chat-messages');
  const bubble = () => [...chat.querySelectorAll('.message-assistant')].pop();
  const toggles = () => (bubble() ? [...bubble().querySelectorAll('.turn-flow-think-toggle')] : []);
  const box = (i) => toggles()[i].parentNode.querySelector('.turn-flow-think-body');
  const below = (el) => el.scrollHeight - el.scrollTop - el.clientHeight, hidden = () => below(box(0));
  const whole = (i) => box(i).scrollHeight <= box(i).clientHeight + 1;
  const shown = () => toggles().map((b, i) => (box(i).checkVisibility() ? box(i).textContent.trim() : ''));  // '' while closed
  const send = (type, more) => window.KazmaChat.applyTurnEvent({ turn_id: 'steady', seq: ++seq, type, ...more });
  const step = (type, more) => {  // while the turn runs, a block's text only grows
    const was = shown(); send(type, more); const now = shown();
    was.forEach((text, i) => { if (!(now[i] || '').startsWith(text)) problems.push([type, text.slice(-24), now[i]]); });
  };
  const think = (call) => calls[call].match(/.{1,60}/g).forEach((content) => step('thinking', { segment: 's#' + call, content }));
  const tool = (call, row = { tool_name: 'current_datetime', tool_call_id: 'c' + call }) => {
    step('token', { content: `Step ${call}. ` }); step('tool_start', row); step('tool_result', { ...row, result: 'ok' });
  };
  const more = () => { send('thinking', { segment: 's', content: calls.join(' ') }); return hidden(); };
  const run = () => { think(0); tool(0); think(1); tool(1); think(2); step('token', { content: 'Tuesday.' }); };
  const now = () => {  // of the answer, its last line: narration until the end
    const range = document.createRange(), room = parseFloat(chat.firstElementChild.style.marginTop) || 0;
    range.selectNodeContents([...bubble().querySelectorAll('.message-text, .turn-narration')].pop());
    return { words: range.getBoundingClientRect().bottom, shown: shown(), below: below(chat), top: chat.scrollTop, room };
  };
  window.steady = { send, step, think, tool, run, more, now, shown, toggles, box, whole, hidden, problems, chat };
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
    """Whole and open through text, tools and an approval; closed by the end;
    then one click opens the whole text, and nothing late closes or cuts it."""
    calls = CALLS[lang]
    with _steady(harness, lang) as page:
        got = page.evaluate("""(cut) => { const s = window.steady, out = { problems: s.problems };
            s.run();
            s.step('hitl', { state: 'pending', interrupt_id: 'i1', tool: 'shell_exec', payload: { interrupt_id: 'i1' } });
            out.paused = s.shown(); s.send('hitl', { state: 'approved', interrupt_id: 'i1', tool: 'shell_exec' });
            s.send('done', { content: 'Tuesday.' }); out.ended = s.shown();
            s.toggles()[0].click(); out.opened = s.shown(); out.whole = s.whole(0);
            s.send('thinking', { segment: 's#2', content: 'late' });
            s.send('hydrate', { rev: 9, content: 'Tuesday.', parts: cut });
            out.late = s.shown(); window.KazmaChat.beginVoiceTurn('Again?');
            s.send('hydrate', { turn_id: 'stored', rev: 1, content: 'Tuesday.', parts: cut }); out.blocks = s.toggles().length;
            return out; }""", bounded_turn_thinking([{"type": "thinking", "segment": f"s#{n}", "text": text}
                                                     for n, text in enumerate([calls[0], calls[1], "x" * 15_000])]))
        assert not got["problems"], (len(got["problems"]), got["problems"][:6])
        assert got["paused"] == calls, "a block is not whole while the turn waits for an approval"
        assert got["ended"] == ["", "", ""], "the end did not close every block"
        assert got["opened"] == [calls[0], "", ""] and got["whole"], got["opened"]
        assert got["late"] == got["opened"], "a late event changed what the reader opened"
        assert got["blocks"] == 2, "a thought with no text left has a block"


@WAYS
def test_a_long_thought_stays_on_its_newest_line(harness: Harness, lang: str, size: str) -> None:
    """From its first frame, and at once when the phone is turned, until the
    reader scrolls up in it, and again from its end. What is marked stays marked."""
    with _steady(harness, lang, size) as page:
        def turned(width: int) -> float:
            page.set_viewport_size({"width": width, "height": 800})
            at_rest(page)
            return page.evaluate("window.steady.hidden()")
        page.evaluate("window.steady.more()")
        assert turned(SIZES[size][0]) <= 2 and not page.evaluate("window.steady.whole(0)")
        page.evaluate("(([text]) => getSelection().setBaseAndExtent(text, 2, text, 12))(window.steady.box(0).childNodes)")
        assert turned(340) <= 2, "the turned phone lost the newest line"
        page.locator(".turn-flow-think-body").hover()
        page.mouse.wheel(0, -90)
        away = eventually(page, lambda page: page.evaluate("window.steady.hidden()"), lambda px: px >= 80)
        assert page.evaluate("window.steady.more()") > away, "the next words pulled the reader back"
        assert turned(380) > 80, "the turned phone pulled the reader back"
        page.mouse.wheel(0, 20_000)
        eventually(page, lambda page: page.evaluate("window.steady.hidden()"), lambda px: px <= 2)
        assert page.evaluate("window.steady.more()") <= 2, "back at the end, the block does not follow"
        assert page.evaluate("getSelection().toString().length") == 10


@WAYS
def test_the_readers_own_click_wins(harness: Harness, lang: str, size: str) -> None:
    """Folded while the turn runs, a block stays folded; opened by a click, it
    stays open at the end, whole, which closes only the blocks nobody touched."""
    calls = CALLS[lang]
    with _steady(harness, lang, size) as page:
        got = page.evaluate("""() => { const s = window.steady, out = {};
            s.think(0); s.toggles()[0].click(); s.tool(0);
            s.think(1); s.toggles()[1].click(); s.toggles()[1].click(); s.tool(1); s.think(2);
            out.running = s.shown(); out.limited = !s.whole(1);
            s.send('stopped'); out.ended = s.shown(); out.whole = s.whole(1); return out; }""")
        assert got == {"running": ["", calls[1], calls[2]], "ended": ["", calls[1], ""], "limited": True, "whole": True}


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("earlier", [0, 200], ids=["new chat", "long chat"])
@pytest.mark.parametrize(("end", "lang"), [("done", "en"), ("done", "ar"), ("stopped", "en")])
def test_the_end_does_not_move_the_answer(harness: Harness, size: str, earlier: int, end: str, lang: str) -> None:
    """The blocks close above the answer; its lines stay where they are, and
    on the screen when the view gets lower (a turned phone, the keyboard)."""
    with _steady(harness, lang, size) as page:
        def seen(height: int = 800) -> dict[str, Any]:
            page.set_viewport_size({"width": SIZES[size][0], "height": height})
            at_rest(page)
            return page.evaluate("() => window.steady.now()")
        page.evaluate("""(n) => { const s = window.steady;
            if (n) { s.send('token', { turn_id: 'before', content: 'An older line.\\n\\n'.repeat(n) });
              s.send('done', { turn_id: 'before' }); window.KazmaChat.beginVoiceTurn('And today?'); }
            s.run(); }""", earlier)
        before = seen()
        page.evaluate("(end) => window.steady.send(end, { content: 'Tuesday.' })", end)
        after = seen()
        assert (before["shown"], after["shown"]) == (CALLS[lang], ["", "", ""]), (before, after)
        assert abs(after["words"] - before["words"]) <= 2, (before, after)
        lower = seen(480)
        assert lower["below"] <= 2 and lower["room"] <= max(0, after["room"] - 300), (after, lower)
        if earlier:  # A reader further up is not moved.
            page.evaluate("() => { window.steady.chat.scrollTop = 300; }")
            assert seen()["top"] == seen(400)["top"] == 300
        # An answer that comes only with the end is followed, as ever.
        page.evaluate("""() => { const s = window.steady; window.KazmaChat.beginVoiceTurn('More?');
            s.send('token', { turn_id: 'next', content: 'Step.' });
            s.send('tool_start', { turn_id: 'next', tool_name: 'current_datetime', tool_call_id: 'n' }); }""")
        at_rest(page)
        page.evaluate("() => window.steady.send('done', { turn_id: 'next', content: 'A new line.\\n\\n'.repeat(60) })")
        assert seen()["below"] <= 2, "the new answer ends below the screen"
