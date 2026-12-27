from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import swarm
from kazma_core.swarm import SwarmTask, WorkerConfig, registry
from kazma_core.swarm.autoscaler import WorkerTemplate
from kazma_core.swarm.phonebook import WorkerPhonebook
from tests._as_request import as_owner
from tests.test_swarm_owned_lifecycle import _engine, _inert as _inert, _ok

OFF = "Worker 'quiet' is switched off — set enabled to true in swarm_registry.json."


@pytest.fixture
def saved(tmp_path, monkeypatch, _inert):
    book = registry.WorkerRegistry(tmp_path / "workers.json")
    monkeypatch.setattr(registry, "_REGISTRY_SINGLETON", book)
    book.register(registry.WorkerEntry(name="quiet", enabled=False))
    book.register(registry.WorkerEntry.from_dict({"name": "awake"}))
    with as_owner():
        yield book


def test_startup_and_phonebook(saved, monkeypatch):
    from kazma_ui.app import KazmaAppBuilder
    monkeypatch.setattr(swarm, "TaskStore", lambda: None)
    monkeypatch.setattr(swarm, "set_swarm_engine", Mock())
    monkeypatch.setattr(swarm.SwarmConfig, "from_yaml", lambda path: None)
    builder = SimpleNamespace(config_path=None, _register_service=Mock())
    KazmaAppBuilder._setup_swarm(builder)
    assert builder.swarm_manager.worker_names == ["awake"]
    assert builder.swarm_manager.engine.get_worker("quiet") is None
    yaml = swarm.SwarmConfig(enabled=True, workers=[WorkerConfig("quiet", "in_process")])
    assert swarm.SwarmEngine(yaml)._resolve_worker("quiet").name == "quiet"
    assert WorkerPhonebook().summon("quiet") is None
    assert WorkerPhonebook().summon("awake").name == "awake"


async def test_named_dispatch(saved, monkeypatch):
    engine = _engine(None)
    monkeypatch.setattr("kazma_core.swarm.phonebook.memory_context", AsyncMock(return_value="work"))
    monkeypatch.setattr(engine.get_autoscaler(), "spawn_by_name", Mock(side_effect=AssertionError("spawn")))
    monkeypatch.setattr(engine, "_dispatch_worker", AsyncMock(side_effect=AssertionError("dispatch")))
    assert (await engine.dispatch_by_name("quiet", "work"))["error"] == OFF
    engine.get_autoscaler().spawn_by_name.assert_not_called()
    engine._dispatch_worker.assert_not_awaited()


async def test_live_switch(saved):
    engine = _engine(None, "quiet", "awake")

    async def finish(*args, **kwargs):
        saved.update("quiet", enabled=False)
        return _ok("quiet")

    worker = engine.get_worker("quiet")
    worker.dispatch = AsyncMock(side_effect=finish)
    saved.update("quiet", enabled=True)
    assert (await engine.dispatch(SwarmTask(prompt="work", workers=["quiet"]))).status == "success"
    result = await engine.dispatch(SwarmTask(prompt="work", workers=["quiet"], fallback_chain=["awake"]))
    assert result.error == OFF
    worker.dispatch.assert_awaited_once()
    saved.update("quiet", enabled=True)
    assert (await engine.dispatch(SwarmTask(prompt="work", workers=["quiet"]))).status == "success"


@pytest.mark.parametrize("door", ["step", "handoff", "offer", "auto", "template"])
async def test_targets(saved, door, monkeypatch):
    engine = _engine(None, "awake", "quiet")
    scaler = engine.get_autoscaler()
    scaler.register_template(WorkerTemplate(name="quiet"))
    monkeypatch.setattr(engine, "_dispatch_worker", AsyncMock(side_effect=AssertionError("disabled worker ran")))
    if door == "offer":
        assert all(t.name != "quiet" for t in engine._handoff_targets(engine.get_worker("awake")))
    elif door == "auto":
        assert [w["name"] for w in engine._build_available_workers_list()] == ["awake"]
    elif door == "template":
        assert scaler.spawn_by_name("quiet") is None
    elif door == "handoff":
        assert (await engine._dispatch_worker_by_name_all("quiet", "work", ""))[0].error == OFF
    else:
        assert (await engine._dispatch_worker_by_name("quiet", "work", "")).error == OFF
        assert "not found" in (await engine._dispatch_worker_by_name("unknown", "work", "")).error
    engine._dispatch_worker.assert_not_awaited()


def test_pipeline(saved):
    from kazma_gateway.routers.pipeline import create_pipeline_router
    validate = next(r.endpoint for r in create_pipeline_router().routes if r.path.endswith("/validate"))
    node = {"id": "a", "worker_name": "quiet", "task_description": "work"}
    assert json.loads(validate({"nodes": [node]}).body)["errors"] == [OFF]


@pytest.mark.parametrize("path", ["dispatch", "workers", "workers/spawn", "workers/quiet/start"])
def test_page(saved, path):
    from tests.test_swarm_ui_panel import _build_client
    reply = _build_client().post(f"/api/swarm/{path}", json={"name": "quiet", "workers": ["quiet"], "task": "work"})
    assert not saved.get("quiet").enabled
    assert reply.json()["message"] == OFF


async def test_agent_tool(saved, monkeypatch):
    from kazma_core.agent.tool_builtins.system import register_system_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry
    tools = LocalToolRegistry(include_builtins=False)
    register_system_tools(tools)
    engine = _engine(None)
    engine.dispatch = AsyncMock()
    monkeypatch.setattr(swarm, "get_swarm_engine", lambda: engine)
    answer = await tools.execute("dispatch_swarm", {"worker": "quiet", "prompt": "work"})
    assert OFF in answer["content"]
    engine.dispatch.assert_not_awaited()


@pytest.mark.parametrize("command", ["run quiet", "dispatch quiet", "quiet"])
async def test_chat(saved, monkeypatch, command):
    from kazma_gateway.agent_handler import commands
    monkeypatch.setattr("kazma_core.swarm.engine.get_swarm_engine", lambda: _engine(None))
    for name in ("_command_claimed", "_dispatch_auto_route", "_dispatch_swarm_from_chat", "_send_swarm_reply"):
        monkeypatch.setattr(commands, name, AsyncMock(return_value=None))
    msg = SimpleNamespace(text=f"/swarm {command} اكتب تقريرا")
    await commands._try_swarm_command(msg, {}, None, None, "thread")
    commands._dispatch_auto_route.assert_not_awaited()
    commands._dispatch_swarm_from_chat.assert_not_awaited()
    assert commands._send_swarm_reply.await_args.args[-1] == (
        "عامل السرب «quiet» متوقف، ولتشغيله اضبط enabled على true في swarm_registry.json.")
