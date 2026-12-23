"""Switching chat sessions mid-stream and back keeps the live turn whole.

Seen once on 2026-09-24 while probing another report: after a sidebar
session switch and back, the live reply briefly lost the work that was
already on screen until the turn finished. It did not recur in four
further runs, and the resume path was traced end to end (journal re-attach
from the cursor, tokens reaching the document from the bus and the
re-attached stream). The same promise in the flow (2026-12-09): the
narration and the tool row are still there, the text is not copied into
a second place, and the stream keeps growing.

Runs the real app with a scripted, deliberately slow model: narration, one
tool, then a long answer streamed over ~20 seconds.
"""

from __future__ import annotations

import asyncio
from unittest import mock

import pytest

pytest.importorskip("playwright.sync_api")

from tests.e2e._shell_navigation import new_chat  # noqa: E402
from tests.e2e._unified_turn_harness import Script, Step, unified_turn_server  # noqa: E402
from tests.e2e._waits import eventually, expect  # noqa: E402

LONG = " ".join(f"sentence{n} of the final answer." for n in range(1, 60))

BUBBLE_JS = """() => {
  var bs = Array.from(document.querySelectorAll('.message-assistant'))
    .filter(n => !n.parentElement.closest('.message-assistant'));
  var b = bs[bs.length - 1];
  if (!b) return null;
  // The streamed text, wherever it is: after the first tool call it is the
  // live last row of the progress panel until the turn ends, then the answer
  // (the steady-steps design, 2026-12-08). The bubble's visible text holds
  // both; a folded panel's hidden rows are not counted.
  var all = (b.innerText || '').trim();
  var t = ((b.querySelector('.message-text') || {}).textContent || '').trim();
  return {fold: b.querySelectorAll('.turn-narration, .turn-tool').length > 0,
          rows: b.querySelectorAll('.turn-tool').length,
          chars: all.length, done: all.indexOf('sentence59') >= 0,
          answered: t.indexOf('sentence59') >= 0};
}"""


@pytest.fixture
def slow_task_server():
    from kazma_core.llm_provider import LLMProvider
    from kazma_core.llm_stream import StreamDelta

    script = Script(
        steps=[Step(tool="file_list", args={"path": "."},
                    narration="Let me look at the workspace first, then I will answer.")],
        final=LONG,
    )
    with unified_turn_server(script) as h:

        async def _slow(self, messages, *a, **kw):
            resp = script.respond(list(messages or []))
            text = str(getattr(resp, "content", "") or "")
            for i in range(0, len(text), 30):
                await asyncio.sleep(0.3)
                yield StreamDelta(content=text[i : i + 30])
            yield StreamDelta(response=resp)

        with mock.patch.object(LLMProvider, "chat_stream", _slow):
            yield h


def _click_session(pg, sid: str) -> None:
    pg.evaluate(
        "(sid) => document.querySelector('.session-item[data-session-id=\"' + sid + '\"]').click()",
        sid,
    )


# After the switch back, while the turn is still running: the answer region
# stays empty (the stretch is the live row), and that visible text never
# shrinks. On bdaaedf0c the answer region held a second copy that grew in
# jumps, or the live row vanished and the visible text stopped.
RUNNING_JS = """() => {
  var bs = Array.from(document.querySelectorAll('.message-assistant'))
    .filter(n => !n.parentElement.closest('.message-assistant'));
  var b = bs[bs.length - 1];
  if (!b) return null;
  var t = b.querySelector('.message-text');
  var narrs = b.querySelectorAll('.turn-narration');
  var line = narrs.length ? narrs[narrs.length - 1] : null;
  var ans = t ? (t.textContent || '').trim() : '';
  var live = line ? (line.textContent || '').trim() : '';
  return {ans: ans.length, live: live.length,
          vis: (b.innerText || '').trim().length,
          done: !!b.querySelector('.turn-header.is-completed')};
}"""


def _bubble(pg) -> dict:
    return pg.evaluate(BUBBLE_JS)


def _running(pg) -> dict:
    return pg.evaluate(RUNNING_JS)


def test_switching_sessions_mid_stream_keeps_the_fold_and_the_stream(slow_task_server):
    from playwright.sync_api import sync_playwright

    base = slow_task_server.base
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            pg = browser.new_page()
            pg.goto(f"{base}/chat", wait_until="domcontentloaded")
            pg.locator("#chat-input").wait_for(state="visible", timeout=20000)

            # A finished conversation to switch to.
            new_chat(pg)
            pg.fill("#chat-input", "other conversation")
            pg.evaluate("() => window.KazmaChat.sendMessage()")
            pg.wait_for_function(
                "() => (document.body.textContent || '').indexOf('sentence59') >= 0",
                timeout=120000,
            )

            # The live task.
            new_chat(pg)
            pg.fill("#chat-input", "the task")
            pg.evaluate("() => window.KazmaChat.sendMessage()")
            # It has looked at the workspace and is writing its answer.
            eventually(pg, _bubble, lambda b: b and b["fold"] and b["rows"] >= 1 and not b["done"], timeout=60000)
            eventually(pg, _running, lambda turn: turn["live"] > 0)
            mine = pg.evaluate("() => window.KazmaChat.currentSessionId()")
            expect(pg.locator(f".session-item.active[data-session-id='{mine}']")).to_have_count(1)
            other = eventually(pg, lambda pg: pg.evaluate(
                "(mine) => Array.from(document.querySelectorAll('.session-item'))"
                ".map(x => x.dataset.sessionId).filter(id => id !== mine)", mine))[0]

            _click_session(pg, other)
            # The other chat is on screen, whole, while the task goes on.
            expect(pg.locator("#chat-messages .message-user")).to_contain_text("other conversation")
            eventually(pg, _bubble, lambda b: b and b["answered"])
            _click_session(pg, mine)
            expect(pg.locator("#chat-messages .message-user")).to_contain_text("the task")
            eventually(pg, _running, lambda turn: turn and turn["vis"] > 0)
            running = []
            for _ in range(8):
                running.append(_running(pg))
                pg.wait_for_timeout(350)  # samples over time: the text arrives every 300 ms
            live = [s for s in running if s and not s["done"]]
            assert live, running
            for s in live:
                assert s["ans"] == 0, running
            grew = False
            for prev, nxt in zip(live, live[1:]):
                assert nxt["vis"] >= prev["vis"], running
                if nxt["vis"] > prev["vis"]:
                    grew = True
            assert grew, running

            first = eventually(pg, _bubble, lambda b: b and b["fold"] and b["rows"] >= 1,
                               "the live turn came back without its fold")
            eventually(pg, _bubble, lambda b: b["chars"] > first["chars"] or b["done"],
                       f"the reply stopped streaming after the switch: {first}")

            # The turn has ended when the answer region holds the last words.
            pg.wait_for_function(
                "() => { var bs = document.querySelectorAll('.message-assistant .message-text');"
                " var t = bs.length ? bs[bs.length - 1].textContent : '';"
                " return t.indexOf('sentence59') >= 0; }",
                timeout=60000,
            )
            final = pg.evaluate(BUBBLE_JS)
            assert final["fold"] and final["answered"], final
        finally:
            browser.close()
