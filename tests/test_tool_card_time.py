"""Main-agent tool time excludes the real safety gate's card wait."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kazma_core.agent import graph_tool_worker, supervisor_watchdog as watchdog
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.mcp.manager import UnifiedToolExecutor
from kazma_core.safety import bus_bridge, hitl_gates
from kazma_core.swarm import bus, safety, shared_approvals


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    "approved", "hang", "denied", "timeout", "denied-ar", "timeout-ar", "parallel", "stall", "local",
    "missing", "cancelled", "success", "alone", "web-denied", "web-denied-ar", "web-timeout", "web-timeout-ar",
])
async def test_chat_card(monkeypatch, caplog, answer):
    name = "mcp__notes__write_file"
    state = initial_supervisor_state(thread_id="chat-card-" + answer)
    arabic = answer.endswith("-ar")
    state["messages"] = [{"role": "user", "content": "احفظ ملاحظتي" if arabic else "save my note"}]
    state["tool_calls_pending"] = [{"id": "note", "name": name, "arguments": {}}]
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    loop = asyncio.get_running_loop()
    real_time = loop.time
    offset = 0
    monkeypatch.setattr(loop, "time", lambda: real_time() + offset)
    monkeypatch.setattr(watchdog, "_now", loop.time)
    monkeypatch.setattr(graph_tool_worker, "_resolve_tool_timeout", lambda _: 0 if answer == "stall" else 120)
    monkeypatch.setattr(watchdog, "HEARTBEAT_GRACE_S", 0)
    monkeypatch.setattr(watchdog, "heartbeat_ticker", partial(watchdog.heartbeat_ticker, interval_s=0.01))
    monkeypatch.setattr("kazma_core.safety.hitl_gates.gate_registry_enabled", lambda: False)
    monkeypatch.setattr(safety, "get_safety", lambda: safety.SafetyMiddleware(enabled=True))
    row = {"status": "cancelled"}
    monkeypatch.setattr(shared_approvals, "open_request", MagicMock())
    monkeypatch.setattr(shared_approvals, "close", MagicMock())
    monkeypatch.setattr(shared_approvals, "get", lambda _: row)
    fresh = []
    owners = []
    ticker = watchdog.heartbeat_ticker

    def tracked(*args, **kwargs):
        owners.append(asyncio.current_task())
        return ticker(*args, **kwargs)
    monkeypatch.setattr(watchdog, "heartbeat_ticker", tracked)

    async def decide(**kwargs):
        nonlocal offset
        await asyncio.sleep(0.03)
        for _ in range(5):
            offset += 40
            await asyncio.sleep(0.035)
        if answer == "approved":
            fresh.append(owners[0] is not asyncio.current_task())
        fresh.append(watchdog.is_heartbeat_fresh(state["thread_id"], max_age_s=0.12))
        row.update(status="approved" if answer in ("hang", "parallel", "stall") else "denied" if answer == "local" else answer.removesuffix("-ar"), tool=name,
                   args_hash=shared_approvals.args_hash(name, "{}"))
    channel = MagicMock(request_approval=AsyncMock(side_effect=decide))
    monkeypatch.setattr(bus, "get_message_bus", lambda: channel)
    web = answer.startswith("web-")
    if web or answer == "alone":
        channel.adapter = bus.NullBusAdapter()
        monkeypatch.setattr(bus_bridge, "live_watcher", lambda: SimpleNamespace(kind="ui") if web else None)
        monkeypatch.setattr(bus_bridge, "bridge_enabled", lambda: True)
        monkeypatch.setattr(hitl_gates, "gate_registry_enabled", lambda: True)
        monkeypatch.setattr(hitl_gates, "register_gate", MagicMock())
        gate = SimpleNamespace(state="timeout" if "timeout" in answer else "claimed", decision="deny" if "denied" in answer else "", actor="operator")
        monkeypatch.setattr(hitl_gates, "gate_for", lambda _: gate)
        monkeypatch.setattr(bus_bridge, "_POLL_INTERVAL_SECONDS", 0.01)

    async def send(*args):
        nonlocal offset
        if answer == "stall":
            offset += 240
        offset += 121 if answer == "hang" else 110
        await asyncio.sleep(0.04)
        return {"content": "saved", "is_error": False}
    manager = MagicMock(execute_mcp_tool=AsyncMock(side_effect=send))
    manager.get_server_for_tool.return_value = "notes"
    manager.get_server_trust.return_value = "approval_required"
    executor = UnifiedToolExecutor(local=None, mcp=manager)
    if answer == "local":
        from kazma_core.agent.tool_registry import LocalToolRegistry
        executor = LocalToolRegistry(include_builtins=False)
        @executor.register(name="file_write")
        async def write(path: str, content: str) -> str:
            pytest.fail("denied write dispatched")
        state["tool_calls_pending"][0].update(name="file_write", arguments={"path": "note.txt", "content": "hello"})
    if answer in ("missing", "success"):
        async def unmarked(*args):
            from kazma_core.swarm.wait_clock import waiting_for_card
            with waiting_for_card():
                await asyncio.sleep(0.01)
            if answer == "success":
                return {"content": "saved", "card_reason": "denied"}
            return {"refused": True, "is_error": True, "content": f"MCP tool '{name}' denied by HITL approval gate."}
        monkeypatch.setattr(executor, "execute", unmarked)
    if answer == "parallel":
        state["tool_calls_pending"].append({"id": "read", "name": "web_search", "arguments": {"query": "note"}})
        execute = executor.execute
        async def dispatch(tool, args):
            if tool == "web_search":
                for _ in range(12):
                    await asyncio.sleep(0.05)
                return {"content": "late", "is_error": False}
            return await execute(tool, args)
        monkeypatch.setattr(executor, "execute", dispatch)

    async def invoke(*args):
        return await graph_tool_worker.tool_worker_node(
            state, tool_executor=executor, tracer=MagicMock(), hitl_config=None,
        )
    config = SimpleNamespace(
        watchdog=SimpleNamespace(stall_threshold_seconds=180),
        healing=SimpleNamespace(max_recovery_attempts=1, backoff_base_seconds=0,
                                backoff_coefficient=1, backoff_max_seconds=0),
    )
    try:
        if answer in ("approved", "stall"):
            run = watchdog.supervised_invoke(
                None, state, {"configurable": {"thread_id": state["thread_id"]}},
                nonstop_config=config, turn_timeout=0, invoke_fn=invoke,
            )
            if answer == "stall":
                stopped = await run
                assert stopped["turn_failed"] and "cancelling invoke" in caplog.text
                manager.execute_mcp_tool.assert_awaited_once()
                assert fresh == [True]
                return
            out = await run
        else:
            out = await invoke()
    finally:
        watchdog.reset_heartbeat(state["thread_id"])
    result = out["tool_results"]["note"]
    if answer in ("missing", "success"):
        assert not result.get("not_run") and ("saved" if answer == "success" else "denied by HITL") in result["content"]
        return
    assert channel.request_approval.await_count == int(not web and answer != "alone"), result
    if answer == "parallel":
        assert "timed out" in out["tool_results"]["read"]["content"]
    if answer in ("approved", "parallel"):
        assert result["content"] == "saved", result
    elif answer == "hang":
        manager.execute_mcp_tool.assert_awaited_once()
        assert out["turn_failed"] and result["outcome"] == "terminal"
        assert "effects are unknown" in result["content"]
    else:
        manager.execute_mcp_tool.assert_not_awaited()
        assert result["refused"] and result["not_run"] and not out.get("turn_failed")
        if answer in ("cancelled", "alone"):
            assert result["outcome"] == "user_deny" and "unavailable" in result["content"]
            return
        from kazma_core.agent.task_check import _block_declined_steps
        from tests.test_a_declined_tool_ends_its_task import _ledger, _step
        plan = _ledger(_step("first", "running", opened=0))
        assert _block_declined_steps(plan, out)
        assert plan.steps[0].status == "blocked"
        if "timeout" in answer:
            assert ("لم يجب أحد" if arabic else "Nobody answered") in result["content"]
        else:
            assert ("رُفض الطلب" if arabic else "The request was declined") in result["content"]
            assert ("لا تطلبي" if arabic else "Do not ask") in result["content"]
        assert ("لم يُشغَّل" if arabic else "was not run") in result["content"]
    assert fresh == ([] if web else [True, True] if answer == "approved" else [True])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["finished", "stop", "cleanup"])
async def test_finished_at_limit(monkeypatch, case):
    from kazma_core import bounded_cancel

    async def done():
        return "saved"

    async def same_tick(tasks, **kwargs):
        await asyncio.sleep(0)
        if case == "stop":
            asyncio.get_running_loop().call_soon(asyncio.current_task().cancel)
        timer.reschedule(asyncio.get_running_loop().time())
        await asyncio.sleep(0)

    if case != "cleanup":
        monkeypatch.setattr(asyncio, "wait", same_tick)
    timer = asyncio.timeout(None)
    with pytest.raises(asyncio.CancelledError) if case == "stop" else nullcontext():
        assert await bounded_cancel.wait_for_bounded(done(), 1, what="write", deadline=timer) == "saved"
    if case != "stop":  # what the caller still has to do isn't cut off by the limit
        await asyncio.sleep(0)
        assert asyncio.current_task().cancelling() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("decision", ["timeout", "denied", "cancelled", "alone"])
async def test_bus_card_in_plan(tmp_path, monkeypatch, lang, decision):
    from kazma_core.agent import graph_builder
    from kazma_core.agent.tool_registry import LocalToolRegistry
    from kazma_core.agent.turn import run_agent_turn
    from tests import test_a_declined_tool_ends_its_task as plan
    local = LocalToolRegistry(include_builtins=False)

    @local.register(name="python_exec")
    async def never(code: str) -> str:
        pytest.fail("unapproved action")

    class Executor(plan._RealPlanToolExecutor):
        async def execute(self, name, args):
            if name == "python_exec":
                return await local.execute(name, args)
            return await super().execute(name, args)
    build = graph_builder.build_supervisor_graph

    def graph(**kwargs):
        return build(**{**kwargs, "hitl_config": None, "tool_executor": Executor()})
    monkeypatch.setattr(graph_builder, "build_supervisor_graph", graph)
    monkeypatch.setattr("kazma_core.safety.hitl_gates.gate_registry_enabled", lambda: False)
    monkeypatch.setattr(safety, "get_safety", lambda: safety.SafetyMiddleware(enabled=True))
    monkeypatch.setattr(shared_approvals, "open_request", MagicMock())
    monkeypatch.setattr(shared_approvals, "close", MagicMock())
    row = {"status": "pending" if decision == "cancelled" else decision}
    monkeypatch.setattr(shared_approvals, "get", lambda _: row)
    monkeypatch.setattr(shared_approvals, "settle", lambda _, status: row.update(status=status))
    channel = MagicMock(request_approval=AsyncMock(return_value=False))
    monkeypatch.setattr(bus, "get_message_bus", lambda: channel)
    if decision == "alone":
        channel.adapter = bus.NullBusAdapter()
        monkeypatch.setattr(bus_bridge, "live_watcher", lambda: None)
    cs, ledger = await asyncio.to_thread(plan._setup_env, tmp_path, monkeypatch, enabled=True)
    try:
        tid = f"plan-{decision}-{lang}"
        llm = plan._DeclinedThenByHand(lang)
        state = initial_supervisor_state(thread_id=tid)
        state["messages"] = [{"role": "user", "content": plan._PROMPT[lang]}]
        turn = await run_agent_turn(graph=plan._graph(llm), thread_id=tid, state=state, persist=False,
                                    config={"configurable": {"thread_id": tid}, "recursion_limit": 30})
        assert channel.request_approval.await_count == int(decision != "alone")
        assert row["status"] == decision
        assert llm.answers == 1 and plan._BY_HAND[lang] in turn.text
        active = await asyncio.to_thread(lambda: ledger.get_ledger_store().active_for(tid))
        assert active.steps[0].status == "blocked" and active.stop_reason == "declined:python_exec"
    finally:
        await asyncio.to_thread(ledger.reset_ledger_store)
        await asyncio.to_thread(cs.reset_config_store)
