from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import swarm
from kazma_core.swarm import SwarmTask, WorkerConfig, registry
from kazma_core.swarm.autoscaler import WorkerTemplate
from kazma_core.swarm.phonebook import WorkerPhonebook
from kazma_core.swarm.task import TaskResult, WorkerResult
from tests.test_swarm_ui_panel import _build_client
from kazma_ui.services import get_swarm_service
from kazma_gateway.agent_handler import commands, swarm_dispatch as chat
from tests._as_request import as_owner
from tests.test_swarm_owned_lifecycle import _engine, _inert as _inert, _ok

client = pytest.fixture(name="client")(_build_client)
OFF = "Worker 'quiet' is switched off — stop Kazma, set enabled to true in swarm_registry.json, then start Kazma again."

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
        assert (pool := scaler.spawn_by_name("quiet")) is None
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
    assert json.loads(validate({"nodes": [node]}).body)["errors"] == [f"Step 1. {OFF}"]

@pytest.mark.parametrize("path", ["dispatch", "workers", "workers/spawn", "workers/quiet/start"])
def test_page(saved, client, path):
    reply = client.post(f"/api/swarm/{path}", json={"name": "quiet", "workers": ["quiet"], "task": "work"})
    assert not saved.get("quiet").enabled
    assert reply.json()["message"] == OFF
    if path == "dispatch":
        assert reply.json()["code"] == "workers_switched_off"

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
    monkeypatch.setattr("kazma_core.swarm.engine.get_swarm_engine", lambda: _engine(None))
    for name in ("_command_claimed", "_dispatch_auto_route", "_dispatch_swarm_from_chat", "_send_swarm_reply"):
        monkeypatch.setattr(commands, name, AsyncMock(return_value=None))
    msg = SimpleNamespace(text=f"/swarm {command} اكتب تقريرا")
    await commands._try_swarm_command(msg, {}, None, None, "thread")
    commands._dispatch_auto_route.assert_not_awaited()
    commands._dispatch_swarm_from_chat.assert_not_awaited()
    assert commands._send_swarm_reply.await_args.args[-1] == (
        "عامل السرب «quiet» معطّل، أوقف كاظمه واضبط enabled على true في swarm_registry.json ثم شغّل كاظمه من جديد.")

async def test_bad_file(saved, monkeypatch, caplog):
    monkeypatch.setattr(registry, "_REGISTRY_SINGLETON", None)
    monkeypatch.setattr(registry, "WorkerRegistry", Mock(side_effect=PermissionError("private details")))
    engine = _engine(None, "awake")
    engine.get_worker("awake").dispatch = AsyncMock(return_value=_ok("awake"))
    monkeypatch.setattr("kazma_core.swarm.engine.get_swarm_engine", lambda: engine)
    monkeypatch.setattr(commands, "_command_claimed", AsyncMock(return_value=None))
    monkeypatch.setattr(commands, "_send_swarm_reply", AsyncMock())
    assert await commands._try_swarm_command(SimpleNamespace(text="/swarm status"), {}, None, None, "t")
    assert (await engine.dispatch(SwarmTask(prompt="work", workers=["awake"]))).status == "success"
    assert caplog.text.count("swarm_registry.json") == 2 and "PermissionError" in caplog.text and "private details" not in caplog.text

async def test_broadcast_and_backup(saved, monkeypatch):
    engine = _engine(None, "quiet", "awake")
    assert engine.worker_names == ["awake"]
    quiet = engine.get_worker("quiet")
    quiet.start = AsyncMock()
    await engine.start_all()
    assert not await engine.start_worker("quiet")
    quiet.start.assert_not_awaited()
    engine.get_worker("awake").dispatch = AsyncMock(return_value=_ok("awake"))
    result = await engine.broadcast(SwarmTask(prompt="work", workers=[]))
    assert [r.worker for r in result.worker_results] == ["awake"]
    monkeypatch.setattr(engine, "_dispatch_worker", AsyncMock(side_effect=AssertionError("ran")))
    result.worker_results[0].status = "error"
    _, attempts = await engine._execute_fallback_chain(result.worker_results[0], ["quiet"], prompt="work", context="")
    assert attempts[-1].error.endswith(OFF)

def test_registry_card(saved, client):
    from kazma_ui.i18n import TRANSLATIONS as words
    assert words["swarm.switched_off"]["ar"] == "معطّل" != words["swarm.cb_closed"]["ar"]
    html = client.get("/swarm").text
    assert 'id="worker-card-quiet"' in html
    assert 'data-worker="quiet" data-action="remove"' in html and "Switched off" in html
    assert client.delete("/api/swarm/workers/quiet").is_success and saved.get("quiet") is None

@pytest.mark.parametrize("pattern", ["pipeline", "consult"])
async def test_aggregate(saved, monkeypatch, pattern):
    reply = AsyncMock(return_value=True)
    monkeypatch.setattr(chat, "_send_swarm_reply", reply)
    monkeypatch.setattr(chat, "_maybe_send_to_output_target", AsyncMock())
    async def run(*args):
        saved.update("awake", enabled=False)
        rows = [WorkerResult("awake", "t", "success", "done"), WorkerResult("quiet", "t", "error", "", error=OFF)]
        if pattern == "consult":  # the refused one is left out: only the note says so
            return TaskResult("t", "success", rows[:1], aggregated_output="done")
        return TaskResult("t", "partial", rows, aggregated_output="done")
    monkeypatch.setattr(chat, "_wait_for_dispatch", run)
    msg = SimpleNamespace(platform="discord", context_metadata={"chat_id": "42"})
    await chat._dispatch_swarm_from_chat(msg, None, None, "t", _engine(None), ["awake", "quiet", "quiet"], "work", pattern)
    said = reply.await_args.args[4]
    assert said == f"done\n\n{OFF}" if pattern == "consult" else "done" in said and OFF in said

def test_yaml(saved):
    engine = swarm.SwarmEngine(swarm.SwarmConfig(enabled=True, workers=[WorkerConfig("quiet", "in_process")]))
    scaler = engine.get_autoscaler()
    scaler.register_template(WorkerTemplate(name="quiet"))
    assert (pool := scaler.spawn_by_name("quiet"))
    saved.update("quiet", metadata={"edited_yaml_worker": True})
    assert engine._resolve_worker("quiet") is None and registry.worker_refusal(pool.name, "work", engine) == OFF

async def test_special_names(saved, monkeypatch):
    engine = _engine(None)
    monkeypatch.setattr(swarm.UnifiedRouter, "route", AsyncMock(return_value=["generalist"]))
    for name in ("config", "generalist"):
        saved.register(registry.WorkerEntry(name=name, enabled=False))
    monkeypatch.setattr("kazma_core.swarm.engine.get_swarm_engine", lambda: engine)
    monkeypatch.setattr(commands, "_command_claimed", AsyncMock(return_value=None))
    monkeypatch.setattr(commands, "_handle_swarm_config_command", AsyncMock())
    monkeypatch.setattr(commands, "_send_swarm_reply", AsyncMock())
    monkeypatch.setattr(chat, "_send_swarm_reply", AsyncMock())
    monkeypatch.setattr(chat, "_dispatch_swarm_from_chat", AsyncMock())
    await chat._dispatch_auto_route(None, None, None, "t", engine, "work")
    await commands._try_swarm_command(SimpleNamespace(text="/swarm config"), {}, None, None, "t")
    assert (commands._handle_swarm_config_command.await_count, engine.get_worker("generalist")) == (1, None)

def test_partial_page(saved, client):
    engine = get_swarm_service().resolve_engine()
    engine.add_worker(WorkerConfig("awake", "in_process")).dispatch = AsyncMock(return_value=_ok("awake"))
    data = client.post("/api/swarm/dispatch", json={"workers": ["awake", "quiet"], "task": "اكتب"}).json()
    assert data["dispatched"] == ["awake"] and data["message"] == OFF and data["off"] == ["quiet"]
    from kazma_ui.i18n import t
    assert "معطّل" in t("swarm.workers_switched_off", "ar", names="quiet")
    engine.add_worker(WorkerConfig("quiet", "in_process"))._running = True
    assert get_swarm_service().is_started()
    assert client.post("/api/swarm/start").json()["worker_count"] == 1

def test_pipeline_positions(saved, client):
    engine = get_swarm_service().resolve_engine()
    saved.register(registry.WorkerEntry("first", enabled=False))
    for name in ("gate", "last"):
        engine.add_worker(WorkerConfig(name, "in_process"))
    engine.dispatch = AsyncMock(side_effect=AssertionError("pipeline ran"))
    data = client.post("/api/swarm/dispatch", json={"pattern": "pipeline", "task": "work",
        "workers": ["first", "gate", "last"], "metadata": {"hitl_checkpoints": [2], "step_timeouts": [2, 3, 4]}})
    engine.dispatch.assert_not_called()
    assert data.status_code == 404 and "first" in data.json()["message"] and not data.json()["dispatched"]
