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
from kazma_gateway.agent_handler.graph import _convert_messages_to_dicts, _merge_transcript
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import thread_rewind
from kazma_ui.sse_chat import create_sse_chat_router
from tests import _tt_graph as tt, test_chat_edit_forgets_the_old_answer as chat_app
from tests.test_chat_edit_forgets_the_old_answer import world  # noqa: F401 -- the fixture

EN, AR, PLAN, T0 = "I live in Lisbon.", "أنا أعيش في مسقط.", "Plan my trip", 1_790_000_000.0


def _rows(world) -> list[dict]:
    return [{key: m[key] for key in ("role", "content", "ts", "closed_at", "turn_id", "turn_uid") if m.get(key)}
            for m in world.store.get_by_thread_id(world.thread).messages]


def _play(world, monkeypatch, story) -> list:
    clock = itertools.count(T0, 60)
    monkeypatch.setattr(chat_app, "IncomingMessage", lambda *a, **k: IncomingMessage(*a, timestamp=next(clock), **k))
    world.state = {"configurable": {"thread_id": world.thread, "checkpoint_ns": ""}}
    async def run() -> None:
        async with chat_app._chat(world) as say:
            await story(say)
    tt.run(run())
    return [(m["content"], epoch_of(m.get("ts"))) for m in _rows(world) if m["role"] == "user"]


async def _compact(world) -> dict:  # to its last turn, by the graph's own trim
    state = dict((await world.graph.aget_state(world.state)).values)
    state["messages"] = turn_input.trim_messages_deterministic(state["messages"], max_tokens=1)
    await world.graph.aupdate_state(world.state, {"messages": state["messages"]})
    return state


@pytest.mark.parametrize("end", [None, LLMError("Key refused"), asyncio.CancelledError()], ids=["ok", "fails", "stops"])
@pytest.mark.parametrize("upgrade", [False, True])
@pytest.mark.parametrize("text", [EN, AR])
def test_equal_messages_keep_their_time_and_their_turn(world, monkeypatch, text, upgrade, end):  # noqa: F811
    def unnamed() -> None:
        with world.store.transact(world.thread) as chat:
            next(m for m in reversed(chat.messages) if m["role"] == "user").pop("turn_uid")
    async def story(say):
        if end:
            with monkeypatch.context() as broken:
                broken.setattr(world.model, "chat", Mock(side_effect=end))
                await say(text)
        else:
            for n in range(3):
                before = _rows(world) if n else []
                await say(text)
                assert _rows(world)[:len(before)] == before
            await _compact(world)
        before = _rows(world)
        if upgrade:
            await asyncio.to_thread(unnamed)
        await say(text)
        if end:
            await say(PLAN)
        else:
            assert _rows(world)[:len(before)] == before and len(_rows(world)) == 8
    sent = [text, text, PLAN] if end else [text] * 4
    assert _play(world, monkeypatch, story) == [(v, T0 + 60 * k) for k, v in enumerate(sent)]
    for key in (["turn_uid"] if end else ["turn_uid", "turn_id", "closed_at"]):
        assert len({m[key] for m in _rows(world) if key in m}) == len(sent)


def test_a_look_at_the_page_as_the_first_turn_runs_keeps_the_time(world, monkeypatch):  # noqa: F811
    async def answer(real=world.model.chat, **sent):
        (app := FastAPI()).include_router(create_sse_chat_router(graph_getter=lambda: world.graph))
        async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as page:
            assert (await page.get(f"/api/chat/sessions/{world.thread}/messages")).json()[0]["ts"]
        return await real(**sent)
    world.model.chat = answer
    assert _play(world, monkeypatch, lambda say: say(EN)) == [(EN, T0)]


@pytest.mark.parametrize(("earlier", "uid", "messages"), [("Look", "u", 1), ("Look", "", 2), ("Look here", "", 2)])
def test_a_message_after_one_with_a_picture(earlier, uid, messages):
    held = [q(1, [{"type": "text", "text": earlier}, {"type": "image_url", "image_url": {}}], turn_uid=uid)]
    graph = SimpleNamespace(checkpointer=1, aget_state=AsyncMock(return_value=SimpleNamespace(values={"messages": held})))
    rows = asyncio.run(turn_input.build_turn_messages(graph, {}, user_text="Look", turn_uid="u"))
    assert len(rows) == messages and rows[0] == held[0]
    if messages == 2:
        assert rows[1] == {"role": "user", "content": "Look", "turn_uid": "u"}


@pytest.mark.parametrize(("way", "left"), [
    ("nothing", [PLAN, "Done."]), ("forgotten", [PLAN, "Done."]), ("/undo", [PLAN]), ("/edit By train.", [PLAN, "By train."]),
    ("restored", []), ("repeat", []), ("restored, the page not cut", []), ("/reset", None), ("deleted", None)])
def test_a_compacted_chat_keeps_its_older_turns_but_not_what_was_taken_back(world, monkeypatch, way, left):  # noqa: F811
    async def story(say) -> None:
        await say(EN)
        await say(AR)
        world.older, then = _rows(world), await _compact(world)
        assert [m["content"] for m in then["messages"] if m["role"] == "user"] == [AR]
        await say(AR if way == "repeat" else PLAN)
        if way[0] == "/":
            await say(way)
        elif way == "forgotten":
            assert forget.forget_chat(world.thread, tenant_id="default")["ok"]
        elif way == "deleted":
            world.store.delete(world.store.get_by_thread_id(world.thread).session_id)
            await world.graph.checkpointer.adelete_thread(world.thread)
        elif way != "nothing":
            if way.endswith("cut"):
                monkeypatch.setattr(thread_rewind, "_rewind_transcript", Mock(side_effect=OSError))
            step = SimpleNamespace(truncated=False, turn_index=1, seq=1, iteration=1, get_state=lambda: then,
                                   timestamp=_rows(world)[3]["ts"])
            await thread_rewind.rewind_thread(world.graph, world.thread, "step", actor="t", surface="web", recorder=Mock(
                get=lambda *_a, **_k: step, forget_after=lambda *_a: 0))
            assert way.endswith("cut") or _rows(world) == world.older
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
STEPS, SAID, GO = a(1, parts=["p"]), q(2, "/steer By train"), q(1, "[KAZMA_CONTINUE] Go on.")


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
    ([ONE, a(1), STEPS, a(2, "B")], [ONE, a(2, "B"), a(1)], [ONE, a(2, "B"), STEPS]),
    ([q(1, "other"), STEPS], [ONE, TWO], [{**ONE, "ts": q(9)["ts"]}, {**TWO, "ts": q(9)["ts"]}]),
    ([ONE, a(1), TWO, a(2)], [BARE], [BARE]),
    ([ONE, q(2, "one")], [ONE, TWO], [ONE, dict(TWO, ts=q(9)["ts"])]),
    ([HELLO], [HELLO, q(9)], [HELLO, q(9)]),
    ([ONE, a(1)], [BARE, ONE, a(1)], [BARE, ONE, a(1)]),
    # A copy that begins within a turn, its question cut off: with added words.
    ([HELLO, ONE, a(1), TWO, SAID], [SAID, a(2)], [HELLO, ONE, a(1), TWO, SAID, BARE]),
    ([HELLO, ONE, a(1), TWO, SAID, a(2)], [SAID, a(2), q(9)], [HELLO, ONE, a(1), TWO, SAID, a(2), q(9)]),
    ([HELLO, ONE, SAID, a(1), TWO], [SAID, a(1), TWO, a(2)], [HELLO, ONE, SAID, a(1), TWO, BARE]),
    ([q(1), SAID, a(1), q(3), a(3)], [SAID, a(1), q(3), a(3)], [q(1), SAID, a(1), q(3), a(3)]),  # unique steer
    ([{"role": "user", "content": "old"}, a(1)], [{"role": "user", "content": "old"}, a(1), q(9)],
     [q(9, "old"), a(1), q(9)]),  # use the next known time
    ([q(1), a(1), q(2), a(2, "B")], [q(1), a(1), q(2, turn_uid="u2"), a(2, "B"), q(9, "new")],
     [q(1), a(1), q(2, turn_uid="u2"), a(2, "B"), q(9, "new")]),
    ([ONE, a(1)], [q(2, "one", turn_uid="gone"), a(1), q(9)], [q(9, "one", turn_uid="gone"), BARE, q(9)]),
    ([ONE, STEPS], [dict(ONE, content="one, with more"), a(1)], [dict(ONE, content="one, with more"), STEPS]),
])
def test_a_row_is_matched_and_kept_in_its_own_turn_alone(stored, copy, rows):
    assert merged(stored, *copy) == rows


def test_a_question_with_no_row_of_its_own_came_before_the_next_one():
    rows = merged([TWO, STEPS], ONE, a(1), TWO, GO, a(2), q(9, "new"))
    assert [m["content"] for m in merged([], SAID, a(2))] == [SAID["content"], BARE["content"]]  # nothing is stored yet
    assert rows[3].pop("ts") and rows == [{**ONE, "ts": TWO["ts"]}, BARE, TWO, bare(GO), STEPS, q(9, "new")]
    kept = [ONE, GO, a(1), TWO, a(2, "B"), q(3), last := a(3, "Last.", parts=["p"])]  # GO, an older turn's; last tells
    assert [bare(m) for m in merged(kept, GO, last, q(9))] == [bare(m) for m in [*kept[:-1], GO, last, q(9)]]


@pytest.mark.parametrize("words", [EN, AR])
def test_prompt_and_identity(words):
    prompt, new = q(1, "[KAZMA_PLAN_EXECUTE_CONTINUE] " + words), q(9, words, turn_uid="new")
    old = q(1, words, author="A")
    rows = merged([ONE, a(1), q(2, words, turn_uid="later")], prompt, a(2, words), q(9, turn_uid="new"))
    assert [m["content"] for m in rows] == [prompt["content"], words, "yes"]
    assert _convert_messages_to_dicts([inject := bare(q(9, "CONTINUITY: " + words, turn_uid="user"))]) == [inject]
    asked = q(9, prompt["content"], turn_uid="real")
    assert len(merged([ONE, asked], prompt, new)) == 2
    assert merged([ONE, STEPS], ONE, asked) == [ONE, STEPS, asked]
    assert merged([ONE, STEPS, asked], asked) == [ONE, STEPS, asked]
    for prior in ([ONE, STEPS], [old, STEPS], [old]):
        assert merged(prior, new, BARE) == [new, BARE]
    for reply in (a(1, **{flag: True}) for flag in ("parts", "open", "pending", "activity")):  # on the page alone
        for first in (q(1, words), q(1, words, turn_uid="first")):
            assert merged([first, reply, TWO], first, TWO) == [first, reply, TWO]
    assert merged([old, STEPS], new, TWO) == [dict(new, ts=old["ts"]), STEPS, dict(TWO, ts=new["ts"])]


@pytest.mark.parametrize("words", [EN, AR])
@pytest.mark.parametrize("picture", [False, True])
def test_real_trim(words, picture):
    from kazma_core.agent.plan_fence import AUTO_CONTINUE_PROMPT
    prompt = q(1, AUTO_CONTINUE_PROMPT)
    tail = [m for n in range(8) for m in (q(n, words, turn_uid=str(n)), a(n))]
    stored = [ONE, prompt, a(1), TWO, prompt, a(2, words * 2000, parts=["step"], cost=3), *tail]
    copy = [bare(m) for m in stored]
    if picture:
        copy[6]["content"] = [{"type": "text", "text": words}, {"type": "image_url", "image_url": {}}]
        stored[7].update(parts=["picture"], cost=2)
    rows = _merge_transcript(stored, turn_input.trim_messages_deterministic(copy, max_tokens=2000))
    assert stored[7] in rows and rows[:5] == stored[:5]
