"""A plan whose last open step waits for the person's information is not done.

The model blocks a step when only the person can give what it needs ("which
dates?"). When that was the last open step, the task check read "every step is
done or blocked" as a finished task: the record became "done", the next turn
found no plan, and "continue" -- or the dates themselves -- reached a chat that
had dropped the step (2026-12-22).

What holds now, in English and Arabic, through the real graph:

* the task waits (``task_state`` "waiting", ``waiting_on`` the step), its
  record stays the chat's active one, and the model's question is the answer;
* "continue" opens the step again before the model is called; the person's
  answer finds the plan with that step named, and the model closes it with the
  proof any step needs;
* an unrelated message leaves the task waiting and is not the task's work;
* controls: a step the person skipped or declined is settled, a proved plan is
  done, Stop ends the wait, and a start continues nothing by itself.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from tests.test_long_runs_stage2d_safety_and_acceptance import (
    _TC,
    _build_real_graph,
    _FakeResp,
    _setup_env,
)

LANGS = ["en", "ar"]
_ASK = {"en": "Find flights to Muscat, then write the booking file",
        "ar": "ابحث عن رحلات إلى مسقط ثم اكتب ملف الحجز"}
_STEPS = {"en": ["Find the flights", "Write the booking file"],
          "ar": ["البحث عن الرحلات", "كتابة ملف الحجز"]}
_REASON = {"en": "waiting for the travel dates", "ar": "بانتظار تاريخ السفر"}
_QUESTION = {"en": "Which dates do you want to travel?", "ar": "ما تاريخ السفر المطلوب؟"}
_CONTINUE = {"en": "continue", "ar": "كمّل"}
_ANSWER = {"en": "From 3 to 9 March, two seats.", "ar": "من ٣ إلى ٩ مارس، مقعدان."}
_UNRELATED = {"en": "What is the capital of Oman?", "ar": "ما عاصمة عُمان؟"}
_CAPITAL = {"en": "Muscat is the capital of Oman.", "ar": "مسقط هي عاصمة عُمان."}
_BOOKED = {"en": "The booking file is written.", "ar": "كُتب ملف الحجز."}
_SKIP = {"en": "skip", "ar": "تخطى"}


def _call(cid: str, name: str, **arguments: Any) -> _FakeResp:
    return _FakeResp(tool_calls=[_TC(id=cid, name=name, arguments=arguments)])


class _Scripted:
    """The supervisor's replies in order; what it was shown at each call."""

    def __init__(self, thread_id: str) -> None:
        self.thread_id = thread_id
        self.replies: list[_FakeResp] = []
        self.seen: list[tuple[str, Any]] = []

    async def ainvoke(self, messages: Any, tools: Any = None, **kwargs: Any) -> _FakeResp:
        from kazma_core.agent.task_ledger import get_ledger_store

        if not tools:  # the intent engine's own calls offer no tools
            return _FakeResp(content="ok")
        shown = "\n".join(str(m.get("content") or "") for m in messages)
        self.seen.append((shown, get_ledger_store().active_for(self.thread_id)))
        return self.replies.pop(0)

    async def chat(self, messages: Any, tools: Any = None, **kwargs: Any) -> _FakeResp:
        return await self.ainvoke(messages, tools=tools, **kwargs)


class _Chat:
    """One chat through the real graph, a scripted model, one turn a call."""

    def __init__(self, thread_id: str) -> None:
        from langgraph.checkpoint.memory import MemorySaver

        self.thread_id = thread_id
        self.llm = _Scripted(thread_id)
        self.graph = _build_real_graph(self.llm, runtime_on=True, checkpointer=MemorySaver())
        self.messages: list[dict[str, Any]] = []

    async def says(self, text: str, *replies: _FakeResp) -> str:
        from kazma_core.agent.state import initial_supervisor_state
        from kazma_core.agent.turn import run_agent_turn

        self.llm.replies, self.llm.seen = list(replies), []
        state = {**initial_supervisor_state(thread_id=self.thread_id),
                 "messages": [*self.messages, {"role": "user", "content": text}]}
        turn = await run_agent_turn(
            graph=self.graph, thread_id=self.thread_id, state=state, persist=False,
            config={"configurable": {"thread_id": self.thread_id}, "recursion_limit": 80})
        self.messages = list(turn.state["messages"])
        assert self.llm.replies == [], "the turn ended before the model said all it had to say"
        return str(turn.text)

    async def asks_for_the_dates(self, lang: str) -> str:
        steps = [{"title": _STEPS[lang][0], "kind": "read"}, {"title": _STEPS[lang][1], "kind": "write"}]
        return await self.says(
            _ASK[lang],
            _call("p1", "task_plan", action="create", steps=steps),
            _call("w1", "web_search", query="flights"),
            _call("p2", "task_plan", action="done", step_id="s1", call_id="w1"),
            _call("p3", "task_plan", action="block", step_id="s2", reason=_REASON[lang]),
            _FakeResp(content=_QUESTION[lang]),
        )

    def task(self) -> Any:
        from kazma_core.agent.task_ledger import get_ledger_store

        return get_ledger_store().active_for(self.thread_id)


def _writes_the_file(lang: str) -> list[_FakeResp]:
    return [
        _call("f1", "file_write", path="booking.md"),
        _call("p4", "task_plan", action="done", step_id="s2", call_id="f1"),
        _FakeResp(content=_BOOKED[lang]),
    ]


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    cs_mod, tl = _setup_env(tmp_path, monkeypatch, enabled=True)
    yield tl
    tl.reset_ledger_store()
    cs_mod.reset_config_store()


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_the_task_waits_and_says_so_everywhere(runtime, lang):
    from kazma_core.agent.plan_card import _format_lines, frame_for
    from kazma_core.runs.adapters.chat_task import ADAPTER
    from kazma_core.runs.contract import RunState

    chat = _Chat(f"t-waits-{lang}")
    text = await chat.asks_for_the_dates(lang)

    assert text.strip() == _QUESTION[lang], text
    led = chat.task()
    assert led is not None and led.status == "active", "the plan was dropped with its step"
    assert led.task_state == "waiting"
    assert led.waiting_on == {"kind": "answer", "ref": "s2"}
    assert [s.status for s in led.steps] == ["done", "blocked"]
    assert not led.spend.get("running_since"), "a waiting task's clock must not run"

    card = frame_for(chat.thread_id)
    assert card is not None and card["waiting"] is True
    word = {"en": "Waiting", "ar": "بانتظارك"}[lang]
    assert _format_lines(card["steps"], lang=lang, waiting=True).endswith(word)

    run = next(r for r in await ADAPTER.list_runs(time.time(), window_s=3600) if r.native_id == chat.thread_id)
    assert run.state == RunState.WAITING_HUMAN
    assert run.owner_alive is None, "a waiting task is held by no turn"


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_continue_opens_the_step_that_waited(runtime, lang):
    chat = _Chat(f"t-continue-{lang}")
    await chat.asks_for_the_dates(lang)
    text = await chat.says(_CONTINUE[lang], *_writes_the_file(lang))

    shown, during = chat.llm.seen[0]
    assert "CONTINUATION BINDING" in shown and _STEPS[lang][1] in shown
    assert during.task_state == "running" and during.waiting_on == {}
    assert during.steps[1].status == "running" and not during.steps[1].blocked_reason
    assert _BOOKED[lang] in text
    ended = runtime.get_ledger_store().history(chat.thread_id, limit=1)[0]
    assert (ended.status, ended.task_state) == ("done", "done")
    assert ended.steps[1].evidence["call_id"] == "f1"


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_the_persons_answer_finds_the_plan_and_the_step(runtime, lang):
    chat = _Chat(f"t-answer-{lang}")
    await chat.asks_for_the_dates(lang)
    text = await chat.says(_ANSWER[lang], *_writes_the_file(lang))

    shown, during = chat.llm.seen[0]
    assert during is not None and during.task_state == "waiting"
    assert f"NEXT STEP (declared): {_STEPS[lang][1]}" in shown
    assert "s2 waits for the person" in shown
    assert _BOOKED[lang] in text
    ended = runtime.get_ledger_store().history(chat.thread_id, limit=1)[0]
    assert (ended.status, ended.task_state) == ("done", "done")
    assert ended.steps[1].evidence["call_id"] == "f1"


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_the_answer_still_needs_its_proof(runtime, lang):
    """A claim with no call behind it does not close the step: the task runs
    again and the model is sent back for it."""
    chat = _Chat(f"t-proof-{lang}")
    await chat.asks_for_the_dates(lang)
    await chat.says(
        _ANSWER[lang],
        _call("p9", "task_plan", action="done", step_id="s2", call_id="never-ran"),
        *_writes_the_file(lang),
    )
    _shown, after_the_claim = chat.llm.seen[1]
    assert after_the_claim.task_state == "running" and after_the_claim.steps[1].status == "running"
    assert runtime.get_ledger_store().history(chat.thread_id, limit=1)[0].task_state == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_an_unrelated_message_leaves_it_waiting(runtime, lang):
    """Its answer is kept, the model is asked once, the turn is under the
    Settings limits, and nothing of it is spent from the task's budget."""
    from kazma_core.agent.task_ledger import turn_uses_task_budget

    chat = _Chat(f"t-unrelated-{lang}")
    await chat.asks_for_the_dates(lang)
    before = chat.task()
    text = await chat.says(_UNRELATED[lang], _FakeResp(content=_CAPITAL[lang]))

    assert text.strip() == _CAPITAL[lang], text
    led = chat.task()
    assert led.task_state == "waiting" and led.waiting_on == before.waiting_on
    assert led.spend["steps"] == before.spend["steps"]
    assert turn_uses_task_budget(chat.thread_id) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_continue_with_no_answer_waits_again(runtime, lang):
    chat = _Chat(f"t-again-{lang}")
    await chat.asks_for_the_dates(lang)
    text = await chat.says(
        _CONTINUE[lang],
        _call("p5", "task_plan", action="block", step_id="s2", reason=_REASON[lang]),
        _FakeResp(content=_QUESTION[lang]),
    )
    assert text.strip() == _QUESTION[lang]
    assert chat.task().task_state == "waiting"


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_work_added_to_a_waiting_plan_runs_then_it_waits_again(runtime, lang):
    chat = _Chat(f"t-added-{lang}")
    await chat.asks_for_the_dates(lang)
    await chat.says(
        _UNRELATED[lang],
        _call("a1", "task_plan", action="add", after="s2", steps=[{"title": "Check hotels", "kind": "read"}]),
        _call("w2", "web_search", query="hotels"),
        _call("p6", "task_plan", action="done", step_id="s3", call_id="w2"),
        _FakeResp(content=_QUESTION[lang]),
    )
    _shown, added = chat.llm.seen[1]
    assert added.task_state == "running" and added.steps[2].status == "running"
    led = chat.task()
    assert led.task_state == "waiting" and led.waiting_on["ref"] == "s2"
    assert [s.status for s in led.steps] == ["done", "blocked", "done"]


# ── Controls ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", LANGS)
async def test_control_a_skipped_step_settles_and_the_task_is_done(runtime, lang):
    chat = _Chat(f"t-skip-{lang}")
    await chat.asks_for_the_dates(lang)
    await chat.says(_SKIP[lang], _FakeResp(content=_CAPITAL[lang]))
    assert chat.task() is None
    ended = runtime.get_ledger_store().history(chat.thread_id, limit=1)[0]
    assert ended.task_state == "done" and ended.steps[1].settled


def _saved(tl: Any, tid: str, *steps: Any, **fields: Any) -> Any:
    store = tl.get_ledger_store()
    led = store.get_or_create(tid)
    led.task_id, led.goal, led.task_state = f"task-{tid}", "Book the trip", "running"
    led.steps = list(steps)
    for name, value in fields.items():
        setattr(led, name, value)
    store.save(led)
    return led


def _step(tl: Any, sid: str, status: str, **fields: Any) -> Any:
    return tl.LedgerStep(text=f"Step {sid}", status=status, id=sid, kind="read", **fields)


async def _check(tid: str) -> Any:
    from kazma_core.agent.task_check import task_check_node

    return await task_check_node({"thread_id": tid, "iteration": 3, "messages": [
        {"role": "user", "content": "Book the trip"}, {"role": "assistant", "content": "Here it is."}]})


@pytest.mark.asyncio
@pytest.mark.parametrize("last", ["declined", "proved"])
async def test_control_a_declined_or_proved_last_step_ends_the_plan(runtime, last):
    tl = runtime
    end = _step(tl, "s2", "done", evidence={"call_id": "c2"})
    led = _saved(tl, f"t-{last}", _step(tl, "s1", "done", evidence={"call_id": "c1"}), end)
    if last == "declined":
        led.settle_step(led.steps[1], "the person declined python_exec")
        tl.get_ledger_store().save(led)
    await _check(led.thread_id)
    assert tl.get_ledger_store().active_for(led.thread_id) is None
    assert tl.get_ledger_store().history(led.thread_id, limit=1)[0].task_state == "done"


@pytest.mark.asyncio
async def test_control_stop_ends_the_wait_and_a_start_does_not(runtime, monkeypatch):
    """A start leaves the waiting task as it is; its chat's own cut turn is
    still the start's other pass to deliver (the question may be in it)."""
    from kazma_core.agent.task_stop import stop_task_and_children
    from kazma_ui import turn_resume as tr

    chat = _Chat("t-stop")
    await chat.asks_for_the_dates("en")

    continued: list[str] = []

    async def _continue(graph: Any, turn: Any, *, drive: Any = None) -> tuple[bool, str]:
        continued.append(turn.thread_id)
        return True, "continued"

    monkeypatch.setattr(tr, "continue_turn", _continue)
    tr._left.clear()
    handled: set[str] = set()
    assert await tr._resume_runtime_tasks(chat.graph, already_seen=set(), handled=handled) == 0
    assert handled == set()
    assert await tr.resume_cut_turns(lambda: chat.graph, lambda: chat.graph.checkpointer, delay_s=0.0) == 0
    assert continued == [] and chat.thread_id not in tr.cut_turns()
    assert chat.task().task_state == "waiting"

    await stop_task_and_children(chat.thread_id, reason="user")
    led = chat.task()
    assert led is None or led.task_state == "stopped"


@pytest.mark.asyncio
async def test_control_another_persons_continue_or_skip_leaves_it(runtime, monkeypatch):
    from kazma_core.agent import task_ledger
    from kazma_core.agent.task_parking import apply_blocked_step_answer

    led = _saved(runtime, "t-shared", _step(runtime, "s1", "blocked", blocked_reason="which dates?"))
    led.wait_for_the_person(led.steps[0])
    monkeypatch.setattr(task_ledger, "another_persons_task", lambda _led, caller=None: "bob")
    assert apply_blocked_step_answer(led, "continue", is_continuation=True) is None
    assert apply_blocked_step_answer(led, "skip", is_continuation=False) is None
    assert led.task_state == "waiting" and led.steps[0].status == "blocked"


def test_continue_opens_every_blocked_step_but_the_settled_one(runtime):
    """The step asked about first, the others after it; what the person
    decided against stays closed."""
    from kazma_core.agent.task_parking import apply_blocked_step_answer

    led = _saved(runtime, "t-several", *(_step(runtime, f"s{i}", "blocked", blocked_reason="no detail")
                                         for i in (1, 2, 3)))
    led.settle_step(led.steps[0], "the person declined python_exec")
    led.wait_for_the_person(led.steps[2])
    assert apply_blocked_step_answer(led, "continue", is_continuation=True) == "continue"
    assert [s.status for s in led.steps] == ["blocked", "pending", "running"]
    assert led.task_state == "running" and led.waiting_on == {}


@pytest.mark.asyncio
async def test_control_an_unknown_outcome_keeps_its_own_question(runtime):
    """The check never swaps "did the mail go out?" for the step's question:
    a "continue" would answer the wrong one."""
    asked = {"kind": "effect_uncertain", "ref": "eff-1", "tool": "email_send", "step_id": "s1"}
    led = _saved(runtime, "t-unknown", _step(runtime, "s1", "done", evidence={"call_id": "c1"}),
                 _step(runtime, "s2", "blocked", blocked_reason="which dates?"),
                 task_state="waiting", waiting_on=dict(asked))
    await _check(led.thread_id)
    after = runtime.get_ledger_store().active_for(led.thread_id)
    assert after is not None and after.task_state == "waiting" and after.waiting_on == asked
