from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from kazma_core.swarm import SwarmTask, TaskType, WorkerConfig
from kazma_core.swarm.task import TaskResult
from kazma_gateway.routers.pipeline import create_pipeline_router
from kazma_ui.services import get_swarm_service
from tests.test_swarm_ui_panel import _build_client
from tests.test_switched_off_worker_stays_off import saved as saved, _inert as _inert


@pytest.fixture
def page(saved):
    client = _build_client()
    client.app.include_router(create_pipeline_router())
    engine = get_swarm_service().resolve_engine()
    for name in ("a", "b"):
        engine.add_worker(WorkerConfig(name, "in_process"))
    engine.dispatch = AsyncMock(return_value=TaskResult("fake", "success"))
    return client, engine


@pytest.mark.parametrize("names,bad", [
    (None, [1, 2]), (["auto", "auto", "a"], [1, 2]), (["quiet", "a"], [1]),
    (["ghost", "a"], [1]), (["a", "quiet", "b"], [2]), (["a", "b", "ghost"], [3]),
    (["a", "", "b"], [2]), (["all", "ghost"], [1, 2]),
    (["a", "b"], []), (["auto"], []), (["all"], []), (["*"], []),
])
def test_steps(page, names, bad):
    client, engine = page
    if names is None:
        dag = client.get("/api/pipelines/scaffold").json()
        names = [node["worker_name"] for node in dag["nodes"]]
        assert names == ["", ""]
    else:
        dag = {"nodes": [{"id": str(i), "worker_name": name, "task_description": "Work"}
                         for i, name in enumerate(names)]}
    check = client.post("/api/pipelines/validate", json=dag).json()
    meta = {"hitl_checkpoints": [1], "step_timeouts": list(range(10, 10 + len(names)))}
    run = client.post("/api/swarm/dispatch", json={
        "pattern": "pipeline", "workers": names, "task": "Work", "metadata": meta,
    })
    assert check["valid"] == (not bad), check
    if bad:
        engine.dispatch.assert_not_called()
        assert run.status_code == 404 and run.json()["dispatched"] == []
        assert run.json()["message"] == " ".join(check["errors"])
        for step, error in zip(bad, check["errors"], strict=True):
            assert f"Step {step}" in error
            name = names[step - 1]
            if name in ("", "auto"):
                assert "choose a worker" in error.lower() and "auto" not in error
            else:
                assert name in error
    else:
        assert run.is_success, run.text
        task = engine.dispatch.await_args.args[0]
        assert task.workers == (["a", "b"] if names in (["all"], ["*"]) else names)
        assert all(task.metadata[k] == v for k, v in meta.items())


@pytest.mark.parametrize("name", ["quiet", "ghost", "coder"])
def test_retry(page, monkeypatch, name):
    from kazma_ui.swarm_panel import task_actions

    client, engine = page
    names = ["researcher", name] if name == "coder" else ["a", name]
    task = SwarmTask(prompt="Work", type=TaskType.PIPELINE, workers=names, status="failed",
                     metadata={"hitl_checkpoints": [1], "step_timeouts": [10, 20]})
    monkeypatch.setattr(task_actions, "task_refusal", lambda *_: None)
    monkeypatch.setattr(task_actions, "_dispatch", AsyncMock())
    engine._task_history[task.id] = task
    result = client.post(f"/api/swarm/tasks/{task.id}/retry")
    if name == "coder":
        assert result.is_success and task_actions._dispatch.await_args.args[1].workers == task.workers
        return
    task_actions._dispatch.assert_not_called()
    assert result.status_code == 400 and "Step 2" in result.json()["message"]
    assert task.workers == ["a", name]
    assert task.metadata == {"hitl_checkpoints": [1], "step_timeouts": [10, 20]}


def test_null(page):
    data = {"pattern": "pipeline", "workers": None, "task": "Work"}
    assert page[0].post("/api/swarm/dispatch", json=data).status_code == 400


def test_arabic_page(page, monkeypatch):
    from kazma_ui import i18n

    monkeypatch.setattr(i18n, "current_language", lambda: "ar")
    client, _ = page
    nodes = [{"id": name, "worker_name": name, "task_description": "English"}
             for name in ("quiet", "ghost", "auto")]
    errors = client.post("/api/pipelines/validate", json={"nodes": nodes}).json()["errors"]
    assert len(errors) == 3 and all("المرحلة" in e for e in errors)


async def test_direct_pipeline(saved):
    from tests.test_swarm_owned_lifecycle import _engine, _ok

    engine = _engine(None, "a")
    worker = engine.get_worker("a")
    worker.dispatch = AsyncMock(return_value=_ok("a"))
    result = await engine.dispatch(SwarmTask(prompt="Work", type=TaskType.PIPELINE, workers=["a", "ghost"]))
    worker.dispatch.assert_not_called()
    assert "Step 2" in result.error
    task = SwarmTask(prompt="Work", type=TaskType.PIPELINE, workers=["all"])
    await engine.dispatch(task)
    assert task.workers == ["a"]


@pytest.mark.parametrize("raw,expected", [("a,,b", ["a", "", "b"]), ("a,b,", ["a", "b"])])
async def test_command_positions(saved, monkeypatch, raw, expected):
    from types import SimpleNamespace

    from kazma_cli import swarm as cli
    from kazma_gateway.agent_handler import commands
    from tests.test_swarm_owned_lifecycle import _engine

    monkeypatch.setattr(cli, "_do_dispatch", AsyncMock(return_value=0))
    await cli.cmd_pipeline("unused", ["Work"], {"--workers": raw})
    assert cli._do_dispatch.await_args.kwargs["workers"] == expected
    monkeypatch.setattr("kazma_core.swarm.engine.get_swarm_engine", lambda: _engine(None, "a", "b"))
    monkeypatch.setattr(commands, "_command_claimed", AsyncMock(return_value=None))
    monkeypatch.setattr(commands, "_dispatch_swarm_from_chat", AsyncMock())
    msg = SimpleNamespace(text=f"/swarm pipeline {raw} Work on it")
    await commands._try_swarm_command(msg, {}, None, None, "thread")
    assert commands._dispatch_swarm_from_chat.await_args.kwargs["workers"] == expected
    assert commands._dispatch_swarm_from_chat.await_args.kwargs["task"] == "Work on it"
