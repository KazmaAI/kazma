"""A reply belongs to the receipt whose question reached the person."""
from __future__ import annotations

import time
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
        self.model = SimpleNamespace(chat=AsyncMock(return_value=mouths._Reply(self.reply)))
        self.executor = SimpleNamespace(execute=AsyncMock(return_value={"content": "missing", "is_error": True}))
        self.agent = build_supervisor_graph(
            llm=self.model, system_prompt="sys", tool_definitions=[], tool_executor=self.executor,
            cost_breaker=mouths._OpenBreaker(), authority=mouths._QuietAuthority(),
            tracer=Mock(), task_runtime_on=True,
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
        assert (await self.restart()).waiting_on["ref"] == "0"
        return parking.notify_origin.await_args.args[1]

    async def turn(self, text, uid, **kw):
        out = await self.agent.ainvoke(dict(thread_id="t", turn_uid=uid, iteration=0, max_iterations=6,
                                           messages=kw.pop("history", []) + [{"role": "user", "content": text}], **kw))
        final = extract_assistant_text(out)
        assert final and out["messages"][-1]["content"] == final
        q = cards.question(self.current(), tool_name=self.current().waiting_on.get("tool", ""))
        assert sum(str(m.get("content")).count(q) for m in out["messages"]) == final.count(q)
        return final

    async def test_tool_summary(self, ar):
        parking.notify_origin.return_value = False
        q = await self.open_calls()
        self.reply = "لم أجد الملف." if ar else "I could not find the file."
        calls = [mouths._Reply("") for _ in range(3)]
        for i, reply in enumerate(calls):
            reply.tool_calls = [SimpleNamespace(id=str(i), name="read_file", arguments={"path": f"notes{i}.txt"})]
        self.model.chat.side_effect = [*calls, mouths._Reply(self.reply)]
        said = await self.turn("notes.txt?", "two")
        assert self.executor.execute.await_count == 3
        assert said == self.reply + "\n\n" + q

    @pytest.mark.parametrize("case", ["limit", "junk", "plan", "mark"])
    async def test_draft(self, ar, case, monkeypatch):
        parking.notify_origin.return_value = False
        await self.open_calls()
        if case == "mark":
            monkeypatch.setattr(type(self.store), "save", lambda *a, **kw: False)
        draft = {"junk": "<tool_call>", "plan": "```plan\n- Inspect\n```"}.get(case, self.reply)
        messages = [{"role": "assistant", "content": draft}]
        state = dict(thread_id="t", messages=messages, max_iterations=1 if case == "limit" else 6)
        result = await cards.task_check_node(state)
        assert result["messages"] == messages and self.current().waiting_on["asked"] is None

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
        self.executor.execute.side_effect = [TimeoutError(), {"content": "sent"}]
        await cards._cut(self.executor, cards._turn("one"), "a", cards._EMAIL)
        cards._restart(monkeypatch)
        assert (await self.restart()).waiting_on["tool"] == "email_send"
        words = "أرسل البريد مرة أخرى" if ar else "please send that mail again"
        state, call = cards._turn("two", said=words), cards._call("b", "email_send")
        card = journal.repeat_of(state, call, cards._EMAIL)
        assert journal.record_card_answer(state, call, card.receipts, "again")
        assert await journal.execute_effect(self.executor, state, call, cards._EMAIL) == {"content": "sent"}
        self.model.chat.side_effect = [mouths._Reply("draft"), mouths._Reply(self.reply)] if summary else None
        said = await self.turn(words, "two", force_synthesis=summary)
        self.model.chat.side_effect = None
        assert said.startswith(self.reply + "\n\n") and "git_push" in said
        assert self.current().waiting_on["asked"] == "1"
        await self.turn(self.done, "three")
        assert self.current().counters["effect_answers"] == ["1"]

    @pytest.mark.parametrize("case", ["direct", "weather", "plan"])
    async def test_tail(self, ar, case):
        await self.open_calls()
        assert self.j.record_answer("t", "", ["1"], "call", "skip", "owner")
        if case == "weather":
            assert await self.turn(self.weather, "two") == self.reply
            assert [r["ref"] for r in self.current().waiting_on["remaining"]] == ["2"]
            self.model.chat.reset_mock()
        history = [{"role": "assistant", "content": "```plan\n- Inspect\n```"}] if case == "plan" else []
        assert "deploy" in await self.turn(self.done, "three", history=history)
        assert self.current().waiting_on["asked"] == "2" and self.current().steps[1].status == "pending"
        self.model.chat.assert_not_awaited()

    async def test_system_note(self, ar):
        from kazma_core.agent.graph_respond import respond_node

        await self.open_calls()
        turn = await mouths._drive_supervisor("t", self.done, "two")
        turn["messages"].append({"role": "system", "content": "note"})
        state = dict(turn, thread_id="t", turn_uid="two")
        checked = await cards.task_check_node(state)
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

    @pytest.mark.parametrize("card", [True, False, "tail"])
    async def test_save(self, ar, card):
        q = await self.open_calls()
        if card:
            assert self.j.record_answer("t", "", ["1" if card == "tail" else "0"], "call", "skip", "owner")
        with patch.object(type(self.store), "save", return_value=False) as refused:
            said = await self.turn(self.done, "two", history=[{"role": "assistant", "content": "old"}])
        original = self.current().waiting_on
        assert sum(call.args[0].waiting_on != original for call in refused.call_args_list) == 1
        assert said == (self.reply if card else q) and (not card or (q not in said and "git_push" not in said))
        assert self.current().steps[0].status == "running"
        assert self.current().waiting_on["ref"] == "0"

    @pytest.mark.parametrize("yes", [True, False])
    @pytest.mark.parametrize("cut", [True, False])
    async def test_approval(self, ar, yes, cut):
        await self.open_calls(["email_send"] if cut else ["email_send", "git_push", "deploy"])
        wait = self.current().waiting_on
        card = {"__interrupt__": [{"interrupt_id": "other", "tool": "shell_exec"}]}
        graph = SimpleNamespace(ainvoke=AsyncMock(side_effect=[card, {"__interrupt__": [{"gate_id": "b"}]}, {}]))
        for data in ({"messages": []}, Command(resume={"approved": yes}), Command(resume={"approved": True})):
            result = await drive_turn(graph=graph, thread_id="t", graph_input=data,
                                      config={"configurable": {"thread_id": "t"}},
                                      surface=SurfaceProfile(name="web", streams=False),
                                      enforce_budget=False, wrap_workspace=False)
            assert result.parked == (graph.ainvoke.await_count < 3)
            assert not self.current().spend["running_since"]
        assert self.current().waiting_on == wait
        if cut:
            self.j.begin("cmd", "hash", "t", "shell_exec")
            await self.restart()
            assert len((await self.restart()).waiting_on["remaining"]) == 1
            said = await self.turn(self.done, "three")
            assert "shell_exec" in said and ("2 من 2" if ar else "2 of 2") in said
            return
        assert await self.turn(self.weather, "two") == self.reply
        assert "git_push" in await self.turn(self.done, "three")

    @pytest.mark.parametrize("case", ["weather", "asker", "repeat", "stop", "race", "miss"])
    async def test_wait(self, ar, case, monkeypatch):
        from kazma_ui import hitl_answerers

        monkeypatch.setattr(hitl_answerers, "as_the_asker", lambda _: patch.object(self, "bound", True, create=True))
        parking.notify_origin.side_effect = lambda *_: case != "miss" and getattr(self, "bound", False)
        await self.open_calls()
        stale = self.current()
        if case == "miss":
            assert "email_send" in await self.turn(self.done, "two")
            assert self.current().steps[0].status == "running"
        assert self.current().waiting_on["asked"] == "0"
        if case == "race":
            assert "git_push" in await self.turn(self.done, "mail")
            monkeypatch.setattr(self.store, "list_runtime_tasks", lambda **kw: [stale])
            self.j.begin("cmd", "h", "t", "shell_exec")
            assert (await self.restart()).waiting_on["asked"] == "1"
        if case == "weather":
            assert await self.turn(self.weather, "two") == self.reply
            assert self.current().waiting_on["asked"] == "0"
        if case == "repeat":
            for gate in ("a", "b"):
                assert parking.park_task_for_approval("t", gate)[0]
            assert parking.resume_parked_task("t") and self.current().waiting_on["asked"] == "0"
        if case == "stop":
            from kazma_ui.i18n import t

            def stop(db, row):
                assert db.set_stopped("t", "stop", stop_gen=row.stop_gen)
                return False

            monkeypatch.setattr(type(self.store), "save", stop)
            assert await self.turn(self.done, "stop") == t("task.answer_stopped", "ar" if ar else "en")

    @pytest.mark.parametrize("case", ["old", "queue", "unique", "many", "positions", "last"])
    async def test_legacy(self, ar, case):
        await self.open_calls(["email_send", "git_push" if case == "unique" else "email_send"])
        wait = (led := self.current()).waiting_on
        del wait["asked"], wait["total"], wait["remaining"][0]["position"]
        if case == "last":
            wait.update(another_at=time.time(), remaining=[])
        if case in ("old", "unique", "many"):
            led.waiting_on = dict(kind="effect_uncertain", tool="email_send", ref="email_send")
        assert self.store.save(led)
        if case not in ("old", "queue"):
            self.j.begin("cmd", "h", "t", "shell_exec")
            await self.restart()
            assert len((await self.restart()).waiting_on.get("remaining", [])) == (0 if case == "many" else 2)
        said = await self.turn(self.done, "two")
        if case in ("old", "many"):
            assert self.current().steps[0].status == "running" and not self.current().counters["effect_answers"]
        else:
            assert self.current().steps[0].status == "done" and self.current().waiting_on["asked"] == "1"
            assert ("git_push" if case == "unique" else "email_send") in said
            n = 3 if case == "last" else 2
            assert case == "queue" or (f"{n} من {n+1}" if ar else f"{n} of {n+1}") in said
