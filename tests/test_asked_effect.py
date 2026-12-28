"""A reply belongs to the receipt whose question reached the person."""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from langgraph.types import Command

from kazma_core.agent import effect_journal as journal
from kazma_core.agent import task_parking as parking
from kazma_core.agent import task_runtime_config
from kazma_core.agent.graph_builder import build_supervisor_graph
from kazma_core.agent.task_driver import SurfaceProfile, drive_turn
from kazma_core.agent.turn import extract_assistant_text
from tests import test_long_runs_stage3c_approvals_parking as mouths
from tests import test_repeat_card_settles as cards
from tests.test_outside_actions_run_once import start_pass  # noqa: F401
from tests.test_repeat_card_asks_for_the_same_work import plan  # noqa: F401


@pytest.mark.parametrize("ar", [False, True])
class TestAsked:
    setup_plan = cards.TestRestart.setup_plan

    @pytest.fixture(autouse=True)
    def graph(self, setup_plan, monkeypatch, ar):
        monkeypatch.setattr(task_runtime_config, "cached_task_runtime_enabled", lambda: True)
        self.done = "تم" if ar else "done"
        self.weather = "كيف الطقس في الكويت؟" if ar else "What is the weather in Kuwait?"
        self.reply = "صحو." if ar else "Sunny."
        self.model = mouths._QuietLLM()
        self.model.chat = AsyncMock(return_value=mouths._Reply(self.reply))
        self.agent = build_supervisor_graph(
            llm=self.model, system_prompt="sys", tool_definitions=[], tool_executor=None,
            cost_breaker=mouths._OpenBreaker(), authority=mouths._QuietAuthority(),
            tracer=mouths._QuietTracer(), task_runtime_on=True,
        )
        led = self.current()
        led.goal = "أرسل البريد" if ar else "Send mail"
        assert self.store.save(led)

    def current(self):
        return self.store.active_for("t") or self.store.history("t", limit=1)[0]

    async def open_calls(self, tools=("email_send", "git_push", "deploy")):
        minute = (int(time.time()) // 60 + 1) * 60
        with patch.object(journal, "time", Mock(wraps=time)) as clock:
            for i, tool in enumerate(tools):
                clock.time.return_value = minute + 5 - i
                self.j.begin(str(i), str(i), "t", tool, fence=journal.Fence("a", "b", step=f"s{i+1}"))
        led = await self.restart()
        assert led.waiting_on["ref"] == "0"
        return parking.notify_origin.await_args.args[1]

    async def turn(self, text, uid, **kw):
        out = await self.agent.ainvoke(dict(thread_id="t", turn_uid=uid, iteration=0, max_iterations=6,
                                           messages=[{"role": "user", "content": text}], **kw))
        final = extract_assistant_text(out)
        assert final and out["messages"][-1]["content"] == final
        q = parking._format_effect_uncertain_question(self.current(), tool_name=self.current().waiting_on.get("tool", ""))
        assert sum(str(m.get("content")).count(q) for m in out["messages"]) == final.count(q)
        return final

    async def test_cut(self, ar):
        await self.open_calls()
        assert self.j.record_answer("t", "", ["0"], "call", "skip", "owner")
        await mouths._drive_supervisor("t", "continue", "before")
        assert (await self.restart()).waiting_on["ref"] == "1"
        said = await self.turn(self.done, "after")
        assert self.current().waiting_on.get("ref") == "1", "unseen push was answered"
        assert "git_push" in said and self.current().steps[1].status == "pending"
        assert "deploy" in await self.turn(self.done, "later")

    @pytest.mark.parametrize("summary", [False, True])
    async def test_mail_card(self, ar, summary, monkeypatch):
        self.j.begin("1", "p", "t", "git_push")
        executor = SimpleNamespace(execute=AsyncMock(side_effect=[TimeoutError(), {"content": "sent"}]))
        await cards._cut(executor, cards._turn("one"), "a", cards._EMAIL)
        cards._restart(monkeypatch)
        assert (await self.restart()).waiting_on["tool"] == "email_send"
        words = "أرسل البريد مرة أخرى" if ar else "please send that mail again"
        state, call = cards._turn("two", said=words), cards._call("b", "email_send")
        card = journal.repeat_of(state, call, cards._EMAIL)
        assert journal.record_card_answer(state, call, card.receipts, "again")
        assert await journal.execute_effect(executor, state, call, cards._EMAIL) == {"content": "sent"}
        if summary:
            self.model.chat.side_effect = [mouths._Reply("draft"), mouths._Reply(self.reply)]
        said = await self.turn(words, "two", force_synthesis=summary)
        self.model.chat.side_effect = None
        assert said.startswith(self.reply + "\n\n") and "git_push" in said
        assert self.current().waiting_on["asked"] == "1"
        await self.turn(self.done, "three")
        assert self.current().counters["effect_answers"] == ["1"]

    async def test_tail(self, ar):
        await self.open_calls()
        assert self.j.record_answer("t", "", ["1"], "call", "skip", "owner")
        assert "deploy" in await self.turn(self.done, "two")
        assert self.current().waiting_on["asked"] == "2"
        assert self.current().steps[1].status == "pending"
        self.model.chat.assert_not_awaited()

    async def test_tail_saved_first(self, ar):
        await self.open_calls()
        assert self.j.record_answer("t", "", ["1"], "call", "skip", "owner")
        assert await self.turn(self.weather, "two") == self.reply
        assert [r["ref"] for r in self.current().waiting_on["remaining"]] == ["2"]
        assert "deploy" in await self.turn(self.done, "three")

    async def test_system_note(self, ar):
        from kazma_core.agent.graph_respond import respond_node
        from kazma_core.agent.task_check import task_check_node

        await self.open_calls()
        turn = await mouths._drive_supervisor("t", self.done, "two")
        turn["messages"].append({"role": "system", "content": "note"})
        state = dict(turn, thread_id="t", turn_uid="two")
        checked = await task_check_node(state)
        assert "git_push" in checked["messages"][-1]["content"]
        final = await respond_node({**state, **checked}, self.model)
        assert extract_assistant_text(final) == checked["messages"][-1]["content"]
        self.model.chat.assert_not_awaited()

    async def test_equal(self, ar):
        questions = [await self.open_calls(["email_send"] * 3)]
        for i in (2, 3):
            said = await self.turn(self.done, str(i))
            assert (f"{i} من 3" if ar else f"{i} of 3") in said
            questions.append(said)
        assert len(set(questions)) == 3
        await self.turn(self.done, "four")
        assert self.current().counters["effect_answers"] == ["0", "1", "2"]

    async def test_save(self, ar, monkeypatch):
        q = await self.open_calls()
        assert self.j.record_answer("t", "", ["0"], "call", "skip", "owner")
        with monkeypatch.context() as patch:
            patch.setattr(type(self.store), "save", lambda *a, **kw: False)
            said = await self.turn(self.done, "two")
        assert q not in said and "git_push" not in said
        assert self.current().steps[0].status == "running"
        assert self.current().waiting_on["ref"] == "0"

    @pytest.mark.parametrize("yes", [True, False])
    async def test_approval(self, ar, yes):
        await self.open_calls()
        wait = self.current().waiting_on
        card = {"__interrupt__": [{"interrupt_id": "other", "tool": "shell_exec"}]}
        graph = SimpleNamespace(ainvoke=AsyncMock(side_effect=[card, {}]))
        for data in ({"messages": []}, Command(resume={"approved": yes})):
            result = await drive_turn(graph=graph, thread_id="t", graph_input=data,
                                      config={"configurable": {"thread_id": "t"}},
                                      surface=SurfaceProfile(name="web", streams=False),
                                      enforce_budget=False, wrap_workspace=False)
            assert result.parked == isinstance(data, dict)
        assert self.current().waiting_on == wait
        assert await self.turn(self.weather, "two") == self.reply
        assert "git_push" in await self.turn(self.done, "three")

    async def test_weather(self, ar):
        await self.open_calls()
        assert await self.turn(self.weather, "two") == self.reply
        assert self.current().waiting_on["asked"] == "0"

    @pytest.mark.parametrize("old", [True, False])
    async def test_legacy(self, ar, old):
        await self.open_calls(["email_send"] * 2)
        led = self.current()
        led.waiting_on.pop("asked", None)
        if old:
            led.waiting_on = {"kind": "effect_uncertain", "tool": "email_send", "ref": "email_send"}
        assert self.store.save(led)
        said = await self.turn(self.done, "two")
        if old:
            assert self.current().steps[0].status == "running" and not self.current().counters["effect_answers"]
        else:
            assert "email_send" in said and self.current().waiting_on["asked"] == "1"

    async def test_restart_asker(self, ar, monkeypatch):
        from kazma_ui import hitl_answerers

        bound = ContextVar("bound", default=False)

        @contextmanager
        def bind(whose):
            token = bound.set(True)
            try:
                yield
            finally:
                bound.reset(token)

        def sent(*args):
            return bound.get()

        monkeypatch.setattr(hitl_answerers, "as_the_asker", bind)
        parking.notify_origin.side_effect = sent
        await self.open_calls()
        assert self.current().waiting_on["asked"] == "0"

    async def test_undelivered_restart(self, ar):
        parking.notify_origin.return_value = False
        await self.open_calls()
        assert "email_send" in await self.turn(self.done, "two")
        assert self.current().steps[0].status == "running"
        assert self.current().waiting_on["asked"] == "0"
