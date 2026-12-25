"""/health/ready answers inside the guard's probe, whatever its checks do.

The guard probes /health/ready with a 10 s timeout and restarts Kazma after
three probes that get no answer. The checks ran one after another, several
on the event loop: while Postgres was away on 2026-09-28 (a Docker Desktop
update) the settings, database, model-registry and provider checks each
waited on the pool, the probe timed out, and the guard restarted a Kazma
whose only problem was its database. The checks now run at once, each off
the loop and capped, so the probe gets an answer -- a 503 naming the
database -- and the guard can tell "down" from "its database is down".
"""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from kazma_ui import health

_CHECKS = ("check_config_store", "check_database", "check_swarm_engine",
           "check_model_registry", "check_agent_runner", "check_mcp",
           "check_cron", "check_schedulers", "check_llm_provider")


def _slow(name: str, seconds: float):
    component = name.removeprefix("check_")

    def check():
        time.sleep(seconds)
        return {"status": "ok", "component": component}

    return check


@pytest.fixture
def slow_checks(monkeypatch):
    def install(seconds: float, **overrides: float) -> None:
        for name in _CHECKS:
            monkeypatch.setattr(health, name, _slow(name, overrides.get(name, seconds)))
    return install


def _answer(coro) -> object:
    return asyncio.run(coro)


#: Checks inside at one moment that show they are not one after another: a
#: pool of threads has five at least, whatever the machine.
TOGETHER = 4


def _most_inside(monkeypatch, patience: float) -> tuple[int, object]:
    """The most checks inside at one moment, each staying until
    :data:`TOGETHER` are there or its *patience* ends; and the answer."""
    lock, enough = threading.Lock(), threading.Event()
    inside, most = [0], [0]

    def check(component: str):
        def run():
            with lock:
                inside[0] += 1
                most[0] = max(most[0], inside[0])
                if inside[0] >= TOGETHER:
                    enough.set()
            enough.wait(patience)
            with lock:
                inside[0] -= 1
            return {"status": "ok", "component": component}
        return run

    for name in _CHECKS:
        monkeypatch.setattr(health, name, check(name.removeprefix("check_")))
    resp = _answer(health._readiness())
    return most[0], resp


def test_the_checks_run_at_once(monkeypatch):
    most, resp = _most_inside(monkeypatch, 60.0)
    assert most >= TOGETHER and resp.status_code == 200


def test_a_hung_database_is_a_quick_503_naming_it(slow_checks, monkeypatch):
    # The pool waits 5 s per call while Postgres is away; the check is capped.
    slow_checks(0.05)
    away = threading.Event()

    def hung(component: str):
        return lambda: away.wait(60) and {"status": "ok", "component": component}

    monkeypatch.setattr(health, "check_database", hung("database"))
    monkeypatch.setattr(health, "check_config_store", hung("config_store"))

    async def probe():
        try:
            return await health._readiness()  # answered while both still hang
        finally:
            away.set()

    resp = asyncio.run(probe())
    assert resp.status_code == 503
    import json

    body = json.loads(resp.body)
    assert body["checks"]["database"]["status"] == "failed"
    assert "timed out" in body["checks"]["database"]["error"]


def test_a_volatile_settings_store_says_only_a_restart_clears_it(slow_checks, monkeypatch):
    """A boot while the database was away keeps the in-memory settings store
    for the life of the process; the guard must restart it, not ride it out."""
    import json

    slow_checks(0.01)
    monkeypatch.setattr(health, "check_config_store", lambda: {
        "status": "failed", "component": "config_store", "error": "VOLATILE",
        "restart_required": True,
    })
    resp = _answer(health._readiness())
    assert resp.status_code == 503
    assert json.loads(resp.body)["restart_required"] is True

    # A database that is merely away is an outage to ride out: no flag.
    slow_checks(0.01)
    monkeypatch.setattr(health, "check_database", lambda: {
        "status": "failed", "component": "database", "error": "timed out (3s)",
    })
    resp = _answer(health._readiness())
    assert resp.status_code == 503
    assert "restart_required" not in json.loads(resp.body)


def test_one_check_that_raises_fails_only_itself(slow_checks, monkeypatch):
    slow_checks(0.01)

    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr(health, "check_mcp", broken)
    resp = _answer(health._readiness())
    import json

    body = json.loads(resp.body)
    assert body["checks"]["mcp"]["status"] == "failed"
    assert resp.status_code == 200  # mcp is not critical


def test_control_checks_one_after_another_are_never_together(monkeypatch):
    async def sequential(*aws, **_kw):
        return [await aw for aw in aws]

    monkeypatch.setattr(health.asyncio, "gather", sequential)
    most, _resp = _most_inside(monkeypatch, 0.05)
    assert most == 1
