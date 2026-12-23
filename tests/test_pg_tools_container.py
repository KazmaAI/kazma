"""A container's pg_dump and pg_restore are used only on the address's own server.

With no client tools on the machine, ``pg_bridge`` runs them by
``docker exec`` in ``KAZMA_DB_CONTAINER``, or in ``kazma-db`` when nothing
names one, and signs in to ``localhost`` there. Nothing asked whether that
container ran the server ``KAZMA_DATABASE_URL`` names. On a host with
another install's ``kazma-db``, a dump took that install's rows, and a
restore cleaned and reloaded its database (the image trusts a sign-in from
inside). The two servers are now compared before any tool runs.
"""

from __future__ import annotations

import os
import subprocess

import pytest
from kazma_core.db import availability
from kazma_core.migration import pg_bridge

DSN = "postgresql://kazma:s3cret@db.example.test:5433/kazma"
TOOL = ["docker", "exec", "-i", "kazma-db"]


@pytest.fixture
def container(monkeypatch):
    """What runs in the container: its psql answers *started*, and the rest is recorded."""
    pytest.importorskip("psycopg")
    ran: list[list[str]] = []
    state = {"started": "1", "ours": "1"}

    def run(cmd, *, what, timeout, **kwargs):
        ran.append(list(cmd))
        assert "s3cret" not in " ".join(cmd)
        if what == "psql":
            return subprocess.CompletedProcess(cmd, 0 if state["started"] else 2, state["started"].encode() + b"\n", b"")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(pg_bridge, "_run_bounded", run)
    monkeypatch.setattr(pg_bridge, "resolve_pg_dump", lambda: [*TOOL, "pg_dump"])
    monkeypatch.setattr(pg_bridge, "resolve_pg_restore", lambda: [*TOOL, "pg_restore"])
    monkeypatch.setattr(pg_bridge, "_create_kazma_functions", lambda _dsn: None)
    monkeypatch.setattr(pg_bridge, "_close_kazma_functions", lambda *_a: None)
    monkeypatch.setattr(availability, "same_server_now", lambda dsn, ask: ask("WHEN").strip() == state["ours"])
    state["ran"] = ran
    return state


def _tools_run(ran: list[list[str]]) -> list[str]:
    return [next(word for word in cmd if word in ("psql", "pg_dump", "pg_restore")) for cmd in ran]


def _both(tmp_path):
    dump = tmp_path / "in.dump"
    dump.write_bytes(b"PGDMP")
    return [("pg_dump", lambda: pg_bridge.dump_database(DSN, tmp_path / "out.dump")),
            ("pg_restore", lambda: pg_bridge.restore_database(dump, DSN))]


def test_the_containers_tool_runs_when_it_is_the_same_server(container, tmp_path):
    for tool, act in _both(tmp_path):
        container["ran"].clear()
        act()
        assert _tools_run(container["ran"]) == ["psql", tool]


@pytest.mark.parametrize("answer", ["2", ""])
def test_another_servers_container_is_refused_before_any_tool_runs(answer, container, tmp_path):
    """Another start time, or none told: refused, with the container named."""
    container["started"] = answer
    for _tool, act in _both(tmp_path):
        container["ran"].clear()
        with pytest.raises(pg_bridge.PgBridgeError, match="kazma-db") as refused:
            act()
        assert "KAZMA_DB_CONTAINER" in str(refused.value) and "s3cret" not in str(refused.value)
        assert _tools_run(container["ran"]) == ["psql"]


def test_a_tool_of_this_machine_is_asked_nothing(container, monkeypatch, tmp_path):
    """It signs in to the address itself."""
    monkeypatch.setattr(pg_bridge, "resolve_pg_dump", lambda: ["pg_dump"])
    pg_bridge.dump_database(DSN, tmp_path / "out.dump")
    assert _tools_run(container["ran"]) == ["pg_dump"]
    assert "db.example.test" in container["ran"][0]


def test_no_container_is_asked_when_none_is_named(monkeypatch):
    """``KAZMA_DB_CONTAINER=-``: Docker is never started, and the reason says so."""
    monkeypatch.setattr(pg_bridge.shutil, "which", lambda _name: None)
    monkeypatch.setattr(pg_bridge, "_installed_tool", lambda _tool: None)
    monkeypatch.setattr(pg_bridge.subprocess, "run", lambda *_a, **_k: pytest.fail("a process was started"))
    monkeypatch.setenv("KAZMA_DB_CONTAINER", pg_bridge.NO_CONTAINER)
    for resolve in (pg_bridge.resolve_pg_dump, pg_bridge.resolve_pg_restore):
        with pytest.raises(pg_bridge.PgToolNotFound, match="KAZMA_DB_CONTAINER=-"):
            resolve()


@pytest.mark.postgres
def test_a_server_is_known_by_its_start_and_another_is_not_it():
    """On a real server, asked by a second connection as the container's psql would be."""
    psycopg = pytest.importorskip("psycopg")
    dsn = os.environ.get("KAZMA_DATABASE_URL", "")
    if not dsn or os.environ.get("KAZMA_TEST_ALLOW_REAL_DB") != "1":
        pytest.skip("needs a throwaway Postgres (KAZMA_DATABASE_URL + KAZMA_TEST_ALLOW_REAL_DB=1)")

    def ask(sql: str) -> str:
        # Another time zone and date style: the answer must not depend on them.
        with psycopg.connect(dsn, options="-c timezone=Asia/Kuwait -c datestyle=German") as conn:
            return str(conn.execute(sql).fetchone()[0]) + "\n"

    assert availability.same_server_now(dsn, ask)
    assert not availability.same_server_now(dsn, lambda _sql: "20200101000000000000")
    assert not availability.same_server_now(dsn, lambda _sql: "")
