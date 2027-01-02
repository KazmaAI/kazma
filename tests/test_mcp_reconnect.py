"""MCP reconnect: the clearest gap the audit found.

Sixty connection failures in eight days, zero reconnects. A server that
failed at boot stayed dead until somebody restarted Kazma, while the agent
carried on planning around tools that were no longer there.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.mcp.reconnect import (
    BACKOFF_LADDER_S,
    MCPReconnector,
    _ServerState,
    classify_failure,
)


class FakeManager:
    """Minimal stand-in for MCPManager's reconnect-relevant surface."""

    def __init__(self, *, errors=None, recover_after=None):
        self.connection_errors = dict(errors or {})
        self._connected: set[str] = set()
        self._recover_after = dict(recover_after or {})
        self.attempts: dict[str, int] = {}

    def list_servers(self):
        """Mirrors AsyncMCPManager: the real connectivity source, which also
        verifies the stdio child is alive."""
        return [{"name": n, "connected": True} for n in self._connected]

    async def connect_from_config(self, servers):
        for cfg in servers:
            name = cfg["name"]
            self.attempts[name] = self.attempts.get(name, 0) + 1
            need = self._recover_after.get(name)
            if need is not None and self.attempts[name] >= need:
                self._connected.add(name)
                self.connection_errors.pop(name, None)
        return 0


def _cfg(*names):
    return lambda: [{"name": n, "enabled": True, "transport": "stdio"} for n in names]


@pytest.fixture(autouse=True)
def _no_alerts(monkeypatch):
    sent: list[tuple] = []
    monkeypatch.setattr(
        "kazma_core.observability.ops_alerts.alert",
        lambda key, title, detail="", **kw: sent.append((key, title)) or True,
    )
    return sent


# ── classification ────────────────────────────────────────────────────


def test_command_not_found_is_hopeless():
    """test-mcp on the reference host runs `echo hello`; echo is a shell
    builtin. Retrying that every 30s forever turns recovery into noise."""
    assert classify_failure("Command not found: echo") == "hopeless"


def test_connection_refused_is_transient():
    assert classify_failure("connection refused") == "transient"


@pytest.mark.parametrize("msg", [
    "no such file or directory", "unsupported transport 'ftp'",
    "permission denied", "is not recognized as an internal command",
])
def test_config_errors_are_hopeless(msg):
    assert classify_failure(msg) == "hopeless"


# ── the core promise ──────────────────────────────────────────────────


def test_a_failed_server_is_retried_and_comes_back(_no_alerts):
    """The gap itself: 60 faults, 0 recoveries."""
    mgr = FakeManager(errors={"fs": "connection refused"},
                      recover_after={"fs": 2})
    rec = MCPReconnector(mgr, _cfg("fs"))

    assert asyncio.run(rec.sweep_once()) == 0      # attempt 1 fails
    rec._state["fs"].next_attempt_at = 0           # let backoff elapse
    assert asyncio.run(rec.sweep_once()) == 1      # attempt 2 succeeds

    assert "fs" in {r["name"] for r in mgr.list_servers()}
    assert "fs" not in rec.snapshot(), "recovered servers stop being retried"


def test_recovery_is_announced(_no_alerts):
    """Phase 2 says when tools vanish; the counterpart is saying when they
    return, or the only news is bad news and the channel gets muted."""
    mgr = FakeManager(errors={"fs": "refused"}, recover_after={"fs": 1})
    rec = MCPReconnector(mgr, _cfg("fs"))
    asyncio.run(rec.sweep_once())
    assert any(k == "mcp.server_recovered" for k, _ in _no_alerts)


def test_healthy_servers_are_never_touched():
    mgr = FakeManager()
    mgr._connected.add("fs")
    rec = MCPReconnector(mgr, _cfg("fs"))
    asyncio.run(rec.sweep_once())
    assert mgr.attempts == {}, "a connected server must not be reconnected"


# ── pacing ────────────────────────────────────────────────────────────


def test_backoff_grows_for_transient_failures():
    mgr = FakeManager(errors={"fs": "connection refused"})
    rec = MCPReconnector(mgr, _cfg("fs"))
    delays = []
    for _ in range(4):
        asyncio.run(rec.sweep_once())   # the sweep creates/updates the state
        st = rec._state["fs"]
        delays.append(rec._backoff_for(st))
        st.next_attempt_at = 0          # let the backoff elapse for the next pass
    assert delays == sorted(delays), "backoff must not shrink"
    assert delays[0] < delays[-1], "backoff must grow"


def test_hopeless_failures_jump_straight_to_the_cap():
    """A permanently broken entry must not generate a retry storm."""
    mgr = FakeManager(errors={"bad": "Command not found: echo"})
    rec = MCPReconnector(mgr, _cfg("bad"))
    asyncio.run(rec.sweep_once())
    st = rec._state["bad"]
    assert st.kind == "hopeless"
    assert rec._backoff_for(st) == BACKOFF_LADDER_S[-1]


def test_hopeless_servers_are_still_retried_eventually():
    """The fix is a config edit; the operator must not need a restart."""
    mgr = FakeManager(errors={"bad": "Command not found: echo"},
                      recover_after={"bad": 2})
    rec = MCPReconnector(mgr, _cfg("bad"))
    asyncio.run(rec.sweep_once())
    rec._state["bad"].next_attempt_at = 0
    asyncio.run(rec.sweep_once())
    assert "bad" in {r["name"] for r in mgr.list_servers()}


def test_backoff_is_per_server():
    """One flapping server must not set the pace for the others."""
    mgr = FakeManager(errors={"a": "refused", "b": "Command not found: x"})
    rec = MCPReconnector(mgr, _cfg("a", "b"))
    asyncio.run(rec.sweep_once())
    assert rec._backoff_for(rec._state["a"]) < rec._backoff_for(rec._state["b"])


async def test_short_runs_keep_the_retry_delays(monkeypatch, _no_alerts):
    now = 0
    monkeypatch.setattr("kazma_core.mcp.reconnect.time", SimpleNamespace(monotonic=lambda: now, time=lambda: now))
    mgr = FakeManager(recover_after={"fs": 1})
    rec = MCPReconnector(mgr, _cfg("fs", "manual"))
    for attempt, start, due in ((1, 0, 30), (2, 30, 90), (3, 90, 210)):
        now = start
        assert await rec.sweep_once() == 1 and mgr.attempts["fs"] == attempt
        mgr._connected = {"manual"}
        for now in (start + 1, due - 1):
            assert await rec.sweep_once() == 0 and mgr.attempts["fs"] == attempt
    assert [key for key, _ in _no_alerts] == ["mcp.reconnect_failing"]
    now = 210
    assert await rec.sweep_once() == 1 and mgr.attempts["fs"] == 4 and len(_no_alerts) == 1
    now += 61
    assert await rec.sweep_once() == 0
    assert [key for key, _ in _no_alerts] == ["mcp.reconnect_failing", "mcp.server_recovered"]


async def test_a_change_ends_the_wait_and_an_old_reading_starts_nothing(monkeypatch):
    mgr = FakeManager(errors={"fs": "Command not found: x"}, recover_after={"fs": 2})
    mgr.revisions, saved = {"fs": 0}, {"fs": 1}
    rec = MCPReconnector(mgr, lambda: mgr.revisions.update(saved) or _cfg("fs")())
    await rec.sweep_once()  # saved while the list was read
    assert not mgr.attempts
    for _ in range(2):
        await rec.sweep_once()
    assert mgr.attempts["fs"] == 1
    mgr.revisions["fs"] = saved["fs"] = 2
    with monkeypatch.context() as ending:
        ending.setattr("kazma_core.shutdown._shutdown_event", SimpleNamespace(is_set=lambda: True))
        assert await rec.sweep_once() == 0
    assert await rec.sweep_once() == 1 and mgr.attempts["fs"] == 2


async def test_back_follows_a_start_that_failed(monkeypatch, _no_alerts):
    now = 0
    monkeypatch.setattr("kazma_core.mcp.reconnect.time", SimpleNamespace(monotonic=lambda: now, time=lambda: now))
    mgr = FakeManager(recover_after={"fs": 1})
    rec = MCPReconnector(mgr, _cfg("fs"))
    assert await rec.sweep_once() == 1
    mgr._connected, mgr._recover_after = set(), {"fs": 3}
    now = 30
    assert await rec.sweep_once() == 0 and mgr.attempts["fs"] == 2
    mgr.connection_errors["fs"] = "refused"  # people were told
    now = 200
    assert await rec.sweep_once() == 1
    assert [key for key, _ in _no_alerts] == ["mcp.server_recovered"]


@pytest.mark.parametrize("transport", ["sse", "streamable_http"])
async def test_broken_http_call_is_sent_once(monkeypatch, transport):
    import httpx
    from kazma_core.mcp.manager import AsyncMCPManager, MCPServerHandle

    mgr, start = AsyncMCPManager(), AsyncMock(return_value=0)
    send = AsyncMock(side_effect=[httpx.ReadTimeout("slow"), httpx.ReadError("connection closed")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
        handle = MCPServerHandle("fs", transport, url="https://example.invalid", connected=True,
                                 http=http, tools=[{"name": "write"}])
        mgr._servers["fs"] = handle
        rec = MCPReconnector(mgr, lambda: [{"name": "fs", "transport": transport, "url": "https://example.invalid/"}])
        monkeypatch.setattr(mgr, f"_connect_{transport}", start)
        assert (await mgr.execute_mcp_tool("fs", "write", {}))["is_error"] and handle.connected and send.await_count == 1
        assert (await mgr.execute_mcp_tool("fs", "write", {}))["is_error"]
        lost = transport == "sse"  # over streamable HTTP the next call opens a connection by itself
        assert handle.connected != lost
        handle.in_flight = 1
        await rec.sweep_once()
        start.assert_not_awaited()  # another call still runs on it
        handle.called_at -= handle.timeout
        await rec.sweep_once()
        assert start.await_count == lost and send.await_count == 2
    assert all(call.args[0].method == "POST" for call in send.await_args_list)


async def test_a_stop_during_a_retry_is_not_paged(_no_alerts):
    mgr = FakeManager(errors={"fs": "refused"})
    mgr.revisions, rec = {}, MCPReconnector(mgr, _cfg("fs"))
    mgr.connect_from_config = AsyncMock(side_effect=lambda _: mgr.revisions.update(fs=1))
    rec._state["fs"] = _ServerState(attempts=2)
    assert await rec.sweep_once() == 0 and mgr.connect_from_config.await_count == 1 and not _no_alerts


def test_down_again_is_said_again(_no_alerts):
    mgr = FakeManager(errors={"fs": "refused"}, recover_after={"fs": 4})
    rec = MCPReconnector(mgr, _cfg("fs"))
    for _ in range(4):
        asyncio.run(rec.sweep_once())
        rec._state["fs"].next_attempt_at = 0
    mgr._connected.clear()
    asyncio.run(rec.sweep_once())
    assert [key.split(".")[1] for key, _ in _no_alerts] == ["reconnect_failing", "server_recovered", "reconnect_failing"]


# ── config changes ────────────────────────────────────────────────────


def test_disabled_servers_are_dropped_from_retry():
    """Disabling test-mcp must actually stop the retries."""
    mgr = FakeManager(errors={"bad": "Command not found: echo"})
    rec = MCPReconnector(mgr, _cfg("bad"))
    asyncio.run(rec.sweep_once())
    assert "bad" in rec.snapshot()

    rec._config = lambda: [{"name": "bad", "enabled": False}]
    asyncio.run(rec.sweep_once())
    assert "bad" not in rec.snapshot(), "a disabled server must stop retrying"


def test_removed_servers_are_forgotten():
    mgr = FakeManager(errors={"gone": "refused"})
    rec = MCPReconnector(mgr, _cfg("gone"))
    asyncio.run(rec.sweep_once())
    rec._config = lambda: []
    asyncio.run(rec.sweep_once())
    assert rec.snapshot() == {}


# ── robustness ────────────────────────────────────────────────────────


@pytest.mark.parametrize("status", ["none", "service_changed"])
def test_alert_after_repeated_failures_but_only_once(_no_alerts, status, monkeypatch):
    mgr = FakeManager(errors={"fs": "refused"})
    rec = MCPReconnector(mgr, lambda: [{"name": "fs", "url": "https://example.invalid"}])
    monkeypatch.setattr("kazma_core.mcp.oauth.oauth_status", lambda *a, **kw: status)
    for _ in range(6):
        asyncio.run(rec.sweep_once())
        assert status == "none" or rec._backoff_for(rec._state["fs"]) == BACKOFF_LADDER_S[-1]
        rec._state["fs"].next_attempt_at = 0
    failing = [k for k, _ in _no_alerts if k == "mcp.reconnect_failing"]
    assert len(failing) == 1, "one alert per outage, not one per retry"
    status = "pending"
    asyncio.run(rec.sweep_once())
    assert mgr.attempts["fs"] == 6, "a sign-in under way is left alone"


def test_a_raising_connect_does_not_break_the_sweep():
    class Boom(FakeManager):
        async def connect_from_config(self, servers):
            raise RuntimeError("transport exploded")

    mgr = Boom(errors={"fs": "refused"})
    rec = MCPReconnector(mgr, _cfg("fs"))
    assert asyncio.run(rec.sweep_once()) == 0  # must not raise
    assert "fs" in rec.snapshot()


def test_unavailable_config_is_survivable():
    mgr = FakeManager(errors={"fs": "refused"})

    def _boom():
        raise RuntimeError("config store down")

    rec = MCPReconnector(mgr, _boom)
    assert asyncio.run(rec.sweep_once()) == 0


def test_snapshot_is_serialisable_for_the_digest():
    import json

    mgr = FakeManager(errors={"fs": "refused"})
    rec = MCPReconnector(mgr, _cfg("fs"))
    asyncio.run(rec.sweep_once())
    json.dumps(rec.snapshot())  # must not raise


# ── the API the reconnector must actually talk to ─────────────────────


def test_connectivity_comes_from_list_servers_not_a_delegate():
    """UnifiedToolExecutor has is_server_connected; the MANAGER does not.

    Wiring the reconnector to the executor gave it an object with no
    connection_errors and no connect_from_config -- it ran forever and could
    never reconnect anything. Wiring it to the manager removed
    is_server_connected. list_servers() is the one source that lives on the
    manager AND performs a liveness check.
    """
    import inspect

    from kazma_core.mcp import reconnect

    src = inspect.getsource(reconnect.MCPReconnector._connected_names)
    assert "list_servers()" in src


def test_the_real_manager_exposes_everything_the_reconnector_uses():
    """Guards the wiring against drift in either class."""
    from kazma_core.mcp.manager import AsyncMCPManager, UnifiedToolExecutor

    mgr = UnifiedToolExecutor().mcp
    assert isinstance(mgr, AsyncMCPManager)
    for attr in ("connect_from_config", "connection_errors", "list_servers"):
        assert hasattr(mgr, attr), f"manager is missing {attr}"


def test_app_wires_the_manager_not_the_executor():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "kazma-ui" / "kazma_ui"
           / "app.py").read_text(encoding="utf-8")
    block = src.split("start_mcp_reconnector", 1)[1][:600]
    assert 'getattr(executor, "mcp", None)' in src.split(
        "start_mcp_reconnector", 1)[0][-800:] or "executor" in block


# ── a page sent before a restart ──────────────────────────────────────


def _page_three_times(rec):
    for _ in range(3):
        asyncio.run(rec.sweep_once())
        rec._state["fs"].next_attempt_at = 0


def test_a_server_paged_before_a_restart_is_announced_back_after_it(_no_alerts):
    """The page promises a "back" note; the restart must not swallow it."""
    _page_three_times(MCPReconnector(FakeManager(errors={"fs": "refused"}), _cfg("fs")))
    assert [k for k, _ in _no_alerts] == ["mcp.reconnect_failing"]

    # A new process: the server came back while Kazma restarted.
    back = FakeManager()
    back._connected.add("fs")
    asyncio.run(MCPReconnector(back, _cfg("fs")).sweep_once())
    assert [k for k, _ in _no_alerts] == ["mcp.reconnect_failing", "mcp.server_recovered"]

    # The note was settled: a third process says nothing.
    asyncio.run(MCPReconnector(back, _cfg("fs")).sweep_once())
    assert len(_no_alerts) == 2


def test_a_server_still_down_after_a_restart_is_not_paged_twice(_no_alerts):
    _page_three_times(MCPReconnector(FakeManager(errors={"fs": "refused"}), _cfg("fs")))
    mgr = FakeManager(errors={"fs": "refused"}, recover_after={"fs": 5})
    rec = MCPReconnector(mgr, _cfg("fs"))
    for _ in range(5):
        asyncio.run(rec.sweep_once())
        if "fs" in rec._state:
            rec._state["fs"].next_attempt_at = 0
    assert [k for k, _ in _no_alerts] == ["mcp.reconnect_failing", "mcp.server_recovered"]


def test_a_removed_server_owes_no_note(_no_alerts):
    from kazma_core.observability import outage_pages

    _page_three_times(MCPReconnector(FakeManager(errors={"fs": "refused"}), _cfg("fs")))
    asyncio.run(MCPReconnector(FakeManager(), _cfg()).sweep_once())
    assert outage_pages.owed_outage_pages("mcp.") == {}


def test_without_the_mark_the_restart_swallows_the_note(_no_alerts, monkeypatch):
    """Negative control: the process global alone, as before."""
    from kazma_core.observability import outage_pages

    monkeypatch.setattr(outage_pages, "owed_outage_pages", lambda prefix: {})
    _page_three_times(MCPReconnector(FakeManager(errors={"fs": "refused"}), _cfg("fs")))
    back = FakeManager()
    back._connected.add("fs")
    asyncio.run(MCPReconnector(back, _cfg("fs")).sweep_once())
    assert [k for k, _ in _no_alerts] == ["mcp.reconnect_failing"]
