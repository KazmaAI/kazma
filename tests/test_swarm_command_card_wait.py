"""The chat deadline charges work across approval waits."""

from __future__ import annotations

import asyncio
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kazma_core.swarm import SwarmConfig, SwarmEngine, single_operator
from kazma_core.swarm.task import WorkerResult
from kazma_core.swarm.wait_clock import bind_deadline, waiting_for_card
from kazma_gateway.agent_handler import swarm_dispatch as chat

pytestmark = pytest.mark.asyncio
ANSWER = SimpleNamespace(aggregated_output="answer")


@pytest.fixture
def command(monkeypatch):
    reply = AsyncMock(return_value=True)
    monkeypatch.setattr(chat, "_send_swarm_reply", reply)
    monkeypatch.setattr(chat, "_maybe_send_to_output_target", AsyncMock())
    monkeypatch.setattr(single_operator, "swarm_refusal", lambda: None)

    async def send(engine, pattern="dispatch"):
        msg = SimpleNamespace(platform="discord", context_metadata={"chat_id": "42"})
        workers = {"broadcast": [], "dispatch": ["a"]}.get(pattern, ["a", "b"])
        await chat._dispatch_swarm_from_chat(msg, None, None, "t", engine, workers, "go", pattern)
        return reply.await_args.args[4]

    return send


@pytest.fixture
async def advance(monkeypatch):
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)

    async def tick(seconds):
        nonlocal now
        now += seconds
        # Let due timers, their waiters and any cancellation run.
        for _ in range(6):
            await asyncio.sleep(0)

    return tick


@pytest.mark.parametrize("pattern", ["dispatch", "pipeline", "fanout", "consult"])
async def test_long_card(command, advance, monkeypatch, pattern):
    budget = 300 if pattern == "dispatch" else 630
    if pattern == "dispatch":
        engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))

        async def inner(task, started, span):
            with waiting_for_card():
                await advance(budget + 10)
            return ANSWER

        async def dispatch(task):
            return await engine._run_admitted(task, perf_counter(), None)

        monkeypatch.setattr(engine, "_dispatch_inner", inner)
        # Skip admission and storage, retaining dispatch's real run ownership.
        monkeypatch.setattr(engine, "_dispatch", dispatch)
    else:
        waits = {}

        async def dispatch(task):
            waits[task.id] = budget + 10
            await advance(budget + 10)
            return ANSWER

        engine = SimpleNamespace(dispatch=dispatch, approval_wait_seconds=waits.__getitem__)
    assert await command(engine, pattern) == "answer"


async def test_broadcast_keeps_finished_worker(command, advance, monkeypatch):
    engine = SwarmEngine(SwarmConfig(enabled=True, workers=[]))
    monkeypatch.setattr(engine, "_workers", {name: SimpleNamespace(name=name) for name in "ab"})

    async def dispatch(task):
        return await engine._run_admitted(task, perf_counter(), None)

    async def worker(name, prompt, context, **kwargs):
        if name == "a":
            return WorkerResult(name, "a", "success", "answer")
        async with asyncio.timeout(300) as timer:
            with bind_deadline(timer), waiting_for_card():
                await advance(290)
            await advance(10)
        return WorkerResult(name, "b", "timeout", "")

    monkeypatch.setattr(engine, "_dispatch", dispatch)
    monkeypatch.setattr(engine, "_dispatch_worker_by_name", worker)
    reply = await command(engine, "broadcast")
    assert "Partial result" in reply
    assert reply.split("\n\n", 1)[1] == "✅ **a**: answer"


async def test_broadcast_limit(command, advance):
    async def dispatch(task):
        await advance(330)
        return ANSWER

    reply = await command(SimpleNamespace(dispatch=dispatch), "broadcast")
    assert "stopped after 330 seconds (gateway wait budget)" in reply


@pytest.mark.parametrize("stuck", [False, True])
async def test_storing_answer(command, advance, stuck):
    async def dispatch(task):
        task.result = ANSWER
        await advance(300)
        await advance(29)
        if stuck:
            await advance(1)
        return ANSWER

    reply = await command(SimpleNamespace(dispatch=dispatch, approval_wait_seconds=lambda _: 0))
    if stuck:
        assert "stopped after 5 minutes" in reply
    else:
        assert reply == "answer"


@pytest.mark.parametrize("stuck", [False, True])
async def test_stop_waits_once(command, advance, caplog, stuck):
    ended = asyncio.Event()
    release = asyncio.Event()
    runs = []
    loop = asyncio.get_running_loop()
    start = loop.time()

    async def dispatch(task):
        runs.append(asyncio.current_task())
        try:
            await advance(300)
        finally:
            await advance(2)
            if stuck:
                await advance(12)
                await advance(1)
                await release.wait()
            ended.set()

    try:
        assert "stopped after 5 minutes" in await command(SimpleNamespace(dispatch=dispatch))
        assert ended.is_set() == (not stuck)
        assert loop.time() - start == pytest.approx(315 if stuck else 302)
        if stuck:
            assert "still running" in caplog.text
    finally:
        release.set()
        await asyncio.wait(runs, timeout=1)


async def test_two_cards(command, advance):
    waits = {}
    reads = []

    def waited(key):
        reads.append(waits[key])
        return waits[key]

    async def dispatch(task):
        for total in (310, 620):
            waits[task.id] = total
            await advance(310)
        return ANSWER

    assert await command(SimpleNamespace(dispatch=dispatch, approval_wait_seconds=waited)) == "answer"
    assert reads == [310, 620]


@pytest.mark.parametrize("card", [0, 400])
async def test_work_limit(command, advance, card):
    progress = []

    async def dispatch(task):
        try:
            await advance(100)
            await advance(card)
            await advance(199)
            progress.append("still working")
            await advance(1)
            return ANSWER
        finally:
            await asyncio.sleep(0)
            progress.append("ended")

    engine = SimpleNamespace(dispatch=dispatch)
    if card:
        engine.approval_wait_seconds = lambda _: card
    assert "stopped after 5 minutes (gateway wait budget)" in await command(engine)
    assert progress == ["still working", "ended"]


async def test_cancel_chat(command):
    started = asyncio.Event()
    ended = asyncio.Event()

    async def dispatch(task):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            ended.set()

    run = asyncio.create_task(command(SimpleNamespace(dispatch=dispatch)))
    await started.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert ended.is_set()


async def test_answer_at_limit(command, monkeypatch):
    async def dispatch(task):
        return ANSWER

    monkeypatch.setattr(chat, "SWARM_DISPATCH_TIMEOUT_SECONDS", 0)
    assert await command(SimpleNamespace(dispatch=dispatch)) == "answer"
