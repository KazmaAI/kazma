from __future__ import annotations

from contextvars import copy_context
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kazma_cli import swarm as cli
from kazma_core.swarm import SwarmTask, TaskType, WorkerConfig
from kazma_gateway.agent_handler import commands, swarm_dispatch as chat
from tests.test_swarm_owned_lifecycle import _engine
from kazma_core.swarm.task import TaskResult, WorkerResult
from kazma_gateway.routers.pipeline import create_pipeline_router
from kazma_ui.i18n import set_request_language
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
    (["quiet", "ghost", "auto"], [1, 2, 3]), (["a", "", "b"], [2]), (["all", "ghost"], [1, 2]),
    (["a", "b"], []), (["auto"], []), (["all"], []), (["*"], []),
])
def test_steps(page, names, bad):
    client, engine = page
    if names is None:
        dag = client.get("/api/pipelines/scaffold").json()
        names = [node["worker_name"] for node in dag["nodes"]]
        assert names == ["", ""]
        data = {"pattern": "pipeline", "workers": None, "task": "Work"}
        assert client.post("/api/swarm/dispatch", json=data).status_code == 400
    else:
        dag = {"nodes": [{"id": str(i), "worker_name": name, "task_description": "Work"}
                         for i, name in enumerate(names)]}
    check = client.post("/api/pipelines/validate", json=dag).json()
    meta = {"hitl_checkpoints": [1], "step_timeouts": list(range(10, 10 + len(names)))}
    payload = {"pattern": "pipeline", "workers": names, "task": "Work", "metadata": meta}
    run = client.post("/api/swarm/dispatch", json=payload)
    assert check["valid"] == (not bad), check
    if bad:
        engine.dispatch.assert_not_called()
        assert run.status_code == 404 and run.json()["dispatched"] == []
        assert run.json()["message"] == " ".join(check["errors"])
        context = copy_context()
        context.run(set_request_language, "ar")
        arabic = context.run(client.post, "/api/pipelines/validate", json=dag).json()["errors"]
        assert len(arabic) == len(bad) and all("المرحلة" in e for e in arabic)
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


@pytest.mark.parametrize("names", [["a", "ghost"], ["ALL"], ["Auto"], ["researcher", "coder"]])
async def test_direct_pipeline(saved, names):
    engine = _engine(None, "a")
    engine._routing_engine._semantic = AsyncMock(return_value=SimpleNamespace(reason="offline", detail=""))
    engine._routing_engine._score_worker = lambda *_: 1
    engine._dispatch_worker_by_name = AsyncMock(return_value=WorkerResult("a", "id", "success", "ok"))
    task = SwarmTask(prompt="Work", type=TaskType.PIPELINE, workers=names)
    result = await engine.dispatch(task)
    calls = [call.args[0] for call in engine._dispatch_worker_by_name.await_args_list]
    if "ghost" in names:
        assert not calls and "Step 2" in result.error
    else:
        assert calls == task.workers == (names if len(names) > 1 else ["a"])


@pytest.mark.parametrize("raw,prompt", [("a,,b", "Work on it"), ("a,b,", "Work on it"),
                                       ("a, b", "Work on it"), ("a, b", "اكتب تقريرا")])
async def test_command_positions(saved, monkeypatch, raw, prompt):
    monkeypatch.setattr(cli, "_do_dispatch", AsyncMock(return_value=0))
    await cli.cmd_pipeline("unused", [prompt], {"--workers": raw})
    assert cli._do_dispatch.await_args.kwargs["workers"] == (["a", "", "b"] if raw == "a,,b" else ["a", "b"])
    engine = _engine(None, "a", "b")
    engine._dispatch_worker_by_name = AsyncMock(return_value=WorkerResult("a", "id", "success", "ok"))
    monkeypatch.setattr("kazma_core.swarm.engine.get_swarm_engine", lambda: engine)
    monkeypatch.setattr(commands, "_command_claimed", AsyncMock(return_value=None))
    monkeypatch.setattr(chat, "_send_swarm_reply", AsyncMock())
    monkeypatch.setattr(chat, "_maybe_send_to_output_target", AsyncMock())
    msg = SimpleNamespace(text=f"/swarm pipeline {raw} {prompt}", platform="discord", context_metadata={})
    await commands._try_swarm_command(msg, {}, None, None, "thread")
    calls = engine._dispatch_worker_by_name.await_args_list
    if raw == "a, b":
        assert [call.args[:2] for call in calls] == [("a", prompt), ("b", prompt)]
    else:
        assert not calls and ("Step 2" if raw == "a,,b" else "Step 3") in chat._send_swarm_reply.await_args.args[4]
