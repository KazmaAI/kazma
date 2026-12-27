"""A worker's model calls share the chat spending limits."""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import cost_breaker
from kazma_core.agent import resilient_chat as rc, turn_token_budget as budget
from kazma_core.agent.nonstop import FailoverConfig, NonStopConfig
from kazma_core.agent_runner import KazmaAgent
from kazma_core.llm_provider import LLMError, LLMResponse, ToolCall
from kazma_core.swarm import worker


def reply(text, index=0, cost=1.0, known=True):
    calls = [ToolCall(id=str(index), name="file_read", arguments={"path": str(index)})] if index else []
    return LLMResponse(content=text, tool_calls=calls, cost_usd=cost, cost_known=known, usage={"prompt_tokens": 2})


@pytest.fixture
def run(monkeypatch):
    provider = Mock(chat=AsyncMock())
    registry = Mock(generation=None, **{"get_client_by_provider.return_value": provider})
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", lambda *a, **kw: "")
    tools = SimpleNamespace(get_tool_definitions=lambda: [], execute=AsyncMock(return_value={"content": "ok"}))
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: tools)
    monkeypatch.setattr(rc, "_record", AsyncMock())
    monkeypatch.setattr(rc, "_clients", {})
    monkeypatch.setattr(rc, "_cooldowns", {})
    monkeypatch.setattr(worker, "worker_iteration_budget", lambda: 2)
    monkeypatch.setattr(cost_breaker, "_cost_breaker_enabled_setting", lambda: True)
    monkeypatch.delenv("KAZMA_DISABLE_COST_BREAKER", raising=False)
    monkeypatch.setattr(cost_breaker, "_runner_breaker", cost_breaker.CostCircuitBreaker(0, 60, 1))
    monkeypatch.setattr("kazma_core.agent.nonstop.get_nonstop_config", NonStopConfig)
    monkeypatch.setattr(budget, "daily_limit_check", lambda: {"over": False, "measured": False})
    return SimpleNamespace(reader=worker.InProcessWorker(name="reader", provider="fake"), chat=provider.chat, registry=registry)


class TestWorker:
    @pytest.mark.parametrize("state", ["done", "stopped", "failed", "waiting", "off", "error", "no turn"])
    def test_task_states(self, run, monkeypatch, state, caplog):
        ledger = SimpleNamespace(task_id="id", task_state="running" if state == "no turn" else state, waits_for_information=state == "waiting",
                                 spend={}, budget={"max_cost_usd": 1})
        store = Mock(**{"active_for.return_value": ledger})
        store.active_for.side_effect = OSError("private") if state == "error" else None
        monkeypatch.setattr("kazma_core.agent.task_ledger._store", store)
        monkeypatch.setattr("kazma_core.agent.task_ledger._store_pinned", True)
        monkeypatch.setattr("kazma_core.agent.task_runtime_config.task_runtime_enabled", lambda: state != "off")
        monkeypatch.setattr("kazma_core.agent.task_liveness._drives", {"a": int(state != "no turn")})
        monkeypatch.setitem(worker._task_costs, "a", ("id", 5))
        check = worker._Spending("read", SimpleNamespace(metadata={"source_thread_id": "a"}))
        for _ in range(2):
            check._check()
            check.count(1)
        assert cost_breaker.worker_breaker().current_cost == 2
        assert ("a" in worker._task_costs) is (state in ("waiting", "error", "no turn"))  # it may go on
        assert state != "error" or (caplog.text.count("task cost") == 1 and "private" not in caplog.text)

    def test_unattended(self, run, monkeypatch):
        assert KazmaAgent().cost_breaker is cost_breaker.worker_breaker()
        monkeypatch.setattr(cost_breaker, "_runner_breaker", None)
        assert (b := cost_breaker.worker_breaker()) is cost_breaker.worker_breaker()
        b.max_cost, b.hard_max_cost, b.silence_window_seconds = 1, 5, 0
        b.record_cost(2)
        b.record_user_interaction()
        worker._Spending("read", "")._check()
        assert b.should_halt() and not b.worker_should_halt()
        b.reset()
        b.record_cost(1)
        assert b.worker_should_halt()

    async def test_daily_stops_final_synthesis(self, run, monkeypatch):
        run.chat.side_effect = [reply("one", 1), reply("two", 2), reply("too late")]
        loop = threading.get_ident()
        def daily():
            assert threading.get_ident() != loop
            return {"over": rc._record.await_count >= 2, "spent": 2, "limit": 2}
        monkeypatch.setattr(budget, "daily_limit_check", daily)
        prior = worker.DeadlineFindings(asyncio.current_task(), tokens=2, cost=1)
        monkeypatch.setattr(worker, "deadline_findings", Mock(get=lambda: prior))
        result = await run.reader.dispatch("Read the report")
        assert result["cost"] == 2 and result["tokens_used"] == 4
        assert run.chat.await_count == rc._record.await_count == 2
        assert result["retryable"] is False and result.get("retry_safe", True)
        assert "one\n\ntwo" in result["output"] and "today" in result["output"].lower()

    @pytest.mark.parametrize("hard", [True, False])
    async def test_shared_breaker_keeps_findings_and_stays_halted(self, run, hard, monkeypatch):
        breaker = cost_breaker.worker_breaker()
        breaker.max_cost, breaker.hard_max_cost = 1, 1 if hard else 5
        breaker.silence_window_seconds = 60 if hard else 0
        before = breaker.last_user_interaction
        run.chat.side_effect = [reply("notes", 1), reply("too late")]
        result = await run.reader.dispatch("اقرأ التقرير")
        assert "حد الإنفاق" in result["output"] and "notes" in result["output"]
        assert result["retryable"] is False and result.get("retry_safe", True)
        foreign = worker.DeadlineFindings(Mock(), texts={"private": None})
        monkeypatch.setattr(worker, "deadline_findings", Mock(get=lambda: foreign))
        again = await run.reader.dispatch("Read the report")
        assert "private" not in again["output"] and "spending limit" in again["output"]
        assert "$1.00" in again["output"] and "new message" in again["output"] and "Settings" not in again["output"]
        assert breaker.is_halted and breaker.last_user_interaction == before
        assert breaker.current_cost == 1 and run.chat.await_count == 1

    @pytest.mark.parametrize("stop_at", [2, 4, 5, 6])
    async def test_attempts_and_backups(self, run, monkeypatch, stop_at):
        backups = ["test-backup-a", "test-backup-b"]
        config = NonStopConfig(failover=FailoverConfig(enabled=True, chain=backups))
        monkeypatch.setattr("kazma_core.agent.nonstop.get_nonstop_config", lambda: config)
        monkeypatch.setattr(rc.asyncio, "sleep", AsyncMock())
        monkeypatch.setattr("kazma_core.observability.model_fallback.report_failover", Mock())
        run.chat.side_effect = [LLMError("busy", transient=True) for _ in range(3)]
        first = Mock(chat=AsyncMock(side_effect=ConnectionError()))
        second = Mock(chat=AsyncMock(return_value=reply("answer")))
        run.registry.get_client.side_effect = dict(zip(backups, [first, second], strict=True)).__getitem__
        monkeypatch.setattr(budget, "daily_limit_check", Mock(side_effect=[{}] * (stop_at - 1) + [{"over": True}]))
        result = await run.reader.dispatch("اقرأ التقرير")
        assert run.chat.await_count + first.chat.await_count + second.chat.await_count == stop_at - 1
        assert set(rc._cooldowns) == set(backups[:int(stop_at > 4)])
        if stop_at <= 5:
            assert "اليوم" in result["output"] and result["retryable"] is False and result.get("retry_safe", True)
            rc._record.assert_not_awaited()
        else:
            assert result["output"] == "answer" and cost_breaker.worker_breaker().current_cost == 1
            rc._record.assert_awaited_once()

    async def test_disabled_and_unmeasured(self, run, monkeypatch):
        run.chat.side_effect = [reply("free", 1, 0), reply("unknown", 2, 0, False), reply("answer", cost=2)]
        result = await run.reader.dispatch("Read the report")
        assert result["output"] == "answer" and cost_breaker.worker_breaker().current_cost == result["cost"] == 2
        assert [call.kwargs["priced"] for call in rc._record.await_args_list] == [True, False, True]

    async def test_a_chat_tasks_own_cost_limit_comes_first(self, run, monkeypatch, tmp_path):
        from kazma_core.agent import task_ledger
        store = task_ledger.TaskLedgerStore(tmp_path / "tasks.db")
        monkeypatch.setattr(task_ledger, "_store", store)
        monkeypatch.setattr(task_ledger, "_store_pinned", True)
        ledger = store.get_or_create("chat-1")
        ledger.objective, ledger.task_id, ledger.task_state = "Read", "t", "running"
        ledger.spend, ledger.budget = {"cost_usd": 27}, {"max_cost_usd": 30}
        assert store.save(ledger) and store.active_for("chat-1").task_id == "t"
        breaker = cost_breaker.worker_breaker()
        breaker.max_cost = 1
        monkeypatch.setattr("kazma_core.agent.task_liveness._drives", {"chat-1": 1})
        context = SimpleNamespace(metadata={"source_thread_id": "chat-1"})
        run.chat.side_effect = [reply("one", 1, 2), reply("two", 2, 2), reply("too late")]
        result = await run.reader.dispatch("Read the report", context)
        assert run.chat.await_count == 2 and breaker.current_cost == 0
        assert "new task" in result["output"] and "$30.00" in result["output"] and "one\n\ntwo" in result["output"]
        again = await run.reader.dispatch("اقرأ التقرير", context)
        assert "حد تكلفتها" in again["output"] and again["cost"] == 0
        monkeypatch.setattr("kazma_core.agent.task_liveness._drives", {})
        ledger.task_state = "waiting"  # its turn ended with a question: the same task goes on
        assert store.save(ledger) and (await run.reader.dispatch("Read", context))["cost"] == 0
        ledger.complete()  # no task runs: the breaker counts again
        store.save(ledger)
        run.chat.side_effect = [reply("answer", cost=2)]
        assert (await run.reader.dispatch("Read", context))["output"] == "answer" and breaker.current_cost == 2

    @pytest.mark.parametrize("start", ["reader", "source"])
    async def test_stop_outcome(self, run, monkeypatch, start):
        from kazma_core.swarm import SwarmConfig, SwarmTask, patterns, reliability
        from kazma_core.swarm.engine import SwarmEngine
        engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
        engine._workers["reader"] = run.reader
        monkeypatch.setattr(budget, "daily_limit_check", lambda: {"over": True})
        monkeypatch.setattr(reliability.CircuitBreaker, "record_failure", failure := Mock())
        engine._workers["source"] = source = worker.InProcessWorker(name="source")
        source.dispatch = AsyncMock(side_effect=worker.HandoffRequest("reader", "Read"))
        task = SwarmTask(prompt="Read", workers=[start], fallback_chain=["backup"])
        result = await engine.dispatch(task)
        si = Mock(analyze=AsyncMock(return_value={}))
        monkeypatch.setattr("kazma_core.skills.self_improvement.self_improvement_enabled", lambda: True)
        monkeypatch.setattr("kazma_core.skills.self_improvement.get_self_improvement", lambda: si)
        failure.assert_not_called()
        await patterns._learn_from_workers(task, result.worker_results, "failed", space=None)
        si.analyze.assert_not_awaited()
        last = result.worker_results[-1]
        assert last.worker == "reader" and last.retry_safe and last.status == "partial"

    @pytest.mark.parametrize("door", "dispatch broadcast retry approve swarm run_skill automatic manual".split())
    async def test_person(self, run, monkeypatch, door):
        from kazma_ui import ide_api
        from kazma_ui.swarm_panel import routes_tasks as routes, task_actions as actions
        from kazma_core.runs import runbooks
        from kazma_core.runs.adapters.swarm import ADAPTER
        from kazma_core.swarm.task import TaskResult
        b = cost_breaker.worker_breaker()
        b.max_cost = b.current_cost = 1
        assert b.worker_should_halt()
        router = ide_api.create_ide_router()
        dispatch = (lambda task: run.reader.dispatch("Read")) if door == "automatic" else AsyncMock(return_value=TaskResult("t", "success"))
        engine = Mock(worker_names=["reader"], dispatch=dispatch,
                      retry_task=AsyncMock(return_value=Mock(id="t")), approve_checkpoint=AsyncMock(return_value=None))
        svc = Mock(**{"resolve_engine.return_value": engine})
        monkeypatch.setattr(routes, "get_swarm_service", lambda: svc)
        monkeypatch.setattr(routes, "_hand_over_result", AsyncMock())
        monkeypatch.setattr("kazma_core.ide.get_ide_service", lambda: Mock(send_to_swarm=AsyncMock(), send_skill_to_swarm=AsyncMock()))
        monkeypatch.setattr("kazma_ui.auth.admin_decision", lambda _: "ok")
        monkeypatch.setattr(actions, "task_refusal", Mock(return_value=None))
        for attr in ("_dispatch", "_resolve_engine"):
            monkeypatch.setattr(actions, attr, None)
        routes.register_tasks_routes(router, None)
        call = {r.name: r.endpoint for r in router.routes}
        if door == "manual":
            await ADAPTER.act("t", "retry", actor="owner")
        elif door == "automatic":
            monkeypatch.setattr(runbooks, "enabled", lambda: {"swarm_task.failed": True})
            monkeypatch.setattr("kazma_core.runs.incidents._store", Mock())
            monkeypatch.setattr("kazma_core.runs.decide.decide", lambda i, a, actor, platform: ADAPTER.act(i, a, actor=actor))
            assert await runbooks.apply({"id": "t", "condition": "failed"}, Mock(kind="swarm_task", space="", actions=["retry"]))
        elif door in ("retry", "approve"):
            await call["swarm_retry_task" if door == "retry" else "swarm_approve_checkpoint"]("t", Mock(query_params={}))
        elif door in ("dispatch", "broadcast"):
            await call["swarm_dispatch"](dict(task="Read", workers=["reader"], pattern=door))
        else:
            await call[door](dict(instruction="Read", skill="read", path="a"))
        if door in ("manual", "automatic", "retry"):
            result = await svc.register_task_handle.call_args.args[1]
            assert door != "automatic" or (result["status"] == "partial" and not run.chat.await_count)
        assert b.is_halted == (door == "automatic")
