"""Each row of a chat keeps its own time and turn: at the next message, in a fork, after a restore.
All is real but the model."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver

from kazma_core.agent import steer, task_ledger, turn_identity
from kazma_core.agent.plan_fence import is_graph_nudge
from kazma_core.llm_provider import LLMError
from kazma_core.memory.chat_history import epoch_of
from kazma_gateway.agent_handler.graph import _merge_transcript, create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import session_manager, thread_rewind
from kazma_ui.sse_chat import create_sse_chat_router
from tests._memory_plant import open_mem
from tests._no_models import finish_turn_memory
from tests.test_long_runs_stage2d_safety_and_acceptance import _TC, _build_real_graph, _FakeResp

EN, AR, PLAN = "I live in Lisbon.", "أنا أعيش في مسقط.", "Plan my trip"
CHAT, T0 = "gw-telegram-7", 1_790_000_000.0
KEPT = ("role", "content", "ts", "closed_at", "turn_id", "turn_uid")


@pytest.fixture()
def chat(tmp_path, monkeypatch):
    task_ledger.reset_ledger_store(tmp_path / "task_ledgers.db")
    for _mem in open_mem(tmp_path, monkeypatch):
        yield Chat()
    task_ledger.reset_ledger_store()


class Chat:  # of a chat app; also the model of its graph
    def __init__(self) -> None:
        self.during, self.told = None, []
        self.graph = _build_real_graph(self, checkpointer=MemorySaver())
        self.handle = create_graph_handler(graph=self.graph, store=_InMemoryStore(), manager=SimpleNamespace(
            send=AsyncMock(return_value=True), adapters=[]))

    async def chat(self, messages, **_k):
        during, self.during = self.during, None
        if not during:
            return _FakeResp("Noted.")
        await during()
        return _FakeResp(tool_calls=[_TC("c1", "web_search", {})])

    async def send(self, text, at=None) -> None:
        await self.handle(IncomingMessage("telegram", "telegram:7", text, timestamp=at or time.time(),
                                          context_metadata={"chat_id": "7", "message_id": 1}))

    def say(self, text, at=None, during=None) -> list[dict]:
        async def turn() -> None:
            await self.send(text, at)
            await asyncio.gather(*self.told)

        self.during, self.told = during, []
        asyncio.run(turn())
        assert finish_turn_memory(settle=0) == []
        return self.rows()

    async def add(self, words) -> None:  # while the turn's first step runs
        if words[0] != "/":  # to the task it works on
            task = (store := task_ledger.get_ledger_store()).get_or_create(CHAT)
            task.task_id, task.task_state = "task", "running"
            store.save(task)
        self.told.append(asyncio.create_task(self.send(words)))
        await asyncio.sleep(0.05)
        self.heard = time.time()
        await asyncio.sleep(0.2)

    def rows(self, thread=CHAT) -> list[dict]:
        held = session_manager.get_session_manager().get_by_thread_id(thread).messages
        return [{key: m[key] for key in KEPT if m.get(key)} for m in held]

    def step(self, act, **kw):  # a restore or a fork of the chat as it is now
        async def run():
            state = dict((await self.graph.aget_state({"configurable": {"thread_id": CHAT}})).values)
            record = SimpleNamespace(truncated=False, turn_index=1, seq=1, iteration=1, get_state=lambda: state,
                                     timestamp=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + 1)))
            return await act(self.graph, CHAT, "step", actor="t", surface="web", recorder=Mock(
                get=lambda *_a, **_k: record, forget_after=lambda *_a: 0), **kw)
        return asyncio.run(run())


def asked(rows) -> list[tuple]:
    return [(m["content"], epoch_of(m.get("ts"))) for m in rows if m["role"] == "user" and not is_graph_nudge(m["content"])]


@pytest.mark.parametrize("text", [EN, AR])
def test_each_message_of_equal_words_keeps_its_time_and_its_turn(chat, text):
    before: list[dict] = []
    for n in range(4):
        rows = chat.say(text, T0 + 60 * n)
        assert rows[: len(before)] == before and len(rows) == 2 * n + 2
        assert asked(rows) == [(text, T0 + 60 * k) for k in range(n + 1)]
        before = rows
    for one in ("turn_uid", "turn_id", "closed_at"):
        assert len({m[one] for m in rows if one in m}) == 4


def test_a_question_has_its_own_time_or_none(chat):
    async def look() -> None:  # at the chat's page, as its first turn runs
        (app := FastAPI()).include_router(create_sse_chat_router(graph_getter=lambda: chat.graph))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as page:
            assert (await page.get(f"/api/chat/sessions/{CHAT}/messages")).json()[0]["ts"]

    assert asked(chat.say(EN, T0, during=look)) == [(EN, T0)]
    with session_manager.get_session_manager().transact(CHAT) as held:
        del held.messages[0]["ts"]
    assert asked(chat.say(AR, T0 + 60)) == [(EN, None), (AR, T0 + 60)]


@pytest.mark.parametrize("end", [LLMError("The model's key is refused."), asyncio.CancelledError()], ids=["fails", "stops"])
@pytest.mark.parametrize("text", [EN, AR])
def test_a_question_sent_again_after_a_failure_is_a_message_of_its_own(chat, text, end):
    chat.say(text, T0, during=Mock(side_effect=end))
    chat.say(text, T0 + 60)
    rows = chat.say(PLAN, T0 + 120)
    assert asked(rows) == [(text, T0), (text, T0 + 60), (PLAN, T0 + 120)]
    assert len({m["turn_uid"] for m in rows if m["role"] == "user"}) == 3


@pytest.mark.parametrize("words", [EN, AR])
@pytest.mark.parametrize("door", ["/steer ", "/steer! ", ""])
def test_added_words_keep_the_time_they_were_said(chat, door, words):
    began = time.time()
    chat.say(PLAN, T0, during=lambda: chat.add(door + words))
    rows = chat.say("Thanks", T0 + 60)
    (_plan, first), (note, said), (_thanks, last) = asked(rows)
    assert note.endswith(words) and began <= said <= chat.heard and (first, last) == (T0, T0 + 60)
    fork = chat.step(thread_rewind.fork_thread)["session_id"]
    assert chat.rows(fork) == [{k: v for k, v in m.items() if k != "turn_id"} for m in rows if m["content"][0] != "⚠"]
    chat.step(thread_rewind.rewind_thread)
    assert chat.say(EN, T0 + 120)[: len(rows)] == rows


@pytest.mark.parametrize("words", [EN, AR])
def test_words_added_before_a_turn_stand_under_its_question(chat, words):
    steer.push_soft_steer(CHAT, words)
    held = steer.unread_steers(CHAT)[0]
    seen: list = []
    chat.say(PLAN, T0, during=AsyncMock(side_effect=lambda: seen.extend(asked(chat.rows()))))
    assert seen == [(PLAN, T0), (held["content"], epoch_of(held["ts"]))]
    assert asked(chat.say("Thanks", T0 + 60))[:2] == seen


def test_a_model_is_not_sent_the_time():
    note = steer.steer_message("a note", steer.Said(AR, "2026-12-28T09:00:00+00:00"))
    assert note == {"role": "user", "content": "a note", "ts": "2026-12-28T09:00:00+00:00"}
    assert turn_identity.without_uids([note]) == [steer.steer_message("a note", AR)]  # words of no known time


def q(n, words="yes", **more) -> dict:
    return {"role": "user", "content": words, "ts": f"2026-12-28T09:0{n}:00+00:00", **more}


def a(n, words="Noted.", **more) -> dict:
    return {"role": "assistant", "content": words, "ts": f"2026-12-28T09:0{n}:30+00:00", "closed_at": f"c{n}", "turn_id": f"t{n}",
            **more}


def bare(*rows) -> list[dict]:  # as the graph holds them
    return [{k: m[k] for k in ("role", "content", "turn_uid") if k in m} for m in rows]


OLD = [q(1), a(1, "SAFE"), q(2), a(2, "OTHER"), q(3), a(3, "SAFE")]
SAME = [q(1), a(1), q(2), a(2), q(3), a(3)]
NAMED = [q(1, turn_uid="u1"), a(1), q(2, turn_uid="u2"), a(2), q(3), a(3)]
NEW = {"role": "user", "content": "yes"}
NUDGE = {"role": "user", "content": "[KAZMA_CONTINUE] Go on."}


@pytest.mark.parametrize("stored", [OLD, SAME, NAMED], ids=["old", "same answers", "named"])
@pytest.mark.parametrize("fewer", [0, 1, 2])
@pytest.mark.parametrize("new", [[], [NEW], [{**NEW, "turn_uid": "u4"}]], ids=["nothing new", "unnamed", "named"])
def test_equal_rows_are_matched_in_their_order(stored, fewer, new):
    kept = stored[2 * fewer:]
    assert _merge_transcript(stored, bare(*kept, *new), opening=bool(new)) == [*kept, *new]


def test_a_row_is_of_one_turn_alone():
    one, two = q(1, "one"), q(2, "two")
    assert _merge_transcript([one, two, a(2)], bare(one, a(1), two, a(2))) == [one, *bare(a(1)), two, a(2)]
    stored = [q(1), a(1), q(2, turn_uid="u2"), a(2)]
    assert _merge_transcript(stored, bare(*stored)) == stored
    other = bare(q(3, turn_uid="u3"))
    assert _merge_transcript(stored[2:], other) == other
    since = q(3, turn_uid="u3")  # named since it was stored
    assert _merge_transcript(SAME, bare(*SAME[:4], since, a(3))) == [*SAME[:4], since, a(3)]
    assert _merge_transcript(SAME[:2], [*bare(q(1)), NUDGE, *bare(a(1))]) == [q(1), NUDGE, a(1)]


@pytest.mark.parametrize(("state", "place"), [({"parts": ["p"]}, 2), ({"open": True}, 4)], ids=["done", "running"])
def test_a_row_the_graph_does_not_hold_stays_in_its_turn(state, place):
    extra = {**a(9, "Looking."), **state}
    stored = [*SAME[:2], extra, *SAME[2:4]] if place == 2 else [*SAME[:3], extra, SAME[3]]
    assert _merge_transcript(stored, [*bare(*SAME[:4]), NEW], opening=True) == [
        *SAME[:4][:place], extra, *SAME[:4][place:], NEW]
    later = bare(q(4, "two"), a(4, "Done."))  # its question is not held any more
    assert _merge_transcript(stored, later) == [extra, *later]


def test_a_step_is_placed_by_its_time_past_a_prompt_of_kazmas_own(chat):
    rows = [q(1, author="dana"), a(1), NUDGE, a(1), q(2, author="rami"), a(2), q(3, author="rami"), a(3)]
    assert thread_rewind._transcript_cut(rows, bare(q(2), a(2)), epoch_of(a(2)["ts"])) == 6
    chat.say(EN)
    with session_manager.get_session_manager().transact(CHAT) as held:
        held.messages = rows
    fork = thread_rewind._fork_rows(CHAT, bare(q(1), a(1)), epoch_of(a(1)["ts"]))
    assert fork[0]["author"] == "dana"
