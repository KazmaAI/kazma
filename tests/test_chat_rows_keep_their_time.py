"""Chat-app transcript times and answer ownership with a stand-in model."""

from __future__ import annotations

import asyncio
import itertools
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from kazma_core.agent import turn_input
from kazma_core.llm_provider import LLMError
from kazma_core.memory import forget
from kazma_core.memory.chat_history import epoch_of
from kazma_gateway.agent_handler.graph import _merge_transcript
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import thread_rewind
from kazma_ui.sse_chat import create_sse_chat_router
from tests import _tt_graph as tt, test_chat_edit_forgets_the_old_answer as chat_app
from tests.test_chat_edit_forgets_the_old_answer import world  # noqa: F401 -- the fixture

EN, AR, PLAN = "I live in Lisbon.", "أنا أعيش في مسقط.", "Plan my trip"
T0 = 1_790_000_000.0


def _rows(world) -> list[dict]:
    return [{key: m[key] for key in ("role", "content", "ts", "closed_at", "turn_id", "turn_uid") if m.get(key)}
            for m in world.store.get_by_thread_id(world.thread).messages]


def _asked(world) -> list[tuple]:
    return [(m["content"], epoch_of(m.get("ts"))) for m in _rows(world) if m["role"] == "user"]


def _play(world, monkeypatch, story) -> None:
    """*story* in one chat; its messages come a minute apart, from T0 on."""
    clock = itertools.count(T0, 60)
    monkeypatch.setattr(chat_app, "IncomingMessage", lambda *a, **k: IncomingMessage(*a, timestamp=next(clock), **k))
    world.state = {"configurable": {"thread_id": world.thread, "checkpoint_ns": ""}}

    async def run() -> None:
        async with chat_app._chat(world) as say:
            await story(say)
    tt.run(run())


async def _compact(world) -> dict:  # to its last turn, by the graph's own trim
    state = dict((await world.graph.aget_state(world.state)).values)
    state["messages"] = turn_input.trim_messages_deterministic(state["messages"], max_tokens=1)
    await world.graph.aupdate_state(world.state, {"messages": state["messages"]})
    return state


@pytest.mark.parametrize("text", [EN, AR])
def test_equal_messages_keep_their_time_and_their_turn(world, monkeypatch, text):  # noqa: F811
    async def story(say) -> None:
        before: list[dict] = []
        for n in range(4):
            await say(text)
            assert _rows(world)[: len(before)] == before
            before = _rows(world)
            if n == 2:
                await _compact(world)

    _play(world, monkeypatch, story)
    assert _asked(world) == [(text, T0 + 60 * k) for k in range(4)] and len(_rows(world)) == 8
    assert all(len({m[one] for m in _rows(world) if one in m}) == 4 for one in ("turn_uid", "turn_id", "closed_at"))


def test_a_look_at_the_page_as_the_first_turn_runs_keeps_the_time(world, monkeypatch):  # noqa: F811
    async def answer(real=world.model.chat, **sent):
        (app := FastAPI()).include_router(create_sse_chat_router(graph_getter=lambda: world.graph))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as page:
            assert (await page.get(f"/api/chat/sessions/{world.thread}/messages")).json()[0]["ts"]
        return await real(**sent)

    world.model.chat = answer
    _play(world, monkeypatch, lambda say: say(EN))
    assert _asked(world) == [(EN, T0)]


@pytest.mark.parametrize("end", [LLMError("The model's key is refused."), asyncio.CancelledError()], ids=["fails", "stops"])
@pytest.mark.parametrize("text", [EN, AR])
def test_a_question_sent_again_after_a_failure_is_its_own(world, monkeypatch, text, end):  # noqa: F811
    async def story(say) -> None:
        with monkeypatch.context() as broken:
            broken.setattr(world.model, "chat", Mock(side_effect=end))
            await say(text)
        await say(text)
        await say(PLAN)

    _play(world, monkeypatch, story)
    assert _asked(world) == [(text, T0), (text, T0 + 60), (PLAN, T0 + 120)]
    assert len({m["turn_uid"] for m in _rows(world) if m["role"] == "user"}) == 3


@pytest.mark.parametrize(("earlier", "messages"), [("Look", 1), ("Look here", 2)])
def test_a_message_after_one_with_a_picture(earlier, messages):
    held = [{"role": "user", "content": [{"type": "text", "text": earlier}, {"type": "image_url", "image_url": {}}]}]
    graph = SimpleNamespace(checkpointer=1, aget_state=AsyncMock(return_value=SimpleNamespace(values={"messages": held})))
    assert len(asyncio.run(turn_input.build_turn_messages(graph, {}, user_text="Look", turn_uid="u"))) == messages


@pytest.mark.parametrize(("way", "left"), [
    ("nothing", [PLAN, "Done."]), ("forgotten", [PLAN, "Done."]), ("/undo", [PLAN]), ("/edit By train.", [PLAN, "By train."]),
    ("restored", []), ("restored, the page not cut", []), ("/reset", None), ("deleted", None)])
def test_a_compacted_chat_keeps_its_older_turns_but_not_what_was_taken_back(world, monkeypatch, way, left):  # noqa: F811
    async def story(say) -> None:
        await say(EN)
        await say(AR)
        world.older, then = _rows(world), await _compact(world)
        assert [m["content"] for m in then["messages"] if m["role"] == "user"] == [AR]
        await say(PLAN)
        if way[0] == "/":
            await say(way)
        elif way == "forgotten":
            assert forget.forget_chat(world.thread, tenant_id="default")["ok"]
        elif way == "deleted":
            world.store.delete(world.store.get_by_thread_id(world.thread).session_id)
            await world.graph.checkpointer.adelete_thread(world.thread)
        elif way != "nothing":
            if way != "restored":
                monkeypatch.setattr(thread_rewind, "_rewind_transcript", Mock(side_effect=OSError))
            step = SimpleNamespace(truncated=False, turn_index=1, seq=1, iteration=1, get_state=lambda: then,
                                   timestamp=_rows(world)[3]["ts"])
            await thread_rewind.rewind_thread(world.graph, world.thread, "step", actor="t", surface="web", recorder=Mock(
                get=lambda *_a, **_k: step, forget_after=lambda *_a: 0))
        await say("Thanks")

    _play(world, monkeypatch, story)
    older = [] if left is None else world.older
    assert _rows(world)[: len(older)] == older
    assert [m["content"] for m in _rows(world)[len(older):]] == [*(left or []), "Thanks", "Done."]


def q(n, words="yes", **more) -> dict:
    return {"role": "user", "content": words, "ts": f"2026-12-28T09:0{n}:00+00:00", **more}


def a(n, words="Noted.", **more) -> dict:
    return {"role": "assistant", "content": words, "ts": f"2026-12-28T09:0{n}:30+00:00", "turn_id": f"t{n}", **more}


def bare(m) -> dict:  # as the graph holds it
    return {k: m[k] for k in ("role", "content", "turn_uid") if k in m}


def merged(stored, *copy) -> list[dict]:
    return _merge_transcript(stored, [bare(m) for m in copy], said_at=epoch_of(q(9)["ts"]))


HELLO = a(0, "Good morning.")  # Kazma's own message, before any question
ONCE = [HELLO, q(1, "one"), a(1), q(2, "two"), a(2), q(3, "three"), a(3)]
OLD = [HELLO, q(1), a(1, "SAFE"), q(2), a(2, "OTHER"), q(3), a(3, "SAFE")]
NAMED = [HELLO, q(1, turn_uid="u1"), a(1), q(2, turn_uid="u2"), a(2), q(3, turn_uid="u3"), a(3)]


@pytest.mark.parametrize("fewer", [0, 1, 2])
@pytest.mark.parametrize("stored", [ONCE, OLD, NAMED], ids=["once", "old", "named"])
def test_equal_rows_follow_ids_or_main(stored, fewer):
    last = {(m["role"], m["content"]): m for m in stored}
    for copy in (stored[1 + 2 * fewer:], stored):
        for new in ([], [q(9)], [q(9, turn_uid="u4")]):
            expected = [last.get((m["role"], m["content"]), m) if not m.get("turn_uid") else m for m in [*copy, *new]]
            assert merged(stored, *copy, *new) == ([*stored, *new] if stored is NAMED else expected)


ONE, TWO, BARE = q(1, "one", turn_uid="u1"), q(2, "two", turn_uid="u2"), {"role": "assistant", "content": "Noted."}
STEPS, SAID = a(1, parts=["p"]), q(2, "/steer By train")


@pytest.mark.parametrize(("stored", "copy", "rows"), [
    ([ONE, STEPS], [TWO, a(2)], [{**TWO, "ts": q(9)["ts"]}, BARE]),  # equal answers to other questions
    ([ONE, STEPS], [{**ONE, "turn_uid": "u3"}, a(1)], [{**ONE, "turn_uid": "u3", "ts": q(9)["ts"]}, BARE]),
    ([ONE, STEPS, TWO, a(2)], [ONE, TWO, a(2)], [ONE, STEPS, TWO, a(2)]),
    ([ONE, STEPS, a(2)], [ONE, a(2)], [ONE, STEPS, a(2)]),
    ([ONE, a(1, "Looking.", parts=["p"]), a(1)], [ONE, a(1)], [ONE, a(1)]),  # one row for a reply
    ([ONE, {**STEPS, "open": True}, a(2)], [ONE, a(2)], [ONE, a(2), {**STEPS, "open": True}]),  # it still runs
    ([ONE, TWO, STEPS, q(3), a(3)], [ONE, q(3), a(3)], [ONE, q(3), a(3)]),  # never without its question
    ([STEPS, TWO, a(2)], [BARE, ONE, a(1), TWO, a(2)], [STEPS, {**ONE, "ts": TWO["ts"]}, BARE, TWO, a(2)]),
    ([q(1), a(1), TWO, a(2), q(3), a(3)], [q(1), a(1), TWO, a(2)], [q(1), a(1), TWO, a(2)]),  # before the later one
    ([q(1), a(1), TWO, a(2)], [TWO, a(2), q(9), a(9)], [q(1), a(1), TWO, a(2), q(9), BARE]),  # after the earlier one
    ([HELLO], [HELLO, q(9)], [HELLO, q(9)]),
    ([ONE, a(1)], [BARE, ONE, a(1)], [BARE, ONE, a(1)]),
    # A copy that begins within a turn, its question cut off: with added words.
    ([HELLO, ONE, a(1), TWO, SAID], [SAID, a(2)], [HELLO, ONE, a(1), TWO, SAID, BARE]),
    ([HELLO, ONE, a(1), TWO, SAID, a(2)], [SAID, a(2), q(9)], [HELLO, ONE, a(1), TWO, SAID, a(2), q(9)]),
    ([HELLO, ONE, SAID, a(1), TWO], [SAID, a(1), TWO, a(2)], [HELLO, ONE, SAID, a(1), TWO, BARE]),
    ([q(1), SAID, a(1), q(3), a(3)], [SAID, a(1), q(3), a(3)], [q(1), SAID, a(1), q(3), a(3)]),  # unique steer
    ([{"role": "user", "content": "old"}, a(1)], [{"role": "user", "content": "old"}, a(1), q(9)],
     [q(9, "old"), a(1), q(9)]),  # use the next known time
])
def test_a_row_is_matched_and_kept_in_its_own_turn_alone(stored, copy, rows):
    assert merged(stored, *copy) == rows


def test_a_question_with_no_row_of_its_own_came_before_the_next_one():
    """The page's copy holds a long chat's newest rows alone, and no prompt of Kazma's own."""
    nudge = q(1, "[KAZMA_CONTINUE] Go on.")
    rows = merged([TWO, STEPS], ONE, a(1), TWO, nudge, a(2), q(9, "new"))
    assert [m["content"] for m in merged([], SAID, a(2))] == [SAID["content"], BARE["content"]]  # nothing is stored yet
    assert rows[3].pop("ts") and rows == [{**ONE, "ts": TWO["ts"]}, BARE, TWO, bare(nudge), STEPS, q(9, "new")]


@pytest.mark.parametrize("words", [EN, AR])
@pytest.mark.parametrize("flag", ["parts", "open", "pending", "activity"])
@pytest.mark.parametrize("uid", ["", "first"])
def test_page_only_answer(words, flag, uid):
    first = q(1, words, **({"turn_uid": uid} if uid else {}))
    reply = a(1, **{flag: True})
    assert merged([first, reply, TWO], first, TWO) == [first, reply, TWO]


@pytest.mark.parametrize("words", [EN, AR])
def test_restore_without_evidence(words):
    prompt = q(1, "[KAZMA_PLAN_EXECUTE_CONTINUE] " + words)
    rows = merged([ONE, a(1), q(2, words, turn_uid="later")], prompt, a(2, words), q(9, turn_uid="new"))
    assert [m["content"] for m in rows] == [prompt["content"], words, "yes"]


@pytest.mark.parametrize("words", [EN, AR])
def test_prompt_as_question(words):
    asked = q(9, "[KAZMA_PLAN_EXECUTE_CONTINUE] " + words, turn_uid="real")
    assert merged([ONE, STEPS], ONE, asked) == [ONE, STEPS, asked]
    assert merged([ONE, STEPS, asked], asked) == [ONE, STEPS, asked]


@pytest.mark.parametrize("words", [EN, AR])
def test_new_identity(words):
    new = q(9, words, turn_uid="new")
    old = q(1, words, author="A")
    assert merged([ONE, STEPS], new, BARE) == [new, BARE]
    assert merged([old, STEPS], new, BARE) == [new, BARE]
    assert merged([old], new) == [{**new, "ts": old["ts"], "author": "A"}]


def test_cut_reply_needs_evidence():
    held = [ONE, a(1), TWO, a(2)]
    assert merged(held, BARE) == [BARE]
    assert _merge_transcript(held, [a(1)]) == held[:2]
    assert _merge_transcript(held, [a(2)]) == held
