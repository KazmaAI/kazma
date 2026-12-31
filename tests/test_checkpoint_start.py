"""Chat steps stay in Postgres while the database is away."""

from __future__ import annotations

import asyncio
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core import agent_runner, checkpoints_pg, checkpoints_shared, process_exit, shutdown
from kazma_core.db import backend, pg_helpers, postgres_pool
from kazma_core.observability.correlation import current_turn_id
from kazma_gateway.stores import checkpoint
from kazma_ui import read_only_mode
from kazma_ui.app import KazmaAppBuilder


def _driver(name, state=None, module="psycopg"):
    return type(name, (Exception,), {"__module__": module, "sqlstate": state})()


@pytest.fixture
def stores(monkeypatch):
    pg, file = AsyncMock(return_value="postgres"), AsyncMock(return_value="sqlite")
    monkeypatch.setattr(checkpoints_pg, "open_postgres_checkpointer", pg)
    monkeypatch.setattr(checkpoints_shared, "get_shared_sqlite_saver", file)
    monkeypatch.setattr(checkpoints_shared, "retain_shared_checkpoints", Mock())
    monkeypatch.setattr(backend, "get_database_url", lambda: "")
    monkeypatch.setattr(pg_helpers, "use_postgres", lambda: True)
    return pg, file


@pytest.mark.parametrize("error", [
    _driver("OperationalError"), _driver("PoolTimeout", module="psycopg_pool"),
    _driver("OperationalError", "28P01"), postgres_pool.PostgresUnreachable(0, None, away=True),
], ids=["refused", "pool", "password", "away"])
@pytest.mark.parametrize("caller", ["server", "agent"])
async def test_postgres_answers_on_the_next_try(stores, monkeypatch, error, caller):
    pg, file = stores
    pg.side_effect = [error, "postgres"]
    if caller == "server":
        with pytest.raises(type(error)):
            await checkpoint.create_checkpointer()
        assert (await checkpoint.create_checkpointer())._saver == "postgres"
    else:
        agent = _agent(monkeypatch)
        before = current_turn_id()
        with pytest.raises(postgres_pool.PostgresUnreachable) as caught:
            await agent.run("one")
        assert caught.value.away and current_turn_id() == before
        assert agent._graph is agent._checkpointer is agent._checkpoint_conn is None
        assert await agent.run("two") == "postgres"
    file.assert_not_awaited()
    assert pg.await_count == 2


def _agent(monkeypatch):
    monkeypatch.setattr(backend, "is_postgres", lambda: True)
    monkeypatch.setattr("kazma_core.agent.graph_builder.build_supervisor_graph", lambda **kw: kw["checkpointer"])
    monkeypatch.setattr("kazma_core.agent.turn.run_agent_turn",
                        AsyncMock(side_effect=lambda **kw: SimpleNamespace(text=kw["graph"])))
    monkeypatch.setattr("kazma_core.agent.long_task.resolve_turn_budgets",
                        lambda _: {"recursion_limit": 4, "max_iterations": 5})
    monkeypatch.setattr("kazma_core.agent.nonstop.get_nonstop_config", lambda _: None)
    monkeypatch.setattr("kazma_core.safety.hitl.get_hitl_config", lambda _: {})
    monkeypatch.setattr("kazma_core.agent.task_runtime_config.task_runtime_enabled", lambda: False)
    agent = object.__new__(agent_runner.KazmaAgent)
    agent._graph_build_lock = asyncio.Lock()
    agent._graph = agent._checkpointer = agent._checkpoint_conn = None
    agent._thread_id = agent.system_prompt = "test"
    agent.llm = agent.authority = agent.tracer = agent.tools = agent._snapshot_recorder = Mock()
    agent.cost_breaker = Mock(should_halt=Mock(return_value=False))
    agent.config = SimpleNamespace(raw={})
    return agent


@pytest.mark.parametrize("error", [None, ImportError(), _driver("ProgrammingError", "42501")],
                         ids=["local", "package", "permission"])
async def test_sqlite_checkpoint_choices(stores, monkeypatch, error):
    pg, file = stores
    pg.side_effect = error
    agent = _agent(monkeypatch)
    monkeypatch.setattr(backend, "is_postgres", lambda: error is not None)
    monkeypatch.setattr(pg_helpers, "use_postgres", backend.is_postgres)
    assert (await checkpoint.create_checkpoint_manager(backend="sqlite"))._saver == "sqlite"
    pg.assert_not_awaited()
    assert (await checkpoint.create_checkpointer())._saver == "sqlite"
    assert await agent.run("test") == "sqlite"
    assert pg.await_count == (2 if error else 0)
    assert file.await_count == 3


@pytest.fixture
def builder(monkeypatch):
    builder = KazmaAppBuilder()
    builder.app = FastAPI()
    builder._server_lease = Mock()
    builder.agent = SimpleNamespace(connect_mcp_servers=AsyncMock(return_value=0), shutdown=AsyncMock())
    builder.gateway = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    builder._start_background_loops = Mock()
    builder._stop_background_loops = Mock()
    builder._setup_lifecycle_and_errors()
    monkeypatch.setattr("kazma_core.safety.hitl_gates.gate_registry_enabled", lambda: False)
    monkeypatch.setattr("kazma_core.lifecycle_notifier.notify_lifecycle", AsyncMock())
    monkeypatch.setattr("kazma_core.security.cloudflare_access.warm", Mock())
    monkeypatch.setattr("kazma_core.settings_snapshot.load_snapshot", lambda: None)
    return builder


async def test_a_broken_checkpoint_file_stops_nothing_else(stores, builder, monkeypatch):
    class Enough(BaseException):
        """Ends the start behind the chat state."""

    monkeypatch.setattr(pg_helpers, "use_postgres", lambda: False)
    stores[1].side_effect = OSError("the file cannot be opened")
    builder.gateway.start.side_effect = Enough
    with pytest.raises(Enough):
        await builder._on_startup()
    builder._start_background_loops.assert_called_once()
    builder.agent.connect_mcp_servers.assert_awaited_once()


def test_read_only_until_postgres_answers(stores, builder, monkeypatch):
    pg, file = stores
    pg.side_effect = _driver("PoolTimeout", module="psycopg_pool")
    file.side_effect = lambda *_: pytest.fail("opened the SQLite checkpoint file")
    # As in the server's own process: the stop's countdown to the process's end.
    monkeypatch.setattr(shutdown, "_stop_listeners", [process_exit._arm_exit_deadline])
    ended = Mock()
    monkeypatch.setattr(process_exit, "exit_after_fatal_error", ended)
    close = Mock()
    monkeypatch.setattr(postgres_pool, "reset_postgres_pool", close)
    restart = Event()
    create = read_only_mode.create_read_only_app
    monkeypatch.setattr(read_only_mode, "PROBE_EVERY_S", 0.05)
    monkeypatch.setattr(read_only_mode, "create_read_only_app",
                        lambda start: create(start, probe=lambda: True, on_back=restart.set))
    with TestClient(builder.app) as client:
        assert client.get("/health/live").json()["read_only"]
        assert client.post("/api/chat").json()["code"] == read_only_mode.CODE
        builder.gateway.start.assert_not_awaited()
        builder._start_background_loops.assert_not_called()
        builder.gateway.stop.assert_awaited_once()
        builder.agent.shutdown.assert_awaited_once()
        builder._stop_background_loops.assert_called_once()
        builder._server_lease.release.assert_called_once()
        close.assert_called_once()
        assert not shutdown.is_shutting_down()
        process_exit._deadline_thread.join(5)
        assert not process_exit._deadline_thread.is_alive() and not process_exit._deadline_armed.is_set()
        ended.assert_not_called()
        assert restart.wait(5)
