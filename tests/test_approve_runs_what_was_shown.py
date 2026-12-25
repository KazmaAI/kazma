"""An Approve runs the calls its card showed, or nothing (2026-12-25).

A person who did not answer a card for two file writes and asked for something
else saw the first two writes on every page, pressed Approve, and Kazma ran the
second two, which nobody had shown them. A card for several calls was known by
the names of its tools only, so every such card of a chat was one card.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from kazma_core.safety import hitl_gates
from kazma_ui.hitl_gate_bridge import (
    gate_claimed,
    gate_names_interrupt,
    gate_pending_from_payload,
    pending_items_from_registry,
)

from tests.test_answered_card_decides_its_calls import _graph, _Script, world  # noqa: F401 -- world is a fixture
from tests.test_hitl_card_readability import _card_of

OLD, NEW, LAST = ["old one", "old two"], ["الملف الأول", "الملف الثاني"], ["last one", "last two"]


@pytest.fixture(autouse=True)
def gates(tmp_path, monkeypatch):
    monkeypatch.setattr(hitl_gates, "_db_path_override", str(tmp_path / "gates.db"))
    monkeypatch.setattr(hitl_gates, "_schema_ready", False)


def _writes(words: list[str]) -> list[dict[str, Any]]:
    return [{"name": "file_write", "arguments": {"path": f"{i}.txt", "content": w}} for i, w in enumerate(words)]


async def test_the_page_shows_the_calls_an_approve_would_run(monkeypatch):
    """What the Dashboard lists for a pause is that pause's calls."""
    first, second = [await _card_of(monkeypatch, *_writes(words)) for words in (OLD, NEW)]
    await gate_pending_from_payload({**first, "thread_id": "th-1", "interrupt_id": "a" * 32})
    await gate_pending_from_payload({**second, "thread_id": "th-1", "interrupt_id": "b" * 32})
    named = [item for item in await pending_items_from_registry()
             if await gate_names_interrupt("th-1", item["gate_id"], "b" * 32, second)]
    assert [[t["args"]["content"] for t in item["tools"]] for item in named] == [NEW]


# ── the real chat, the real approve route, a real graph ──────────────────


class _Kazma:
    """The chat and approval routes over the real graph; the model is scripted."""

    def __init__(self, ran: list[str], *asks: list[str], graph: Any = None) -> None:
        from kazma_ui.routes_direct import misc
        from kazma_ui.sse_chat import create_sse_chat_router

        plan = [[("wipe_probe", {"path": path}) for path in ask] for ask in asks]
        self.ran, self.graph, self.streams = ran, _graph(_Script(plan), ran), []
        if graph is not None:  # started again: the same checkpoints
            self.graph.checkpointer = graph.checkpointer
        app = FastAPI()
        app.include_router(create_sse_chat_router(graph=self.graph))
        misc.register_misc_routes(SimpleNamespace(
            app=app, templates=None, agent=None, gateway=None, chat_adapters=None, _init_errors=[],
            session_store=None, _graph_holder={},
            _hitl_state={"graph": self.graph, "checkpointer": self.graph.checkpointer}))
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1)),
                                      base_url="http://127.0.0.1", timeout=60)

    async def asks(self, text: str, calls: list[str]) -> str:
        """A message, and the card its turn waits at, found by the calls it
        shows as a person finds it. The page's stream stays open meanwhile."""
        self.streams.append(asyncio.create_task(
            self.http.post("/api/chat/stream", json={"message": text, "session_id": "s-shown"})))
        for _ in range(500):
            cards = await self.cards()
            found = [gate for gate, shown in cards if shown == calls]
            if found:
                return found[0]
            await asyncio.sleep(0.02)
        raise AssertionError(f"no page shows the calls that wait, {calls}: {cards}")

    async def cards(self) -> list[tuple[str, list[str]]]:
        """Every waiting card: its id, and the calls it shows."""
        listed = (await self.http.get("/api/pending-approvals")).json()["pending"]
        return [(c["gate_id"], [t["args"]["path"] for t in c["tools"]]) for c in listed]

    @property
    def thread(self) -> str:
        from kazma_ui.session_manager import get_session_manager

        return get_session_manager().get("s-shown").thread_id

    async def approve(self, gate: str) -> int:
        """The page's Approve on the card *gate*."""
        sent = await self.http.post(f"/api/approve/{self.thread}",
                                    json={"action": "approve", "scope": "once", "interrupt_id": gate})
        for _ in range(300):  # the approved calls run after the answer
            if sent.status_code != 200 or len(self.ran) >= 2:
                break
            await asyncio.sleep(0.02)
        return sent.status_code

    async def press(self, gate: str) -> bool:
        """The same Approve from Telegram's button on the card *gate*."""
        from kazma_core.sessions.directory import record_thread_owner
        from kazma_gateway.agent_handler.hitl import _handle_hitl_resume
        from kazma_gateway.gateway import IncomingMessage
        from kazma_ui.thread_locks import thread_mutation

        record_thread_owner(self.thread, "telegram:user")
        message = IncomingMessage("telegram", "user", f"/hitl approve {self.thread}~{gate}",
                                  context_metadata={"chat_id": 1, "callback_query_id": "b"})
        return await _handle_hitl_resume(
            message, self.graph, {}, self.thread, SimpleNamespace(get=AsyncMock(return_value={})),
            SimpleNamespace(send=AsyncMock(return_value=True)), AsyncMock(side_effect=thread_mutation))

    async def __aenter__(self) -> _Kazma:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        for stream in self.streams:
            stream.cancel()
        await asyncio.gather(*self.streams, return_exceptions=True)
        await self.http.aclose()


@pytest.fixture
def kazma(world, monkeypatch):  # noqa: F811 -- the imported fixture
    monkeypatch.setattr("kazma_ui.sse_chat._is_cloud_url", lambda _url: False)
    monkeypatch.setattr("kazma_ui.auth.get_kazma_secret", lambda: "")
    monkeypatch.setenv("KAZMA_GATEWAY_ADMINS", "telegram:user")
    return lambda *asks, **kw: _Kazma(world.ran, *asks, **kw)


def _ran(calls: list[str]) -> list[str]:
    return [f"wipe_probe:{path}" for path in calls]


async def test_an_approve_runs_the_calls_the_page_showed(kazma):
    """Three requests, none answered: only the last one's card can be approved."""
    async with kazma(OLD, NEW, LAST) as app:
        shown = [await app.asks(text, calls) for text, calls in
                 (("clean up", OLD), ("نظف هذا أيضا", NEW), ("and these", LAST))]
        assert app.ran == [], "nothing runs before an answer"
        assert [await app.approve(gate) for gate in shown[:2]] == [409, 409], "their question is gone"
        assert app.ran == [], f"an old card's Approve ran calls it did not show: {app.ran}"
        assert await app.cards() == [(shown[2], LAST)], "a refused card closes; the one that waits is shown"
        assert await app.approve(shown[2]) == 200
        assert app.ran == _ran(LAST)


async def test_the_same_calls_asked_twice_are_two_questions(kazma):
    """Asked again on purpose, the calls wait on a card of their own, and run once."""
    async with kazma(NEW, NEW) as app:
        first = await app.asks("احذف الملفين", NEW)
        app.streams.append(asyncio.create_task(app.http.post(
            "/api/chat/stream", json={"message": "مرة أخرى", "session_id": "s-shown"})))
        for _ in range(500):
            if len(await app.cards()) == 2:
                break
            await asyncio.sleep(0.02)
        assert [shown for _, shown in await app.cards()] == [NEW, NEW], "the second question has no card"
        second = next(gate for gate, _ in await app.cards() if gate != first)
        assert await app.approve(first) == 409 and app.ran == []
        assert await app.approve(second) == 200 and app.ran == _ran(NEW)
        assert await app.approve(second) == 409 and app.ran == _ran(NEW), "approved again, it ran again"


async def test_a_restart_finds_the_waiting_card_again(kazma):
    """The same pause read again after a restart is the same card."""
    async with kazma(NEW) as before:
        shown = await before.asks("احذف الملفين", NEW)
        async with kazma([], graph=before.graph) as app:
            snapshot = await app.graph.aget_state({"configurable": {"thread_id": app.thread, "checkpoint_ns": ""}})
            waiting, = [i for task in snapshot.tasks for i in task.interrupts]
            await gate_pending_from_payload({**waiting.value, "thread_id": app.thread, "interrupt_id": waiting.id})
            assert await app.cards() == [(shown, NEW)], "one question has one card"
            assert await app.approve(shown) == 200 and app.ran == _ran(NEW)


@pytest.mark.parametrize("kept", ["the older question's card", "its own card"])
async def test_a_card_an_older_kazma_kept_is_asked_again(kazma, kept):
    """An older Kazma knew both questions by their tools' names and kept one
    card. It is matched with nothing, and the page then shows the calls that wait."""
    async with kazma(OLD, NEW) as app:
        first = await app.asks("clean up", OLD)
        second = await app.asks("نظف هذا أيضا", NEW)
        stays, gone = (first, second) if kept.startswith("the older") else (second, first)
        names = hitl_gates.make_gate_id(app.thread, "2 tools", {"tools": ["wipe_probe", "wipe_probe"]})
        with hitl_gates._connect() as conn:
            conn.execute("DELETE FROM hitl_gates WHERE gate_id = ?", (gone,))
            conn.execute("UPDATE hitl_gates SET alias_id = ? WHERE gate_id = ?", (names, stays))
        assert await app.approve(stays) == 409 and app.ran == []
        assert await app.cards() == [(second, NEW)], "the calls that wait are shown"
        assert await app.approve(second) == 200 and app.ran == _ran(NEW)


@pytest.mark.parametrize("by", ["the chat app alone", "the page first", "the chat app first"])
async def test_the_page_and_a_chat_app_answer_at_the_same_moment(kazma, by):
    """Answers to the waiting card and to an older one, at once."""
    async with kazma(OLD, NEW) as app:
        first, second = await app.asks("clean up", OLD), await app.asks("نظف هذا أيضا", NEW)
        answers = [app.press(first), app.press(second)]
        if by != "the chat app alone":
            answers = [app.approve(first), app.approve(second), *answers][::1 if by == "the page first" else -1]
        await asyncio.gather(*answers)
        assert app.ran == _ran(NEW), "not the calls of the card that waited, or not once"
        assert [hitl_gates.gate_for(gate).decision for gate in (first, second)] == ["", "approve"]


async def test_an_older_cards_press_leaves_the_answer_being_carried_out(kazma):
    """The waiting card was just approved, and its calls are about to run."""
    async with kazma(OLD, NEW) as app:
        first, second = await app.asks("clean up", OLD), await app.asks("نظف هذا أيضا", NEW)
        hitl_gates.claim_gate(second, "approve", "telegram:user")
        assert await app.approve(first) == 409 and app.ran == []
        assert hitl_gates.gate_for(second).state == "claimed", "the answer was ended before it was carried out"


async def test_a_workers_request_stays_open_when_its_chat_waits_at_another_card(kazma):
    """A swarm worker's request with this chat's id waits in the worker: its card stays."""
    async with kazma(NEW) as app:
        shown = await app.asks("احذف الملفين", NEW)
        hitl_gates.register_gate(hitl_gates.GateRow(gate_id="w1", thread_id=app.thread, tool="shell_exec", mechanism="swarm_bus"))
        assert await app.approve("w1") == 409 and app.ran == []
        assert [hitl_gates.gate_for(gate).state for gate in ("w1", shown)] == ["pending", "pending"]


@pytest.mark.parametrize("ends", ["approve", "deny"])
async def test_the_record_names_the_card_that_was_decided(kazma, ends):
    """An Approve, and the denial when nobody answers in time, while the chat's page holds an older card alone."""
    from kazma_ui.hitl_timeout import _auto_deny
    from kazma_ui.session_manager import get_session_manager
    async with kazma(OLD, NEW) as app:
        first, second = await app.asks("clean up", OLD), await app.asks("نظف هذا أيضا", NEW)
        session = get_session_manager().get("s-shown")
        session.messages = session.messages[:2]
        get_session_manager().put(session)
        if ends == "approve":
            assert await app.approve(second) == 200 and app.ran == _ran(NEW)
        else:
            await _auto_deny(app.graph, app.thread, 300.0)
            assert app.ran == []
        assert [hitl_gates.gate_for(gate).decision for gate in (first, second)] == ["", ends]


def _question(words: str) -> dict[str, Any]:
    """A card that asks about no tool: what a schedule means."""
    return {"type": "hitl_approval", "kind": "semantic_confirm",
            "items": [{"tool_call_id": "c1", "tool": "schedule_task", "question": words, "options": []}]}


@pytest.mark.parametrize("own_ids", [True, False], ids=["with LangGraph's ids", "without"])
@pytest.mark.parametrize("differ", ["the text", "the order", "the tool", "the text, kept as arguments", "the question"])
async def test_two_cards_are_told_apart_by_all_they_ask(monkeypatch, differ, own_ids):
    """Two questions of one chat are two cards, by anything that differs in
    what they ask, also while LangGraph gave them no id of their own. The same
    question met again, now with its id, is one card."""
    if differ == "the question":
        first, second = _question("Every day at nine?"), _question("كل يوم في التاسعة؟")
    else:
        first = await _card_of(monkeypatch, *_writes(NEW))
        same, last = _writes(NEW)
        calls = {"the order": [last, same], "the tool": [same, {**last, "name": "file_append"}]}
        second = await _card_of(monkeypatch, *calls.get(differ, _writes([NEW[0], OLD[1]])))
        if differ == "the text, kept as arguments":
            first, second = ({**card, "tools": [{"name": t["name"], "arguments": t["args"]} for t in card["tools"]]}
                             for card in (first, second))
    for payload, iid in ((first, "a" * 32), (second, "b" * 32)):
        await gate_pending_from_payload({**payload, "thread_id": "th-2", **({"interrupt_id": iid} if own_ids else {})})
    cards = await pending_items_from_registry()
    assert [card["items"] or card["tools"] for card in cards] == [
        first.get("items") or first["tools"], second.get("items") or second["tools"]]
    named = [await gate_names_interrupt("th-2", card["gate_id"], "b" * 32, second) for card in cards]
    assert named == [False, True], "an answer to the first card is taken for the second question"
    await gate_pending_from_payload({**second, "thread_id": "th-2", "interrupt_id": "b" * 32})
    assert [card["gate_id"] for card in await pending_items_from_registry()] == [cards[0]["gate_id"], "b" * 32]


@pytest.mark.parametrize("named", ["", "omar", "reem", "omar reem"])
async def test_one_persons_answer_leaves_another_persons_same_card_open(monkeypatch, named):
    """Two members of a shared chat are asked about the same calls: two cards,
    whichever of them LangGraph has named already."""
    card = await _card_of(monkeypatch, *_writes(NEW))
    for asker, iid in (("omar", "a" * 32), ("reem", "b" * 32)):
        await gate_pending_from_payload(
            {**card, "thread_id": "th-2", "asker": asker, **({"interrupt_id": iid} if asker in named else {})})
    cards = {item["asker"]: item["gate_id"] for item in await pending_items_from_registry()}
    assert sorted(cards) == ["omar", "reem"], "a person is not asked: their card is hidden by another's"
    for asker, other in (("reem", "omar"), ("omar", "reem")):
        hitl_gates.claim_gate(cards[asker], "approve", f"web:{asker}")
        assert hitl_gates.gate_for(cards[other]).actor in ("", f"web:{other}")
        assert asker == "omar" or hitl_gates.gate_for(cards[other]).state == "pending", "Omar's card closed, and Omar did not answer"


async def test_a_card_without_its_calls_is_known_by_langgraphs_id_alone(monkeypatch):
    """An older Kazma kept no hash of a card's calls. Its own question takes the answer, no other does."""
    hitl_gates.register_gate(hitl_gates.GateRow(gate_id="a" * 32, thread_id="th-2", tool="file_write"))
    waits = await _card_of(monkeypatch, *_writes(NEW))
    assert [await gate_names_interrupt("th-2", "a" * 32, live, waits) for live in ("a" * 32, "b" * 32, "")] == [True, False, False]


async def test_an_answer_whose_card_was_not_on_record_is_recorded_whole(monkeypatch):
    """Kazma stopped between asking and keeping the card. The answer makes the record: it says
    what was approved, and a second press on the card is known under either of its ids."""
    card = await _card_of(monkeypatch, *_writes(NEW))
    await gate_claimed("th-1", "a" * 32, "approve", "web:reem", payload=card)
    record = hitl_gates.gate_for("a" * 32)
    assert record.payload()["tools"] == card["tools"] and record.args() == card["args"], "it does not say what was approved"
    by_hash = hitl_gates.gate_for(hitl_gates.make_gate_id("th-1", card["tool"], hitl_gates.card_calls(card)))
    assert by_hash == record and record.state == "claimed", "the card's other id is unknown, so it is answered again"
