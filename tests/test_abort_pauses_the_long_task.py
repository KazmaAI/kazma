"""Aborting a turn stops the chat's running task (2026-11, FA-148).

``/abort`` left an active long task running, so the next message ran with
no time limit under mission framing. Both abort paths now stop the runtime
task (``stop_task_and_children``) and scrub its row. They do not pause a
chat's preset: a preset is the next task's budget, not a running task.

Driven through the real ``abort_turn`` with a stand-in graph. Without the
stop and the scrub, the task stays running: that is the negative control.
The chat apps' path is the same stop, held by the source check below.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


class _Graph:
    def __init__(self) -> None:
        self.values = {"messages": [{"role": "user", "content": "keep researching"}]}

    async def aget_state(self, config):
        return SimpleNamespace(values=self.values, next=())

    async def aupdate_state(self, config, values, **kw):
        self.values = {**self.values, **values}


@pytest.fixture
def running(tmp_path, monkeypatch):
    from kazma_core import config_store as cs_mod
    from kazma_core.agent import task_ledger as tl
    from kazma_core.agent.task_preset import set_chat_preset

    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    cs_mod.reset_config_store()
    cs_mod.get_config_store().set("agent.task_runtime.enabled", True, "agent")
    store = tl.reset_ledger_store(tmp_path / "task_ledgers.db")
    thread = "t-abort-long"
    set_chat_preset(thread, "long", actor="test")
    led = store.get_or_create(thread)
    led.task_id = "task-abort"
    led.task_state = "running"
    led.goal = "keep researching"
    store.save(led)
    monkeypatch.setattr("kazma_ui.turn_runtime.close_aborted_turn", _noop)
    try:
        yield thread, store
    finally:
        tl.reset_ledger_store()


async def _noop(*args, **kwargs):
    return None


async def _leave_it(*args, **kwargs):
    return {"stopped": False, "stop_gen": 0, "children_cancelled": []}


def _still_running(store, thread: str) -> bool:
    led = store.active_for(thread)
    return led is not None and led.task_id == "task-abort" and led.task_state == "running"


async def test_an_abort_stops_the_running_task(running):
    from kazma_core.agent.task_preset import chat_preset
    from kazma_ui.turn_abort import abort_turn

    thread, store = running
    result = await abort_turn(thread, _Graph())
    assert result["ok"] is True
    assert not _still_running(store, thread)
    assert chat_preset(thread) == "long"


async def test_negative_control_without_the_stop_it_stays_running(running, monkeypatch):
    from kazma_ui.turn_abort import abort_turn

    thread, store = running
    monkeypatch.setattr("kazma_core.agent.task_stop.stop_task_and_children", _leave_it)
    monkeypatch.setattr(
        "kazma_core.agent.task_ledger.scrub_ledger_for_forget", lambda **kwargs: 0)
    await abort_turn(thread, _Graph())
    assert _still_running(store, thread)


def test_both_abort_paths_stop_the_task_and_neither_pauses_a_preset():
    gateway = (ROOT / "kazma-gateway/kazma_gateway/agent_handler/graph.py").read_text(encoding="utf-8")
    web = (ROOT / "kazma-ui/kazma_ui/turn_abort.py").read_text(encoding="utf-8")
    end = (ROOT / "kazma-ui/kazma_ui/chat_runs_end.py").read_text(encoding="utf-8")
    block = gateway.split('in ("/abort", "/stop")', 1)[1].split("⛔ Task aborted", 1)[0]
    assert "stop_task_and_children" in block
    assert "pause_long_task" not in block and "pause_long_task" not in web
    assert "stop_task_and_children" in web
    assert "pause_long_task" not in end


async def _abort(door: str, thread: str, graph) -> None:
    from kazma_ui.turn_abort import abort_turn
    from tests.test_long_runs_stage3_4_mouths import _gateway_stop

    await (abort_turn(thread, graph) if door == "web" else _gateway_stop(door, thread, graph))


@pytest.mark.parametrize("runtime", [True, False], ids=["runtime-on", "runtime-off"])
@pytest.mark.parametrize("door", ["web", "telegram"])
async def test_an_abort_in_a_quiet_chat_drops_its_plan(running, door, runtime):
    """The plan of a turn that ended has no task id: "continue" went on with it."""
    from kazma_core.config_store import get_config_store

    thread, store = running
    led = store.active_for(thread)
    led.task_id, led.task_state, led.next_action = "", "", "delete the old backups"
    store.save(led)
    get_config_store().set("agent.task_runtime.enabled", runtime, "agent")
    await _abort(door, thread, _Graph())
    assert (store.active_for(thread) is None) == runtime


@pytest.mark.parametrize("door", ["web", "telegram"])
@pytest.mark.parametrize("graph", ["slow", "broken", "absent"])
async def test_an_abort_stops_the_work_whatever_the_store_does(monkeypatch, door, graph):
    from langgraph.errors import EmptyChannelError

    order, limit = [], asyncio.timeout

    class Graph(_Graph):
        async def aget_state(self, config):
            try:
                if graph == "slow" and "read" not in order:
                    await asyncio.sleep(60)  # the read's own limit ends it
            finally:
                order.append("read")
            raise EmptyChannelError

    async def stop(*args, **kwargs):
        order.append("stop")

    monkeypatch.setattr(asyncio, "timeout", lambda seconds: limit(min(seconds, 0.2)))
    monkeypatch.setattr("kazma_core.agent.task_stop.stop_task_and_children", stop)
    async with limit(20):
        await _abort(door, "t-abort-store", None if graph == "absent" else Graph())
    assert "stop" in order and (graph != "slow" or order[0] == "stop")
