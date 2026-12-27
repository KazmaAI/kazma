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
- while the turn runs every model call's block is open and whole, nothing
  shown goes away, and the end closes them without moving the answer
  (owner, 2026-12-27);
- with the setting off (the negative control), no block and the same
  answer.
"""

from __future__ import annotations

from collections.abc import Iterator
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
            # Closed at first there too, and one click shows the whole text.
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
#
# ``applyTurnEvent`` paints before it returns, so each block is read right
# after its event: nothing here waits for a frame or a clock.

CALLS = {
    "en": ["First I check the date. " * 20, "Now I read the calendar. " * 20, "It is Tuesday, so I answer. " * 20],
    "ar": ["أتحقق أولاً من التاريخ. " * 20, "الآن أقرأ التقويم. " * 20, "اليوم الثلاثاء، إذن أجيب. " * 20],
}

_STEADY_JS = r"""(calls) => {
  let seq = 0;
  const problems = [];
  const bubble = () => [...document.querySelectorAll('.message-assistant')].pop();
  const toggles = () => [...bubble().querySelectorAll('.turn-flow-think-toggle')];
  // What a reader sees of each block: its text, or '' while it is closed.
  const shown = () => toggles().map((b) => {
    const body = b.parentNode.querySelector('.turn-flow-think-body');
    return body.checkVisibility() ? body.textContent.trim() : '';
  });
  const send = (type, more) => window.KazmaChat.applyTurnEvent({ turn_id: 'steady', seq: ++seq, type, ...more });
  // While the turn runs a block's text may only grow.
  const step = (type, more) => {
    const was = seq ? shown() : [];
    send(type, more);
    const now = shown();
    was.forEach((text, i) => {
      if (!(now[i] || '').startsWith(text)) problems.push(`${type}: "${text.slice(-24)}" -> "${(now[i] || '').slice(0, 24)}"`);
    });
  };
  const think = (call) => {
    for (let i = 0; i < calls[call].length; i += 60) {
      step('thinking', { segment: call ? `s#${call}` : 's', content: calls[call].slice(i, i + 60) });
    }
  };
  const tool = (call) => {
    step('token', { content: `Step ${call}. ` });
    step('tool_start', { tool_name: 'current_datetime', tool_call_id: `c${call}` });
    step('tool_result', { tool_name: 'current_datetime', tool_call_id: `c${call}`, result: 'ok' });
  };
  // The answer's last line: narration until the end makes it the answer.
  const words = () => {
    const range = document.createRange();
    range.selectNodeContents([...bubble().querySelectorAll('.message-text, .turn-narration')].pop());
    return range.getBoundingClientRect().bottom;
  };
  window.steady = { send, step, think, tool, shown, toggles, words, problems };
}"""

_RUN_JS = "() => { const s = window.steady; s.think(0); s.tool(0); s.think(1); s.tool(1); s.think(2);" \
          " s.step('token', { content: 'Tuesday.' }); }"


def _same(shown: list[str], want: list[str]) -> bool:
    return [" ".join(t.split()) for t in shown] == [" ".join(t.split()) for t in want]


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_steady_thoughts_by_events(harness: Harness, lang: str) -> None:
    """Whole and open through text, tools and an approval; closed by the end;
    then one click opens the whole text, and nothing late closes or cuts it."""
    from playwright.sync_api import sync_playwright

    _setting(True)
    calls = CALLS[lang]
    with sync_playwright() as p:
        browser, page = _open(p, harness, lang, size=(390, 800))
        try:
            page.evaluate(_STEADY_JS, calls)
            page.evaluate(_RUN_JS)
            paused = page.evaluate("""() => { const s = window.steady;
                s.step('hitl', { state: 'pending', interrupt_id: 'i1', tool: 'shell_exec', payload: { interrupt_id: 'i1' } });
                return { problems: s.problems, shown: s.shown() }; }""")
            assert not paused["problems"], (len(paused["problems"]), paused["problems"][:6])
            assert _same(paused["shown"], calls), "a block is not whole while the turn waits for an approval"
            after = page.evaluate("""(cut) => { const s = window.steady;
                s.send('hitl', { state: 'approved', interrupt_id: 'i1', tool: 'shell_exec' });
                s.send('done', { content: 'Tuesday.' });
                const ended = s.shown();
                s.toggles()[0].click();
                const opened = s.shown();
                const box = s.toggles()[0].parentNode.querySelector('.turn-flow-think-body');
                const whole = box.scrollHeight <= box.clientHeight + 1;
                s.send('thinking', { segment: 's#2', content: 'late' });
                s.send('hydrate', { rev: 9, content: 'Tuesday.', parts: [{ type: 'thinking', segment: 's', text: cut }] });
                return { ended, opened, whole, late: s.shown() }; }""", "[…]\n\n" + calls[0][-50:])
            assert after["ended"] == ["", "", ""], "the end did not close every block"
            assert _same(after["opened"], [calls[0], "", ""]) and after["whole"], after
            assert after["late"] == after["opened"], "a late event changed what the reader opened"
        finally:
            browser.close()


def test_the_readers_own_click_wins(harness: Harness) -> None:
    """Folded while the turn runs, a block stays folded; opened by a click, it
    stays open at the end, which closes only the blocks nobody touched."""
    from playwright.sync_api import sync_playwright

    _setting(True)
    calls = CALLS["en"]
    with sync_playwright() as p:
        browser, page = _open(p, harness, "en")
        try:
            page.evaluate(_STEADY_JS, calls)
            got = page.evaluate("""() => { const s = window.steady, out = {};
                s.think(0); s.toggles()[0].click(); s.tool(0);
                s.think(1); s.toggles()[1].click(); s.toggles()[1].click(); s.tool(1); s.think(2);
                out.running = s.shown();
                s.send('stopped'); out.ended = s.shown();
                return out; }""")
            assert _same(got["running"], ["", calls[1], calls[2]]), got
            assert _same(got["ended"], ["", calls[1], ""]), got
        finally:
            browser.close()


@pytest.mark.parametrize("size", [(1280, 900), (390, 800)], ids=["desktop", "phone"])
@pytest.mark.parametrize("earlier", [0, 200], ids=["new chat", "long chat"])
@pytest.mark.parametrize("end", ["done", "stopped"])
def test_the_end_does_not_move_the_answer(harness: Harness, size: tuple[int, int], earlier: int, end: str) -> None:
    """The blocks close above the answer; its lines stay where they are."""
    from playwright.sync_api import sync_playwright

    _setting(True)
    with sync_playwright() as p:
        browser, page = _open(p, harness, "en", size=size)
        try:
            page.evaluate(_STEADY_JS, CALLS["en"])
            page.evaluate("""(n) => { if (!n) return; const chat = window.KazmaChat;
                chat.applyTurnEvent({ turn_id: 'before', seq: 1, type: 'token', content: 'An older line.\\n\\n'.repeat(n) });
                chat.applyTurnEvent({ turn_id: 'before', seq: 2, type: 'done' }); chat.beginVoiceTurn('And today?'); }""", earlier)
            page.evaluate(_RUN_JS)
            at_rest(page)
            before = page.evaluate("() => ({ words: window.steady.words(), shown: window.steady.shown() })")
            assert _same(before["shown"], CALLS["en"]), before
            page.evaluate("(end) => window.steady.send(end, { content: 'Tuesday.' })", end)
            at_rest(page)
            after = page.evaluate("() => ({ words: window.steady.words(), shown: window.steady.shown() })")
            assert after["shown"] == ["", "", ""], after
            assert abs(after["words"] - before["words"]) <= 2, (before["words"], after["words"])
            # An answer that comes only with the end is followed, as ever.
            page.evaluate("""() => { const send = (seq, type, more) => window.KazmaChat.applyTurnEvent({ turn_id: 'next', seq, type, ...more });
                window.KazmaChat.beginVoiceTurn('More?'); send(1, 'token', { content: 'Step.' });
                send(2, 'tool_start', { tool_name: 'current_datetime', tool_call_id: 'n' }); window.sendNext = send; }""")
            at_rest(page)
            page.evaluate("() => window.sendNext(3, 'done', { content: 'A new line.\\n\\n'.repeat(60) })")
            at_rest(page)
            below = page.evaluate("() => { const m = document.getElementById('chat-messages');"
                                  " return m.scrollHeight - m.scrollTop - m.clientHeight; }")
            assert below <= 2, f"the new answer ends {below} px below the screen"
        finally:
            browser.close()
