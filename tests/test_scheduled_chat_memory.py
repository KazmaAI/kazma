"""A scheduled turn has its own thread but follows the booking chat for memory."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from kazma_core.agent.tool_builtins import memory
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.agent_runner import KazmaAgent
from kazma_core.cron.capabilities import cron_fire_graph
from kazma_core.cron.scheduler import CronScheduler, SQLiteCronStore
from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.memory import forget, provenance
from kazma_core.safety.hitl import get_current_thread_id
from tests.test_cron_capabilities import _Agent
from tests.test_cron_clock import _FakeClock
from tests.test_cron_fire_record import capture  # noqa: F401
from tests.test_memory_spaces import mem  # noqa: F401
from tests.test_outside_text_delegation import _graph_parts
from tests.test_outside_text_fetch import gate_on  # noqa: F401


@pytest.fixture
async def jobs(mem, capture, gate_on):
    clock = _FakeClock(datetime(2027, 1, 1, 8, tzinfo=UTC))
    store = SQLiteCronStore(db_path=str(mem.tmp / "cron.db"), clock=clock)
    await store.init()
    replies = {}
    barrier = None

    def build(*, capabilities):
        registry = LocalToolRegistry(include_builtins=False)
        memory.register_memory_tools(registry)
        agent = _Agent(registry)
        called = False

        async def chat(*, messages, **kwargs):
            nonlocal called
            thread = get_current_thread_id()
            if called:
                replies[thread] = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
                return LLMResponse(content="Done.", finish_reason="stop")
            called = True
            if barrier:
                async with asyncio.timeout(10):
                    await barrier.wait()
            if capabilities == "read":
                return LLMResponse(tool_calls=[ToolCall("read", "memory_search", {"query": "orchard"})])
            word = provenance.latest_user_message(messages).split()[-1]
            return LLMResponse(tool_calls=[ToolCall("save", "memory_store", {"text": word})])

        vars(agent).update(_graph_parts(), llm=SimpleNamespace(chat=chat))
        agent.build_child_graph = lambda **kw: KazmaAgent.build_child_graph(agent, **kw)
        return cron_fire_graph(agent, capabilities=capabilities)

    scheduler = CronScheduler(store=store, graph_builder=build)

    async def book(chat, prompt, capabilities="read_write"):
        job = await scheduler.schedule("daily at 9am", prompt, thread_id=chat, capabilities=capabilities,
                                       delivery_target="telegram:42", tenant_id="alpha", zone=UTC, zone_name="UTC")
        return job["job_id"]

    async def fire(*ids):
        nonlocal barrier
        barrier = asyncio.Barrier(len(ids)) if len(ids) > 1 else None
        due = [await store.get(key) for key in ids]
        clock.advance(datetime.fromisoformat(due[0].next_run).timestamp() - clock.time())
        replies.clear()
        await asyncio.gather(*(scheduler._execute(job) for job in due))
        assert set(replies) == {f"cron-{key}" for key in ids}
        return [replies[f"cron-{key}"] for key in ids]

    try:
        yield SimpleNamespace(book=book, fire=fire)
    finally:
        await store.close()


def _notes(mem):
    rows = mem.db.execute("SELECT user_text, metadata_json FROM episodes WHERE user_text != ''")
    return {text: json.loads(meta) for text, meta in rows}


def _assert_empty(mem):
    assert not _notes(mem)
    assert not mem.db.execute("SELECT 1 FROM beliefs WHERE object != ''").fetchone()


async def _remember(chat, enabled):
    assert (await asyncio.to_thread(forget.set_chat_remembered, chat, enabled, tenant_id="alpha"))["ok"]


async def test_job_follows_changes_after_booking(jobs, mem):
    job = await jobs.book("garden", "Please remember cedar")
    await _remember("garden", False)
    assert await jobs.fire(job) == [{"save": memory._KEPT_OUT}]
    await asyncio.to_thread(_assert_empty, mem)
    await _remember("garden", True)
    assert "Stored memory" in (await jobs.fire(job))[0]["save"]
    note = (await asyncio.to_thread(_notes, mem))["cedar"]
    assert (note["chat"], note["chat_turn"], note.get("turn_uid")) == ("garden", 0, None)
    assert (await asyncio.to_thread(forget.forget_chat, "garden", tenant_id="alpha"))["ok"]
    await asyncio.to_thread(_assert_empty, mem)


async def test_overlapping_jobs_keep_separate_choices(jobs, mem):
    await _remember("private", False)
    private = await jobs.book("private", "Please remember cedar")
    normal = await jobs.book("public", "تذكري شجرة الزيتون")
    blocked, allowed = await jobs.fire(private, normal)
    assert blocked["save"] == memory._KEPT_OUT
    assert "Stored memory" in allowed["save"]
    notes = await asyncio.to_thread(_notes, mem)
    assert list(notes) == ["الزيتون"] and notes["الزيتون"]["chat"] == "public"


async def test_job_without_chat_keeps_its_own_thread(jobs, mem):
    job = await jobs.book("", "Please remember maple")
    assert "Stored memory" in (await jobs.fire(job))[0]["save"]
    note = (await asyncio.to_thread(_notes, mem))["maple"]
    assert note["chat"] == f"cron-{job}" and note["turn_uid"]


async def test_read_only_job_and_unrequested_note(jobs, mem):
    read = await jobs.book("garden", "What do you know about the orchard?", "read")
    write = await jobs.book("normal", "Describe the orchard")
    await _remember("garden", False)
    assert await jobs.fire(read) == [{"read": memory._KEPT_OUT_READ}]
    assert (await jobs.fire(write))[0]["save"] == f"Error: {memory._NOT_ASKED_TO_REMEMBER}"
    await asyncio.to_thread(_assert_empty, mem)


async def test_unreadable_booking_chat_blocks_both_tools(jobs, mem):
    def unavailable(chat, **kwargs):
        if chat == "garden":
            raise OSError("ledger unavailable")
        return True

    read = await jobs.book("garden", "What do you know about the orchard?", "read")
    write = await jobs.book("garden", "Please remember cedar")
    mem.mp.setattr(forget, "chat_remembered", unavailable)
    assert await jobs.fire(read) == [{"read": memory._KEPT_OUT_READ}]
    assert await jobs.fire(write) == [{"save": memory._KEPT_OUT_UNREAD}]
    await asyncio.to_thread(_assert_empty, mem)
