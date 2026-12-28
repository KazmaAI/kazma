"""Maintenance runs the real pause handler with isolated files and simulated activity.

The end checks use a recording guard and simulated deep health responses.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kazma_cli import maintenance


class _Guard:
    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str, timeout: float = 1200):
        self.calls.append(args)
        return self.code, ""


def test_begin_pauses_with_a_reason_and_an_expiry():
    guard = _Guard()
    assert maintenance.begin("topgrade", 1.5, guard=guard) == 0
    (call,) = guard.calls
    assert call[0] == "--pause" and "--when-idle" in call and "--stop" in call
    assert call[call.index("--reason") + 1] == "maintenance: topgrade"
    assert call[call.index("--ttl") + 1] == "5400"


def test_end_resumes_and_is_quiet_when_healthy():
    guard = _Guard()
    assert maintenance.end(guard=guard, deep_ok=lambda: True, sleep=lambda s: None) == 0
    assert guard.calls == [("--resume",)]


def test_end_pages_when_kazma_stays_unhealthy():
    guard = _Guard()
    assert maintenance.end(guard=guard, deep_ok=lambda: False, sleep=lambda s: None, wait_s=30) == 1
    assert guard.calls[0] == ("--resume",)
    page = guard.calls[-1]
    assert page[:2] == ("--page", "Kazma is not healthy after maintenance")


def test_a_pause_that_failed_opens_no_window():
    assert maintenance.begin("x", 1, guard=_Guard(code=2)) == 1


@pytest.fixture
def server(monkeypatch, tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts/service/kazma_guard.py"
    spec = importlib.util.spec_from_file_location("maintenance_guard", path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    monkeypatch.setenv("KAZMA_GUARD_PAUSE_FILE", str(tmp_path / "paused"))
    monkeypatch.setenv("KAZMA_GUARD_STATE", str(tmp_path / "state.json"))
    guard.GuardLog = Mock()
    guard._default_log_path = lambda: tmp_path / "guard.log"
    guard.health_url = lambda **kw: "http://localhost:9/health/ready"
    guard._guard_alive = lambda: True
    guard._stop_recorded_child = Mock(return_value=0)
    guard.probe = Mock(return_value=guard.ProbeResult(False, "down", answered=False))
    guard._activity = Mock(side_effect=[{"active_turns": 0}] * 2)
    ticks = iter(range(1000))
    guard.time = SimpleNamespace(time=lambda: 1000, monotonic=lambda: next(ticks), sleep=lambda s: None)

    def command(*args):
        monkeypatch.setattr(sys, "argv", ["guard", *args, "--idle-timeout", "2"])
        guard.code = guard.main()
        return guard.code, ""

    guard.command = command
    return guard


@pytest.mark.parametrize("turns,fires", [(1, 0), (0, 1)])
def test_busy_begin_leaves_server_alone(server, turns, fires, capsys):
    server._activity = Mock(return_value={"active_turns": turns, "active_fires": fires})
    assert maintenance.begin("updates", 2, guard=server.command) == 1
    assert server.code == 3 and server.read_pause() is None
    server.probe.assert_not_called()
    server._stop_recorded_child.assert_not_called()
    assert "try again" in capsys.readouterr().out


def test_idle_begin_confirms_stop(server, capsys):
    assert maintenance.begin("updates", 2, guard=server.command) == 0
    assert server._activity.call_count == 2
    assert server.read_pause()["until"] == 8200
    assert server.probe.called
    assert "Kazma is stopped" in capsys.readouterr().out


@pytest.mark.parametrize("alive", [True, False])
def test_stop_failure_keeps_pause(server, alive, capsys):
    server._guard_alive = lambda: alive
    server.probe.return_value = server.ProbeResult(False, "503", answered=True)
    assert maintenance.begin("updates", 2, guard=server.command) == 1
    assert server.code == 5 and server.read_pause()
    out = capsys.readouterr().out
    assert "pause remains" in out and "kazma maintenance end" in out


def test_no_guard_records_pause_for_next_start(server, capsys):
    server._guard_alive = lambda: False
    assert maintenance.begin("updates", 2, guard=server.command) == 0
    server._stop_recorded_child.assert_called_once()
    assert server.read_pause()
    out = capsys.readouterr().out
    assert "No guard is running" in out and "Supervision PAUSED" not in out


def test_end_allows_a_slow_cold_start():
    healthy = Mock(side_effect=[False] * 89 + [True])
    guard = _Guard()
    assert maintenance.end(guard=guard, deep_ok=healthy, sleep=lambda s: None) == 0
    assert guard.calls == [("--resume",)]


def test_notice_precedes_wait(capsys):
    def command(*args):
        notice = capsys.readouterr().out
        assert all(word in notice for word in ("15 minutes", "chat turn", "reminder", "scheduled task", "Ctrl+C"))
        return 3, ""

    assert maintenance.begin("updates", 2, guard=command) == 1


@pytest.mark.parametrize("paused,status", [(True, None), (False, 130), (True, 0xC000013A), (False, -2)])
def test_interrupt_reads_pause(server, paused, status, monkeypatch, capsys):
    from kazma_cli import update

    monkeypatch.setattr(update, "_load_guard", lambda root: server)
    if paused:
        server.write_pause("updates", 3600)
    command = Mock(side_effect=[KeyboardInterrupt()]) if status is None else Mock(return_value=(status, "traceback"))
    try:
        code = maintenance.begin("updates", 1, guard=command)
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C escaped")
    assert code == 130
    out = capsys.readouterr().out
    assert ("pause is active" if paused else "No pause") in out
    assert "kazma maintenance end" in out and "traceback" not in out


def test_end_says_that_it_waits_and_ctrl_c_ends_it(capsys):
    waits = Mock(side_effect=KeyboardInterrupt)
    try:
        code = maintenance.end(guard=lambda *a, **k: (0, "RESUMED"), deep_ok=lambda: False, sleep=waits)
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C escaped")
    assert code == 130
    out = capsys.readouterr().out
    assert out.index("up to 15 minutes") < out.index("The pause is lifted")


def test_an_arabic_reason_goes_through_a_pipe(monkeypatch, tmp_path, capfd):
    """Whatever the code page of the PC is, and in the moment the guard says it."""
    script = tmp_path / "scripts" / "service" / "kazma_guard.py"
    script.parent.mkdir(parents=True)
    script.write_text("import sys\nprint(sys.argv[-1], sys.stdout.line_buffering or sys.stdout.write_through)\n",
                      encoding="utf-8")
    monkeypatch.setattr("kazma_core.paths.get_project_root", lambda: tmp_path)
    monkeypatch.setenv("PYTHONIOENCODING", "")
    monkeypatch.setenv("PYTHONUTF8", "0")
    assert maintenance._guard("--pause", "تحديث") == (0, "")
    assert capfd.readouterr().out.split() == ["تحديث", "True"]


def test_manual_restart(server, capsys):
    server._guard_alive = lambda: False
    assert maintenance.begin("updates", 2, guard=server.command) == 0
    assert "by hand" in capsys.readouterr().out
    assert maintenance.end(guard=server.command, deep_ok=lambda: True) == 0
    out = capsys.readouterr().out
    assert "If no guard starts it, start Kazma by hand" in out and "guard will restart" not in out


@pytest.mark.parametrize("hours", ["0", "-1", "nan", "inf", "1e100"])
def test_invalid_hours_stay_out_of_guard(monkeypatch, hours, capsys):
    monkeypatch.setattr(maintenance, "begin", Mock(return_value=0))
    with pytest.raises(SystemExit) as error:
        maintenance.run(["begin", "--hours", hours])
    assert error.value.code == 2 and "--hours" in capsys.readouterr().err
    maintenance.begin.assert_not_called()


def test_begin_streams_stdout(monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=3, stdout=None, stderr=""))
    monkeypatch.setattr(maintenance.subprocess, "run", run)
    assert maintenance._guard("--pause", "--stop", "--when-idle")[0] == 3
    assert not run.call_args.kwargs.get("capture_output")
    assert run.call_args.kwargs.get("stdout") is None


def test_positive_fraction_never_requests_a_permanent_pause():
    guard = _Guard()
    assert maintenance.begin("updates", 0.00001, guard=guard) == 0
    (args,) = guard.calls
    assert args[args.index("--ttl") + 1] == "1"
