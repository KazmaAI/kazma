"""Run the supervisor, its checkpoint and close_turn with a controlled memory clock."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from kazma_core.agent import turn_identity
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.agent.turn import run_agent_turn
from kazma_core.memory import belief_extractor, consolidator, turn_reconcile, worker_bootstrap
from kazma_core.safety.commitment.resume import build_resume_command

from tests._no_models import finish_turn_memory
from tests import test_forget_only_when_asked as retirement
from tests.test_answered_card_decides_its_calls import _card, _graph, _Script, world  # noqa: F401
from tests.test_chat_edit_forgets_the_old_answer import world as chat_world  # noqa: F401
from tests.test_memory_every_turn import _queued, mem  # noqa: F401

ZONE = timezone(timedelta(hours=3))
WORDS = ("I got to Rome today.", "وصلت روما اليوم.")
CASES = [(kind, n) for kind, count in (
    ("midnight", 6), ("control", 6), ("month", 2), ("approval", 2), ("repair", 2),
    ("full", 1), ("start", 1), ("retry", 1),
) for n in range(count)]


def _clock(monkeypatch, sent):
    clock = SimpleNamespace(now=sent)
    clock.time = lambda: clock.now
    monkeypatch.setattr(turn_identity, "time", clock, raising=False)
    monkeypatch.setattr(consolidator, "time", clock)
    monkeypatch.setattr(belief_extractor, "_turn_zone", lambda: ZONE)
    return clock


def _run(graph, thread, state, clock, answered, approval=False):
    async def run():
        async def drive(data):
            result = await run_agent_turn(graph=graph, thread_id=thread, state=data,
                                          nonstop_config=SimpleNamespace(enabled=False))
            assert not result.error, result.error
            return result

        result = await drive(state)
        if approval:
            assert result.interrupted
            card, iid = await _card(graph, thread)
            clock.now = answered
            result = await drive(build_resume_command(card, approved=True, interrupt_id=iid))
        assert not result.interrupted
        return result.state

    final = asyncio.run(run())
    assert not finish_turn_memory(settle=0)
    return final


@pytest.mark.parametrize("language", [0, 1], ids=["en", "ar"])
@pytest.mark.parametrize(("kind", "n"), CASES)
def test_turn_day(mem, world, monkeypatch, kind, n, language):  # noqa: F811
    day = datetime(2026, 12, 26 - n, 12 if kind == "control" else 23, 59, tzinfo=ZONE)
    if kind == "month":
        day = day.replace(month=12 - n, day=31 - n)
    sent = day.timestamp()
    answered = sent + (7200 if kind == "approval" else 180)
    clock = _clock(monkeypatch, sent)
    thread = world.thread(uuid4().hex)
    question = {"role": "user", "content": WORDS[language]}
    state = dict(initial_supervisor_state(thread_id=thread), messages=[question])
    approval = kind == "approval"
    script = _Script([[("wipe_probe", {"path": "probe"})]] if approval else [])

    async def chat(real=script.chat, **kwargs):
        if not approval:
            clock.now = answered
        return await real(**kwargs)

    script.chat = chat
    live = []
    with monkeypatch.context() as patch:
        if kind == "full":
            patch.setattr(consolidator, "_v2_extract_sem", threading.Semaphore(0))
        if kind == "start":
            patch.setattr(consolidator, "threading", SimpleNamespace(Thread=Mock(side_effect=RuntimeError)))
        if kind in ("retry", "repair"):
            def capture(messages, **kw):
                live.append(kw["at"])
                return kind == "repair"  # a missing write for reconcile to repair

            patch.setattr(consolidator, "_run_turn_memory", capture)
        final = _run(_graph(script, world.ran), thread, state, clock, answered, approval)
    if approval:
        assert world.ran == ["wipe_probe:probe"]
    if kind in ("full", "start", "retry"):
        [payload] = _queued(mem, "post_turn_memory")
        clock.now += 86400
        assert asyncio.run(worker_bootstrap._handle_post_turn_memory(payload))
        assert not live or live == [payload["at"]]
    if kind == "repair":
        row = dict(question, ts=day.astimezone(UTC).isoformat(), turn_uid=final["turn_uid"])
        saved = dict(session_id=thread, thread_id=thread, tenant_id="default", messages=[row],
                     created_at=row["ts"], updated_at=row["ts"])
        assert turn_reconcile._reconcile_session(mem.db, saved, answered + 900, {}) == (1, 0)
    [episode] = mem.db.execute(
        "SELECT *, json_extract(metadata_json, '$.said_by') AS said_by FROM episodes WHERE session_id=?", (thread,))
    said_on = worker_bootstrap._turn_context(mem.db, episode)["said_on"]
    assert said_on == day.date().isoformat()
    if kind == "repair":
        assert [belief_extractor.said_on_iso(at, ZONE) for at in live] == [said_on]
    if kind != "control":
        assert episode["created_at"] == sent
    assert "turn_sent_at" not in question


@pytest.mark.parametrize("surface", ["web", "voice", "gateway"])
def test_saved_row_wins(chat_world, monkeypatch, surface):  # noqa: F811
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from kazma_core.memory.chat_history import epoch_of
    from kazma_ui.sse_chat import create_sse_chat_router
    from kazma_ui.voice_turn import run_voice_user_turn
    from tests.test_chat_rows_keep_their_time import _play

    # Even the graph's opening is later than the stored question.
    _clock(monkeypatch, datetime(2030, 1, 1, tzinfo=UTC).timestamp())
    w = chat_world
    if surface == "gateway":
        [(text, sent)] = _play(w, monkeypatch, lambda say: say(WORDS[0]))
        thread = w.thread
    else:
        graph = _graph(_Script([]), [])
        session = w.store.get_or_create(uuid4().hex, thread_id=uuid4().hex)
        thread = session.thread_id

        async def send():
            if surface == "voice":
                result = await run_voice_user_turn(graph=graph, session=session, thread_id=thread,
                                                   session_id=session.session_id, user_text=WORDS[1])
                assert not result.error
            else:
                app = FastAPI()
                app.include_router(create_sse_chat_router(graph=graph))
                async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as page:
                    response = await page.post("/api/chat/stream",
                                               json={"message": WORDS[0], "session_id": session.session_id})
                    assert response.status_code == 200

        asyncio.run(send())
        assert not finish_turn_memory(settle=0)
        row = w.store.get(session.session_id).messages[0]
        sent, text = epoch_of(row["ts"]), row["content"]
    [episode] = w.db.execute("SELECT user_text, created_at FROM episodes WHERE session_id=?", (thread,))
    assert tuple(episode) == (text, sent)


def test_new_turn_replaces_old_time_and_ignores_stale_finish(monkeypatch):
    clock = _clock(monkeypatch, 1_780_000_000)
    state = {"messages": [{"role": "user", "content": WORDS[0]}]}
    first = turn_identity.open_turn(state)
    clock.now += 3600
    assert not turn_identity.open_turn(None)  # continue the checkpoint
    assert state["turn_sent_at"] == clock.now - 3600
    state["messages"] = [{"role": "user", "content": WORDS[1], "turn_uid": "second"}]
    assert turn_identity.open_turn(state) == "second"
    assert state["turn_sent_at"] == clock.now
    state["_post_turn_memory"] = {"turn": 1, "turn_uid": first, "at": clock.now - 3600}
    assert not consolidator.remember_turn(state)


@pytest.mark.parametrize("invalid", [None, "no", 1577836799, 1_780_000_001, float("nan"), float("inf")])
def test_no_usable_time(monkeypatch, invalid):
    clock = _clock(monkeypatch, 1_780_000_000)
    uid = uuid4().hex
    state = dict(messages=[dict(role="user", content="hello", turn_uid=uid)], turn_uid=uid, turn_sent_at=invalid)
    turn_identity.open_turn(state)
    assert state["turn_sent_at"] == clock.now
    post = {"turn": 1, "turn_uid": uid}
    if invalid is not None:
        post["at"] = invalid
    monkeypatch.setattr(consolidator, "_v2_extract_sem", threading.Semaphore(0))
    defer = Mock()
    monkeypatch.setattr(consolidator, "_defer_turn_memory", defer)

    async def close():
        assert consolidator.remember_turn(dict(state, _post_turn_memory=post))

    asyncio.run(close())
    assert defer.call_args.kwargs["at"] == clock.now


@pytest.mark.parametrize("explicit", [False, True])
def test_retiring_a_home(mem, world, monkeypatch, explicit):  # noqa: F811
    thread = world.thread(uuid4().hex)
    call = retirement._retire_the_old_memory("I live in Rome.", "Rome")
    text = "Forget that I live in Rome. I moved to Milan." if explicit else "I live in Milan now."
    clock = _clock(monkeypatch, 1_780_000_000)
    state = dict(initial_supervisor_state(thread_id=thread), messages=[dict(role="user", content=text)])
    graph = retirement._graph(retirement._Script(*call))
    _run(graph, thread, state, clock, clock.now)
    assert not retirement._turn_kept(mem.db, "old-chat")
    assert retirement._homes(mem.db, "old-chat") == []
    # An explicit forget excludes its own turn. Retiring the old home on an update does not.
    assert retirement._homes(mem.db, thread) == ([] if explicit else ["Milan"])
    assert retirement._turn_kept(mem.db, thread) is not explicit


@pytest.mark.parametrize(("text", "home", "wrong"), [
    ("Remember that I live in Milan now and work at Orbit.", "Milan", "Orbit"),
    ("تذكر أنني أسكن في صلالة وأعمل في مؤسسة النور.", "صلالة", "مؤسسة النور"),
])
def test_the_turns_own_words_outlast_what_the_model_saved_in_it(mem, world, monkeypatch, text, home, wrong):  # noqa: F811
    """The tool writes while the turn runs, after the message was sent: no later statement."""
    thread = world.thread(uuid4().hex)
    clock = _clock(monkeypatch, datetime.now(UTC).timestamp() - 600)
    fact = json.dumps({"subject": "user", "predicate": "lives_in", "object": wrong}, ensure_ascii=False)
    graph = retirement._graph(retirement._Script("memory_store", {"text": text, "metadata": fact}))
    _run(graph, thread, dict(initial_supervisor_state(thread_id=thread), messages=[dict(role="user", content=text)]),
         clock, clock.now)
    assert retirement._homes(mem.db, thread) == [home]
    rows = mem.db.execute("SELECT object, valid_from, valid_until FROM beliefs WHERE predicate='lives_in'").fetchall()
    assert {r["object"] for r in rows} == {home, wrong}, "the tool did save its own reading"
    assert all(r["valid_until"] is None or r["valid_until"] >= r["valid_from"] for r in rows)


def test_a_later_word_from_another_chat_stands(mem, world, monkeypatch):  # noqa: F811
    """Sent first and answered last: the older statement is history."""
    thread = world.thread(uuid4().hex)
    clock = _clock(monkeypatch, datetime.now(UTC).timestamp() - 600)
    script = _Script([])

    async def chat(real=script.chat, **kwargs):
        await asyncio.to_thread(retirement._held, "I live in Oslo.", "Oslo")
        return await real(**kwargs)

    script.chat = chat
    _run(_graph(script, world.ran), thread, dict(initial_supervisor_state(thread_id=thread),
         messages=[dict(role="user", content="I live in Milan.")]), clock, clock.now)
    current = mem.db.execute("SELECT object FROM beliefs WHERE predicate='lives_in' AND valid_until IS NULL").fetchall()
    assert [r["object"] for r in current] == ["Oslo"]


@pytest.mark.parametrize(("first", "home", "then", "now"), [
    ("Remember that I live in Milan now.", "Milan", "Sorry, I live in Oslo now.", "Oslo"),
    ("تذكر أني ساكن في صلالة الحين.", "صلالة", "أنا ساكن في مسقط الحين.", "مسقط"),
])
def test_a_message_that_waited_behind_the_turn_stands(chat_world, first, home, then, now):  # noqa: F811
    """Sent before a tool of the running turn saved its fact, answered after it: the later word."""
    from tests import _tt_graph
    from tests.test_chat_edit_forgets_the_old_answer import _chat

    fact = json.dumps({"subject": "user", "predicate": "lives_in", "object": home}, ensure_ascii=False)
    script, waiting = retirement._Script("memory_store", {"text": first, "metadata": fact}), []

    async def run():
        async with _chat(chat_world, build=lambda _saver: retirement._graph(script)) as say:
            async def chat(real=script.chat, **kwargs):
                if not waiting:
                    waiting.append(asyncio.create_task(say(then)))
                    await asyncio.sleep(0.05)
                return await real(**kwargs)

            script.chat = chat
            await say(first)
            await waiting[0]

    _tt_graph.run(run())
    rows = chat_world.db.execute("SELECT object, extraction_method, valid_until FROM beliefs WHERE predicate='lives_in' "
                                 "ORDER BY valid_from, ingested_at").fetchall()
    assert [r[0] for r in rows if r[2] is None] == [now]
    assert (home, "user_explicit") in {(r[0], r[1]) for r in rows}, "the tool did save it"


@pytest.mark.parametrize("action", ["forget", "reopen", "already_on"])
def test_memory_page_during_answer(mem, world, monkeypatch, action):  # noqa: F811
    from kazma_core.memory import chat_history, forget

    thread = world.thread(uuid4().hex)
    clock = _clock(monkeypatch, 1_780_000_000)
    saved = []
    monkeypatch.setattr(chat_history, "conversations_for", lambda *a, **k: [{"messages": saved}])
    if action == "reopen":
        assert forget.set_chat_remembered(thread, False, tenant_id="default")["ok"]
    question = dict(role="user", content="Remember this chat again. I live in Milan.", turn_uid=uuid4().hex)
    saved.append(dict(question, ts=datetime.fromtimestamp(clock.now, UTC).isoformat()))
    state = dict(initial_supervisor_state(thread_id=thread), messages=[question])
    script = _Script([])
    decisions = []

    async def chat(real=script.chat, **kwargs):
        if action == "forget":
            result = await asyncio.to_thread(forget.forget_chat, thread, tenant_id="default")
        else:
            result = await asyncio.to_thread(forget.set_chat_remembered, thread, True, tenant_id="default")
        decisions.append(result["ok"])
        return await real(**kwargs)

    script.chat = chat
    _run(_graph(script, world.ran), thread, state, clock, clock.now)
    assert decisions == [True]
    assert retirement._turn_kept(mem.db, thread) == (action == "already_on")
    assert retirement._homes(mem.db, thread) == (["Milan"] if action == "already_on" else [])
