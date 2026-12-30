"""Phase 3 — semantic clarify/confirm interrupt card, end-to-end (§4.3).

Drives a REAL LangGraph (AsyncSqliteSaver checkpointer) wrapping
tool_worker_node. An ambiguous remind (relative + nearby memory event) pauses
the graph at the semantic interrupt with kind=semantic_clarify + discrete
options. Resume with a chosen option applies its slots_patch and the tool
executes with the chosen fire_at; resume with "cancel" returns a denied result.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypedDict

import aiosqlite
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, StateGraph
from langgraph.types import Command

from tests._no_models import finish_turn_memory, keep_models_out


@pytest.fixture(autouse=True)
def _no_models(monkeypatch):
    """No real embedder or model behind this file's memory and swarm paths
    (tests/_no_models.py; tests/_egress_guard.py refuses the real ones)."""
    keep_models_out(monkeypatch, llm=False)
    yield
    finish_turn_memory()  # a turn's memory write ends inside its test


class ClarifyState(TypedDict, total=False):
    messages: list[dict[str, Any]]
    tool_calls_pending: list[dict[str, Any]]
    tool_calls_done: list[dict[str, Any]]
    tool_results: dict[str, Any]
    next_node: str
    tenant_id: str


class _Rec:
    def __init__(self) -> None:
        self.executed: list[tuple[str, dict]] = []

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        args.pop("_hitl_approved", None)
        self.executed.append((name, dict(args)))
        return {"content": f"executed {name}", "is_error": False}


class _Tracer:
    def trace_tool_execution(self, **kw: Any) -> None:
        pass


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    """Isolated DBs with a grok reset ~4d out (nearby a 'in 2 days' candidate)."""
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema
    from kazma_core.memory.belief_mutation import mutate_belief

    p = sqlite3.connect(tmp_path / "state.db"); p.row_factory = sqlite3.Row
    o = sqlite3.connect(tmp_path / "ops.db")
    ensure_primary_schema(p); ensure_ops_schema(o)
    grok_date = (datetime.now(timezone.utc) + timedelta(days=4)).date().isoformat()
    mutate_belief(p, "user", "grok_next_reset", grok_date, ops_conn=o,
                  importance=5, extraction_method="user_explicit")
    p.commit()
    yield
    p.close(); o.close()


async def _build_graph(tmp_path, hitl_config=None):
    from kazma_core.agent.graph_builder import tool_worker_node

    exe = _Rec()
    tr = _Tracer()

    async def worker(state: ClarifyState) -> dict[str, Any]:
        return await tool_worker_node(state, tool_executor=exe, tracer=tr, hitl_config=hitl_config)

    b = StateGraph(ClarifyState)
    b.add_node("worker", worker)
    b.set_entry_point("worker")
    b.add_edge("worker", END)
    conn = await aiosqlite.connect(str(tmp_path / "ckpt.db"))
    await conn.execute("PRAGMA journal_mode=WAL")
    saver = AsyncSqliteSaver(conn)
    await saver.setup()
    return b.compile(checkpointer=saver), exe, conn


@pytest.mark.asyncio
async def test_clarify_pauses_then_resume_applies_choice(seeded, tmp_path):
    """Ambiguous remind pauses with a semantic_clarify card; resume with an
    option applies its fire_at and the tool executes."""
    graph, exe, conn = await _build_graph(tmp_path)
    config = {"configurable": {"thread_id": "t-clz-1"}}
    state: ClarifyState = {
        "messages": [{"role": "user", "content": "remind me in 2 days"}],
        "tool_calls_pending": [{"id": "tc1", "name": "schedule_task",
                                "arguments": {"timing": "2d", "prompt": "x"}}],
        "tenant_id": "default",
    }
    try:
        await graph.ainvoke(state, config)
        # paused at the semantic interrupt; nothing executed yet
        assert exe.executed == [], "ambiguous remind must NOT execute before the card"
        snap = await graph.aget_state(config)
        assert snap.next is not None, "graph should be paused"
        payloads = [intr.value for task in snap.tasks for intr in task.interrupts]
        clz = next((p for p in payloads if isinstance(p, dict)
                    and p.get("kind") in ("semantic_clarify", "semantic_confirm")), None)
        assert clz is not None, "expected a semantic clarify interrupt"
        assert clz["items"][0]["tool"] == "schedule_task"
        opt_ids = {o["id"] for o in clz["items"][0]["options"]}
        assert "from_now" in opt_ids and "cancel" in opt_ids

        # resume with the from_now option
        await graph.ainvoke(Command(resume={"tc1": "from_now"}), config)
        assert len(exe.executed) == 1, "patched remind should execute after resume"
        name, args = exe.executed[0]
        assert name == "schedule_task"
        # the from_now option patched timing to the candidate (now + 2d)
        from_now_date = (datetime.now(timezone.utc) + timedelta(days=2)).date()
        assert args["timing"].startswith(from_now_date.isoformat()), (
            f"expected from-now timing {from_now_date}, got {args['timing']}")
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_clarify_resume_cancel_blocks(seeded, tmp_path):
    """Resume with 'cancel' returns a denied result; the tool never executes."""
    graph, exe, conn = await _build_graph(tmp_path)
    config = {"configurable": {"thread_id": "t-clz-2"}}
    state: ClarifyState = {
        "messages": [{"role": "user", "content": "remind me in 2 days"}],
        "tool_calls_pending": [{"id": "tc1", "name": "schedule_task",
                                "arguments": {"timing": "2d", "prompt": "x"}}],
        "tenant_id": "default",
    }
    try:
        await graph.ainvoke(state, config)
        assert exe.executed == []
        result = await graph.ainvoke(Command(resume={"tc1": "cancel"}), config)
        assert exe.executed == [], "cancelled clarify must NOT execute"
        done = (result or {}).get("tool_calls_done", [])
        assert any("cancelled" in str(d.get("content", "")).lower() for d in done)
    finally:
        await conn.close()


@pytest.mark.parametrize("choice", [0, 1, 2])
async def test_reminder_choice_survives_restart_and_approval(tmp_path, monkeypatch, choice):
    from importlib import import_module

    from kazma_core.cron import scheduler
    from kazma_core.safety import hitl
    from kazma_core.safety.commitment import authorize, constraints
    from kazma_core.safety.commitment.resume import build_resume_command, pending_interrupt
    from kazma_skills.native.task_scheduler_cron.tools import schedule_task

    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    far = [{"predicate": "grok_next_reset", "object": (now + timedelta(days=90)).date().isoformat()}]
    monkeypatch.setattr(constraints, "load_constraint_beliefs", lambda tenant: far)
    policy = {"enabled": True, "require_approval_for": ["schedule_task"]}
    monkeypatch.setattr(hitl, "get_hitl_config", lambda cfg: policy)
    original = authorize._authorize_effect

    def at_clock(*args, **kwargs):
        return original(*args, **{**kwargs, "requested_at": now})

    monkeypatch.setattr(authorize, "_authorize_effect", at_clock)
    config = {"configurable": {"thread_id": "choice"}}
    state = {"messages": [{"role": "user", "content": "ذكرني بعد ساعتين أكلم علي"}],
             "tool_calls_pending": [{"id": "r", "name": "schedule_task", "arguments": {
                 "timing": (now + timedelta(hours=3)).isoformat(), "prompt": "اتصل بعلي"}}],
             "tenant_id": "default"}
    graph, exe, conn = await _build_graph(tmp_path, policy)
    try:
        await graph.ainvoke(state, config)
        card, _ = await pending_interrupt(graph, config)
        assert not exe.executed and card["kind"] == "semantic_clarify"
        assert card["card_lang"] == "ar"
        option = card["items"][0]["options"][choice]
    finally:
        await conn.close()

    now += timedelta(minutes=11)
    if choice == 1:
        far.clear()  # Even a changed memory cannot decide for the person.
    graph, exe, conn = await _build_graph(tmp_path, policy)
    store = scheduler.SQLiteCronStore(":memory:")
    await store.init()
    try:
        cron = scheduler.CronScheduler(store)
        monkeypatch.setattr(scheduler, "get_cron_scheduler", lambda: cron)
        monkeypatch.setattr(import_module("kazma_core.tools.send_message"), "resolve_delivery_target",
                            lambda: "telegram:123")
        record = exe.execute

        async def book(name, args):
            await record(name, args)
            return {"content": await schedule_task(**args), "is_error": False}

        monkeypatch.setattr(exe, "execute", book)
        saved, iid = await pending_interrupt(graph, config)
        assert saved == card
        await graph.ainvoke(build_resume_command(saved, semantic_option=option["id"], interrupt_id=iid), config)
        approval, iid = await pending_interrupt(graph, config)
        assert not exe.executed
        if choice == 2:
            assert approval is None and not (await graph.aget_state(config)).next
            assert not await store.list_active()
            return
        due = option["slots_patch"]["timing"]
        assert approval["kind"] == "security" and approval["args"]["timing"] == due
        now += timedelta(minutes=7)
        result = await graph.ainvoke(build_resume_command(approval, approved=True, interrupt_id=iid), config)
        assert not (await graph.aget_state(config)).next
        assert exe.executed == [("schedule_task", {"timing": due, "prompt": "اتصل بعلي"})]
        assert any("user chose" in m["content"].lower() and due in m["content"] for m in result["messages"])
        job, = await store.list_active()
        assert job.prompt == "اتصل بعلي" and datetime.fromisoformat(job.next_run) == datetime.fromisoformat(due)
    finally:
        await store.close()
        await conn.close()


async def test_second_reminder_asks_and_late_approval_keeps_both_delays(tmp_path, monkeypatch):
    from kazma_core.safety import hitl
    from kazma_core.safety.commitment import authorize, constraints
    from kazma_core.safety.commitment.resume import build_resume_command, pending_interrupt

    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    far, *due = (now + timedelta(hours=h) for h in (2160, 1, 2))
    policy, config = {"enabled": True, "require_approval_for": ["schedule_task"]}, {"configurable": {"thread_id": "2"}}
    monkeypatch.setattr(constraints, "load_constraint_beliefs", lambda _: [{"predicate": "ends", "object": str(far.date())}])
    monkeypatch.setattr(hitl, "get_hitl_config", lambda cfg: policy)
    monkeypatch.setattr(authorize, "_authorize_effect",
                        lambda *a, _real=authorize._authorize_effect, **k: _real(*a, **{**k, "requested_at": now}))
    graph, exe, conn = await _build_graph(tmp_path, policy)
    calls = [{"id": str(i), "name": "schedule_task", "arguments": {"timing": at.isoformat()}} for i, at in enumerate(due)]
    try:
        await graph.ainvoke({"tool_calls_pending": calls, "tenant_id": "default", "messages": [
            {"role": "user", "content": "ذكرني بعد ساعة أشيك على الفرن وبعد ساعتين أطلع الأكل"}]}, config)
        for answer in ({"semantic_option": "later"}, {"approved": True}):
            card, iid = await pending_interrupt(graph, config)
            now += timedelta(minutes=11)
            await graph.ainvoke(build_resume_command(card, interrupt_id=iid, **answer), config)
        assert [datetime.fromisoformat(args["timing"]) for _, args in exe.executed] == due
    finally:
        await conn.close()


def test_no_card_denies_a_time_choice(tmp_path, monkeypatch):
    from kazma_core.agent.graph_tool_worker import _commitment_resolve_gate
    from kazma_core.safety.commitment import constraints

    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))
    now = datetime.now(timezone.utc).replace(microsecond=0)
    far = [{"predicate": "grok_next_reset", "object": (now + timedelta(days=90)).date().isoformat()}]
    monkeypatch.setattr(constraints, "load_constraint_beliefs", lambda tenant: far)
    kept, blocked = _commitment_resolve_gate(
        {"messages": [{"role": "user", "content": "Remind me in two hours"}], "tenant_id": "default"},
        [{"id": "r", "name": "schedule_task", "arguments": {"timing": (now + timedelta(hours=3)).isoformat()}}],
        allow_interrupt=False)
    assert not kept and blocked[0]["outcome"] == "terminal" and "cannot pause" in blocked[0]["content"]
