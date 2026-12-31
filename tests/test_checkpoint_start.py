"""Chat steps stay in Postgres while the database is away."""

from __future__ import annotations

import asyncio
import logging
import time
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core import agent_runner, checkpoints_pg, checkpoints_shared, shutdown
from kazma_core import config_availability as ca
from kazma_core.db import availability, backend, pg_helpers, postgres_pool
from kazma_core.observability.correlation import current_turn_id
from kazma_gateway.stores import checkpoint
from kazma_ui import read_only_mode
from kazma_ui.app import KazmaAppBuilder, create_app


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


class Enough(BaseException):
    """Stop at the schema check or the gateway, whichever comes first."""


@pytest.fixture
def builder(monkeypatch):
    builder = KazmaAppBuilder()
    builder.app = FastAPI()
    builder._server_lease = Mock()
    builder.agent = SimpleNamespace(connect_mcp_servers=AsyncMock(return_value=0), shutdown=AsyncMock())
    builder.gateway = SimpleNamespace(start=AsyncMock(side_effect=Enough), stop=AsyncMock())
    builder._start_background_loops = Mock()
    builder._stop_background_loops = Mock()
    builder._setup_lifecycle_and_errors()
    builder.swarm_manager = Mock()
    builder.swarm_manager.engine.arm_pending_checkpoint_timeouts = AsyncMock(return_value=0)
    monkeypatch.setattr("kazma_core.db.pg_backup.pg_backup_enabled", Mock(side_effect=Enough))
    monkeypatch.setattr("kazma_core.container_engine.watch_engine_setting", Mock())
    monkeypatch.setattr("kazma_core.spaces.departure_ends.install", Mock())
    monkeypatch.setattr("kazma_core.observability.ops_alerts.bind_server_loop", Mock())
    monkeypatch.setattr(shutdown, "install_shutdown_signal_hooks", Mock())
    monkeypatch.setattr("kazma_core.safety.hitl_gates.gate_registry_enabled", lambda: False)
    monkeypatch.setattr("kazma_core.lifecycle_notifier.notify_lifecycle", AsyncMock())
    monkeypatch.setattr("kazma_core.security.cloudflare_access.warm", Mock())
    return builder


@pytest.fixture
def waiting(monkeypatch, tmp_path):
    monkeypatch.setenv(ca.BOOT_STATUS_ENV, str(tmp_path / "boot.json"))
    monkeypatch.setenv("KAZMA_READ_ONLY_START", "1")
    monkeypatch.setattr("kazma_core.settings_snapshot.has_snapshot", lambda: True)
    monkeypatch.setattr(availability, "cached_reason", lambda: None)
    reports, sleeps = [], []
    monkeypatch.setattr(ca, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), time=time.time))
    loop_thread = get_ident()

    def report(state, **kwargs):
        assert get_ident() != loop_thread
        reports.append(state)
        return True

    async def pause(seconds):
        assert len(sleeps) < 10 and seconds == ca.BOOT_RETRY_S
        sleeps.append(seconds)

    monkeypatch.setattr(ca, "write_boot_status", report)
    monkeypatch.setattr(asyncio, "sleep", pause)
    return reports, sleeps


async def test_start_waits_for_chat_steps(stores, builder, waiting):
    stores[0].side_effect = [_driver("OperationalError"), _driver("PoolTimeout", module="psycopg_pool"), "postgres"]
    with pytest.raises(Enough):
        await builder._on_startup()
    assert waiting == (["database", "database", None], [ca.BOOT_RETRY_S] * 2)
    assert builder._checkpointer._saver == "postgres"
    builder._start_background_loops.assert_called_once()
    builder.agent.connect_mcp_servers.assert_awaited_once()
    stores[1].assert_not_awaited()


async def test_a_broken_checkpoint_file_stops_nothing_else(stores, builder, monkeypatch):
    monkeypatch.setattr(pg_helpers, "use_postgres", lambda: False)
    stores[1].side_effect = OSError("the file cannot be opened")
    with pytest.raises(Enough):
        await builder._on_startup()
    builder._start_background_loops.assert_called_once()
    builder.agent.connect_mcp_servers.assert_awaited_once()
    builder.gateway.start.assert_awaited_once()


def _nothing_started(builder):
    builder.swarm_manager.engine.arm_pending_checkpoint_timeouts.assert_not_awaited()
    builder._start_background_loops.assert_not_called()
    builder.agent.connect_mcp_servers.assert_not_awaited()
    builder.gateway.start.assert_not_awaited()
    assert builder._checkpointer is None


@pytest.mark.parametrize("case", ["outage", "password", "wrong_database", "budget"])
async def test_wait_ends_this_start(stores, builder, waiting, monkeypatch, case, caplog):
    error = _driver("OperationalError", "28P01" if case == "password" else None)
    stores[0].side_effect = [error] * 8
    limit = read_only_mode.READ_ONLY_AFTER_S
    expected = read_only_mode.ReadOnlyStart
    if case == "wrong_database":
        monkeypatch.setattr(availability, "cached_reason", lambda: availability.WRONG)
        limit = 0
    if case == "budget":
        monkeypatch.delenv(ca.BOOT_STATUS_ENV)
        monkeypatch.setattr(ca, "BOOT_WAIT_S", ca.BOOT_RETRY_S)
        limit, expected = ca.BOOT_WAIT_S, type(error)
    with pytest.raises(expected):
        async with builder.app.router.lifespan_context(builder.app):
            pytest.fail("served during an outage")
    assert sum(waiting[1]) == limit
    if expected is read_only_mode.ReadOnlyStart:
        assert "ending this start" in caplog.text.lower()
    _nothing_started(builder)
    stores[1].assert_not_awaited()
    builder.gateway.stop.assert_not_awaited()
    builder.agent.shutdown.assert_not_awaited()
    builder._stop_background_loops.assert_not_called()
    builder._server_lease.release.assert_not_called()
    assert not shutdown.is_shutting_down()


async def test_read_only_off_waits_under_the_guard(stores, builder, waiting, monkeypatch, caplog):
    monkeypatch.setenv("KAZMA_READ_ONLY_START", "0")
    monkeypatch.setattr(ca, "BOOT_WAIT_S", ca.BOOT_RETRY_S)
    stores[0].side_effect = [_driver("OperationalError")] * 8 + ["postgres"]
    with caplog.at_level(logging.INFO, logger=ca.__name__), pytest.raises(Enough):
        await builder._on_startup()
    assert sum(waiting[1]) > read_only_mode.READ_ONLY_AFTER_S
    assert [r.levelname for r in caplog.records if r.name == ca.__name__] == ["WARNING", "INFO", "INFO"]
    assert builder._checkpointer._saver == "postgres"
    stores[1].assert_not_awaited()


@pytest.mark.parametrize("phase", ["open", "sleep"])
async def test_stop_interrupts_start(stores, builder, waiting, monkeypatch, phase):
    before = asyncio.all_tasks()

    async def stop(*args, **kwargs):
        shutdown.signal_shutdown()
        await asyncio.wait_for(asyncio.Event().wait(), 2)

    stores[0].side_effect = stop if phase == "open" else [_driver("OperationalError")]
    if phase == "sleep":
        monkeypatch.setattr(asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await builder._on_startup()
    _nothing_started(builder)
    stores[1].assert_not_awaited()
    assert asyncio.all_tasks() == before


@pytest.mark.parametrize("problem", [None, OSError("close failed")], ids=["closes", "fails"])
async def test_unclaimed_store_closes(stores, builder, monkeypatch, problem):
    close = AsyncMock(side_effect=problem)
    stores[0].return_value = SimpleNamespace(conn=SimpleNamespace(close=close))
    monkeypatch.setattr("kazma_core.container_engine.watch_engine_setting", Mock(side_effect=AttributeError))
    with pytest.raises(Enough):
        await builder._on_startup()
    close.assert_awaited_once()
    assert builder._checkpointer is None
    builder.gateway.start.assert_awaited_once()


def test_read_only_until_postgres_answers(monkeypatch):
    restart = Event()
    create = read_only_mode.create_read_only_app
    monkeypatch.setattr(read_only_mode, "PROBE_EVERY_S", 0.05)
    monkeypatch.setattr("kazma_core.settings_snapshot.load_snapshot", lambda: None)
    monkeypatch.setattr("kazma_core.settings_snapshot.has_snapshot", lambda: True)
    monkeypatch.setenv("KAZMA_READ_ONLY_START", "1")
    monkeypatch.setattr(KazmaAppBuilder, "build", lambda self: read_only_mode.read_only_after(60, since=1))
    monkeypatch.setattr(read_only_mode, "create_read_only_app",
                        lambda start: create(start, probe=lambda: True, on_back=restart.set))
    with TestClient(create_app()) as client:
        assert client.get("/health/live").json()["read_only"]
        assert client.post("/api/chat").json()["code"] == read_only_mode.CODE
        assert restart.wait(5)
