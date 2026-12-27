"""A worker's model calls share the chat spending limits."""
from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import cost_breaker
from kazma_core.agent import resilient_chat as rc
from kazma_core.agent import turn_token_budget as budget
from kazma_core.agent.nonstop import FailoverConfig, NonStopConfig
from kazma_core.llm_provider import LLMError, LLMResponse, ToolCall
from kazma_core.swarm import worker


def reply(text, index=0, cost=1.0):
    calls = [ToolCall(id=str(index), name="file_read", arguments={"path": str(index)})] if index else []
    return LLMResponse(content=text, tool_calls=calls, cost_usd=cost, usage={"prompt_tokens": 2})


@pytest.fixture
def run(monkeypatch):
    provider = Mock(chat=AsyncMock())
    registry = Mock(generation=None)
    registry.get_client_by_provider.return_value = provider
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
    monkeypatch.setattr(cost_breaker, "_runner_breaker", None)
    cost_breaker.register_runner_breaker(cost_breaker.CostCircuitBreaker(
        max_cost=0, hard_max_cost=1, silence_window_seconds=60,
    ))
    monkeypatch.setattr("kazma_core.agent.nonstop.get_nonstop_config", NonStopConfig)
    monkeypatch.setattr(budget, "daily_limit_check", lambda: {"over": False})
    return worker.InProcessWorker(name="reader", provider="fake"), provider, registry


@pytest.mark.asyncio
async def test_daily_stops_final_synthesis(run, monkeypatch):
    reader, provider, _ = run
    provider.chat.side_effect = [reply("one", 1), reply("two", 2), reply("too late")]
    loop = threading.get_ident()

    def daily():
        assert threading.get_ident() != loop
        return {"over": rc._record.await_count >= 2, "spent": 2, "limit": 2}

    monkeypatch.setattr(budget, "daily_limit_check", daily)
    result = await reader.dispatch("Read the report")
    assert provider.chat.await_count == 2
    assert rc._record.await_count == 2
    assert result["retry_safe"] is False
    assert "one\n\ntwo" in result["output"]
    assert "today" in result["output"].lower()
    assert result["cost"] == 2 and result["tokens_used"] == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("hard", [True, False])
async def test_shared_breaker_keeps_findings_and_stays_halted(run, hard):
    reader, provider, _ = run
    breaker = cost_breaker.worker_breaker()
    breaker.max_cost = 1
    if not hard:
        breaker.hard_max_cost = 5
        breaker.last_user_interaction = 0
    before = breaker.last_user_interaction
    provider.chat.side_effect = [reply("notes", 1), reply("too late")]
    result = await reader.dispatch("اقرأ التقرير")
    assert "حد الإنفاق" in result["output"] and "notes" in result["output"]
    assert result["retry_safe"] is False
    again = await reader.dispatch("Read the report")
    assert "spending limit" in again["output"]
    assert breaker.is_halted and breaker.last_user_interaction == before
    assert breaker.current_cost == 1 and provider.chat.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_at", [2, 4, 5, 6])
async def test_attempts_and_backups(run, monkeypatch, stop_at):
    reader, provider, registry = run
    backups = ["test-backup-a", "test-backup-b"]
    config = NonStopConfig(failover=FailoverConfig(enabled=True, chain=backups))
    monkeypatch.setattr("kazma_core.agent.nonstop.get_nonstop_config", lambda: config)
    monkeypatch.setattr(rc.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr("kazma_core.observability.model_fallback.report_failover", Mock())
    provider.chat.side_effect = [LLMError("busy", transient=True) for _ in range(3)]
    first = Mock(chat=AsyncMock(side_effect=ConnectionError()))
    second = Mock(chat=AsyncMock(return_value=reply("answer")))
    registry.get_client.side_effect = dict(zip(backups, [first, second], strict=True)).__getitem__
    checks = Mock(side_effect=[{"over": False}] * (stop_at - 1) + [{"over": True, "spent": 1, "limit": 1}])
    monkeypatch.setattr(budget, "daily_limit_check", checks)
    result = await reader.dispatch("اقرأ التقرير")
    assert provider.chat.await_count + first.chat.await_count + second.chat.await_count == stop_at - 1
    assert backups[1] not in rc._cooldowns
    if stop_at <= 4:
        assert not rc._cooldowns
    if stop_at <= 5:
        assert "اليوم" in result["output"] and result["retry_safe"] is False
        rc._record.assert_not_awaited()
    else:
        assert result["output"] == "answer"
        assert cost_breaker.worker_breaker().current_cost == 1
        rc._record.assert_awaited_once()


@pytest.mark.asyncio
async def test_disabled_and_unmeasured(run, monkeypatch):
    reader, provider, _ = run
    provider.provider_name = "fake"
    monkeypatch.setattr(budget, "daily_limit_check", lambda: {"over": False, "measured": False})
    unknown = reply("unknown", 2, 0)
    unknown.cost_known = False
    provider.chat.side_effect = [reply("free", 1, 0), unknown, reply("answer", cost=2)]
    result = await reader.dispatch("Read the report")
    assert result["output"] == "answer"
    assert cost_breaker.worker_breaker().current_cost == result["cost"] == 2
    assert [call.kwargs["priced"] for call in rc._record.await_args_list] == [True, False, True]


@pytest.mark.asyncio
async def test_a_chat_tasks_own_cost_limit_comes_first(run, monkeypatch, tmp_path):
    """The breaker leaves such a task's calls out in the chat: its workers' too."""
    reader, provider, _ = run
    from kazma_core.agent import task_ledger

    for name in ("_store", "_store_pinned", "_store_named"):
        monkeypatch.setattr(task_ledger, name, getattr(task_ledger, name))  # put back after this test
    store = task_ledger.reset_ledger_store(tmp_path / "tasks.db")
    ledger = store.get_or_create("chat-1")
    ledger.objective, ledger.task_id, ledger.task_state = "Read", "t", "running"
    ledger.spend, ledger.budget = {"cost_usd": 27}, {"max_cost_usd": 30}
    assert store.save(ledger) and store.active_for("chat-1").task_id == "t"
    breaker = cost_breaker.worker_breaker()
    breaker.max_cost = 1
    context = SimpleNamespace(metadata={"source_thread_id": "chat-1"})
    provider.chat.side_effect = [reply("one", 1, 2), reply("two", 2, 2), reply("too late")]
    result = await reader.dispatch("Read the report", context)
    assert provider.chat.await_count == 2 and breaker.current_cost == 0
    assert "$30.00" in result["output"] and "one\n\ntwo" in result["output"]
    ledger.complete()  # no task runs: the breaker counts again
    store.save(ledger)
    provider.chat.side_effect = [reply("answer", cost=2)]
    assert (await reader.dispatch("Read the report", context))["output"] == "answer"
    assert breaker.current_cost == 2


def test_the_running_agents_breaker_is_the_workers():
    from kazma_core.agent_runner import KazmaAgent

    assert KazmaAgent().cost_breaker is cost_breaker.worker_breaker()
