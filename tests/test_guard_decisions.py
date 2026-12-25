"""What the guard decides, hour after hour, on a PC that is not this one.

The guard is the only program that brings Kazma and its container engine back. It fails its owner in two ways: it
gives up or waits for nothing, and Kazma stays down until somebody notices; or it acts on what is healthy, and
restarts Kazma in a loop, behind a Windows shutdown, under an update, or against another guard.

The real ``Guard.run`` runs here on a stand-in PC with its own clock, processes, network, container engine and
Telegram. Every way out of it is closed: a program, a signal or an address the stand-in does not know is refused and
fails the test, so nothing here can reach the Kazma, the guard or the Docker of the machine the tests run on.
"""

from __future__ import annotations

import heapq
import importlib.util
import io
import itertools
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "kazma_guard_decisions_test", Path(__file__).resolve().parents[1] / "scripts" / "service" / "kazma_guard.py")
guard = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = guard
_SPEC.loader.exec_module(guard)

MIN, HOUR = 60.0, 3600.0
_CLOSED = {"system", "startfile", "popen", "killpg", "getpgid", "abort", "execv", "execve", "spawnv", "spawnve", "fork"}


class _Process:
    """A process of the stand-in PC: a run of Kazma, or a guard."""

    def __init__(self, pc: _Pc, pid: int) -> None:
        self.pc, self.pid, self.born = pc, pid, pc.now
        self.returncode: int | None = None
        self.ended, self.how, self.hangs = 0.0, "", False

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float) -> int:
        end = self.pc.now + timeout
        while self.returncode is None:
            if self.pc.now >= end:
                raise subprocess.TimeoutExpired("kazma", timeout)
            self.pc.sleep(0.5)
        return self.returncode

    def end(self, how: str, code: int = 1) -> None:
        if self.returncode is None:
            self.returncode, self.how, self.ended = code, how, self.pc.now


class _Answer(io.BytesIO):
    status = 200


class _Pc:
    """The stand-in PC: what the guard starts, stops, asks and sends happens here."""

    def __init__(self) -> None:
        self.now, self.me = 1000.0, 500
        self.kazma: list[_Process] = []
        self.guards: dict[int, _Process] = {}
        self.pages: list[str] = []
        self.engine_starts: list[float] = []
        self.refused: list[str] = []
        self.plan: list[tuple[float, int, object]] = []
        self.order = itertools.count()
        self.engine, self.engine_heals, self.shutting_down, self.boots = True, False, False, True
        self.busy = 0  # so many answers of tasklist come too late

    def wall(self) -> float:
        return 1_800_000_000.0 + self.now

    def at(self, when: float, do) -> None:
        heapq.heappush(self.plan, (when, next(self.order), do))

    def sleep(self, seconds: float) -> None:
        if seconds < 0.1:
            time.sleep(seconds)  # a file another program holds: only real time frees it
        end = self.now + max(0.0, seconds)
        while self.plan and self.plan[0][0] <= end:
            when, _order, do = heapq.heappop(self.plan)
            self.now = max(self.now, when)
            do()
        self.now = max(self.now, end)

    def refuse(self, what: object):
        self.refused.append(str(what))
        raise AssertionError(f"the test reached for the real machine: {what}")

    def spawn(self, cmd, **_kw) -> _Process:
        if cmd != ["kazma-stand-in"]:
            self.refuse(cmd)
        self.kazma.append(_Process(self, 1000 + len(self.kazma)))
        if not self.boots:
            self.at(self.now + 5, lambda run=self.kazma[-1]: run.end("crashed"))
        return self.kazma[-1]

    def born(self, pid: int) -> float | None:
        """When *pid* started, or None: Windows does not tell it of every process."""
        run = self.process(pid)
        return None if run is None or run.born is None else self.wall() - self.now + run.born

    def process(self, pid: int) -> _Process | None:
        found = {**self.guards, **{run.pid: run for run in self.kazma}}.get(pid)
        return found if found is not None and found.returncode is None else None

    def signal(self, pid: int, sig: object) -> None:
        run = self.process(pid)
        if run is None or sig != "CTRL_BREAK":
            self.refuse(f"signal {sig} to {pid}")
        if not run.hangs:
            self.at(self.now + 2, lambda: run.end("stopped", 0))

    def serving(self) -> _Process | None:
        return next((run for run in self.kazma if run.returncode is None and self.now >= run.born + MIN), None)

    def program(self, cmd, **_kw) -> SimpleNamespace:
        cmd, out, code = [str(word) for word in cmd], "", 0
        if cmd[0] == "tasklist":
            pid = cmd[2].split()[-1]
            out = f'"python.exe","{pid}","Services","0","9 K"' if self.process(int(pid)) else "INFO: No tasks"
            if self.busy:
                self.busy -= 1
                raise subprocess.TimeoutExpired("tasklist", 15)
        elif cmd[0] == "netstat":
            out = f"TCP 127.0.0.1:1 0.0.0.0:0 LISTENING {self.serving().pid}" if self.serving() else ""
        elif cmd[0] == "taskkill" and self.process(int(cmd[2])):
            self.process(int(cmd[2])).end("killed")
        elif cmd == ["schtasks", "/Run", "/TN", "KazmaEngine"]:
            self.engine_starts.append(self.now)
            self.engine = self.engine or self.engine_heals
        elif cmd[-3:] != ["systemctl", "restart", "docker"]:
            if cmd[:2] != ["stand-in", "docker"]:
                self.refuse(cmd)
            code = 0 if self.engine else 1
            out = {"version": "29.0", "inspect": "/kazma-searxng|running"}.get(cmd[2], "") if self.engine else ""
        return SimpleNamespace(returncode=code, stdout=out, stderr="")

    def urlopen(self, request, timeout=None) -> _Answer:
        url = request.full_url
        if url.startswith("https://api.telegram.org/"):
            self.pages.append(urllib.parse.parse_qs(request.data.decode())["text"][0])
            return _Answer(b"{}")
        if not url.startswith("http://127.0.0.1:1/health/"):
            self.refuse(url)
        run = self.serving()
        if run is None:
            raise urllib.error.URLError("refused")
        if run.hangs:
            self.sleep(timeout)
            raise TimeoutError("timed out")
        if url.endswith("/live"):
            return _Answer(json.dumps({"build": {"started_at": self.wall() - self.now + run.born}}).encode())
        if not self.engine:
            body = {"status": "not_ready", "waits_for": {"code_execution": "docker"}}
            raise urllib.error.HTTPError(url, 503, "not ready", None, io.BytesIO(json.dumps(body).encode()))
        return _Answer(b'{"status": "ready"}')

    def told(self, words: str) -> int:
        """How many pages with *words* reached the owner."""
        return sum(words in page for page in self.pages)

    def guard(self, until: float, pid: int = 500) -> int:
        """A guard's whole life: started now, asked to stop at *until*."""
        before, self.me = self.me, pid
        self.guards[pid] = _Process(self, pid)
        one = guard.Guard()
        self.at(until, lambda: setattr(one, "_stop", True))
        try:
            return one.run()
        finally:
            self.guards[pid].end("left", 0)
            self.me = before


class _Os:
    """The guard's ``os``: files are real, processes and signals are the stand-in's."""

    def __init__(self, pc: _Pc) -> None:
        self.name, self._pc = "nt", pc

    def __getattr__(self, name: str):
        if name in _CLOSED:
            return lambda *args, **_kw: self._pc.refuse(f"os.{name}{args}")
        return {"kill": self._pc.signal, "getpid": lambda: self._pc.me}.get(name) or getattr(os, name)


@pytest.fixture
def pc(monkeypatch, tmp_path):
    one = _Pc()
    programs = SimpleNamespace(
        run=one.program, Popen=one.spawn, call=one.refuse, CREATE_NEW_PROCESS_GROUP=0, CREATE_NO_WINDOW=0,
        DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE, STDOUT=subprocess.STDOUT,
        TimeoutExpired=subprocess.TimeoutExpired, SubprocessError=subprocess.SubprocessError)
    closed = SimpleNamespace(create_connection=lambda *a, **_k: one.refuse(a), socket=lambda *a, **_k: one.refuse(a))
    stand_ins = {
        "os": _Os(one), "subprocess": programs, "socket": closed,
        "time": SimpleNamespace(time=one.wall, monotonic=lambda: one.now, sleep=one.sleep),
        "signal": SimpleNamespace(signal=lambda *_a: None, SIGINT=signal.SIGINT, SIGTERM=signal.SIGTERM,
                                  CTRL_BREAK_EVENT="CTRL_BREAK", SIGKILL="KILL"),
        "windows_shutting_down": lambda: one.shutting_down,
        "_legacy_home": lambda: tmp_path / "old-home",
        "_process_started_at": one.born,
        "_process_start_stamp": lambda _pid: None,
        "_apply_docker_engine": {"kazma": "kazma-engine"}.get,
        "_docker_route_argv": lambda args: ["stand-in", "docker", *args],
        "_docker_route_entries": dict,
    }
    for name, value in stand_ins.items():
        monkeypatch.setattr(guard, name, value)
    monkeypatch.setattr(guard.Guard, "_raise_own_priority", lambda self: None)
    monkeypatch.setattr(urllib.request, "urlopen", one.urlopen)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **_k: one.refuse(a))
    for name, value in {
        "CMD": '["kazma-stand-in"]', "CWD": str(tmp_path), "HEALTH_URL": "http://127.0.0.1:1/health/ready",
        "START_DEPENDENCIES": "auto", "DOCUMENT_BROKER": "off", "TELEGRAM_TOKEN": "stand-in",
        "TELEGRAM_CHAT": "1",
    }.items():
        monkeypatch.setenv(f"KAZMA_GUARD_{name}", value)
    monkeypatch.setenv("KAZMA_USER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    (tmp_path / "guard_dependencies.json").write_text(
        json.dumps({"engine": "kazma", "containers": [{"name": "kazma-searxng"}]}), encoding="utf-8")
    yield one
    assert not one.refused, one.refused


def test_control_the_stand_in_refuses_what_it_does_not_know(pc):
    for reach in (lambda: guard.subprocess.run(["docker", "ps"]), lambda: guard.subprocess.Popen(["wsl.exe"]),
                  lambda: guard.os.kill(4, 9), lambda: guard.os.startfile("x"), lambda: subprocess.Popen(["x"]),
                  lambda: urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:9090/health/ready"))):
        with pytest.raises(AssertionError, match="the real machine"):
            reach()
    assert len(pc.refused) == 6
    pc.refused.clear()


# -- the container engine ------------------------------------------------------------------


def test_an_engine_that_stays_down_is_tried_again_and_again_and_a_relapse_at_once(pc):
    """Down for almost two hours, back by itself, and down again five minutes later."""
    down, back, again = 1000 + 5 * MIN, 1000 + 1.8 * HOUR, 1000 + 1.8 * HOUR + 5 * MIN
    for when, up in ((down, False), (back, True), (again, False)):
        pc.at(when, lambda up=up: setattr(pc, "engine", up))
    pc.guard(until=again + 8 * MIN)
    first = [when for when in pc.engine_starts if when < back]
    assert first and first[0] - down < 4 * MIN, "nothing tried to start the engine"
    assert back - first[-1] < 40 * MIN, "the guard gave up on the engine"
    assert min(b - a for a, b in zip(first, first[1:], strict=False)) > 5 * MIN, "the engine never got time to start"
    relapse = [when for when in pc.engine_starts if when > again]
    assert relapse and relapse[0] - again < 4 * MIN, "the old outage's long wait held up the new one"
    assert (pc.told("Docker does not answer"), pc.told("Docker is back")) == (2, 1), pc.pages
    assert len(pc.kazma) == 1, "a Kazma that only waited for its engine was restarted"


# -- Kazma itself --------------------------------------------------------------------------


def test_a_kazma_that_stops_answering_is_replaced_and_one_slow_minute_is_not(pc):
    slow, stuck = 1000 + 5 * MIN, 1000 + 10 * MIN
    pc.at(slow, lambda: setattr(pc.kazma[0], "hangs", True))
    pc.at(slow + 50, lambda: setattr(pc.kazma[0], "hangs", False))
    pc.at(stuck, lambda: setattr(pc.kazma[0], "hangs", True))
    pc.guard(until=stuck + 10 * MIN)
    assert len(pc.kazma) == 2, "restarted for one slow minute, or never replaced"
    assert pc.kazma[0].how == "killed" and stuck < pc.kazma[0].ended < stuck + 4 * MIN
    assert (pc.told("Kazma stopped"), pc.told("healthy again")) == (1, 1), pc.pages


def test_a_crash_now_and_then_is_answered_in_seconds_however_many_came_before(pc):
    for when in range(1, 5):
        pc.at(1000 + when * 13 * MIN, lambda: pc.kazma[-1].end("crashed"))
    pc.at(1000 + 66 * MIN, lambda: setattr(pc, "boots", False))
    pc.at(1000 + 66 * MIN, lambda: pc.kazma[-1].end("crashed"))
    pc.guard(until=1000 + 70 * MIN)
    waits = [after.born - before.ended for before, after in zip(pc.kazma, pc.kazma[1:], strict=False)]
    assert max(waits[:5]) < 30, f"seconds Kazma stayed down after each crash: {waits}"
    assert waits[5] >= 30 and waits[6] >= 60, f"a Kazma that cannot start any more is started without a pause: {waits}"


@pytest.mark.parametrize("owner_acts", [False, True])
def test_a_kazma_that_cannot_start_is_left_half_an_hour_unless_its_owner_reloads(pc, owner_acts):
    pc.boots = False
    pc.at(1000 + 15 * MIN, lambda: setattr(pc, "boots", True))
    if owner_acts:
        pc.at(1000 + 15 * MIN, guard.request_reload)
    pc.guard(until=1000 + HOUR)
    waits = [after.born - before.ended for before, after in zip(pc.kazma, pc.kazma[1:], strict=False)]
    assert pc.told("crash-looping") == 1 and len(pc.kazma) == 6, (waits, pc.pages)
    assert max(waits[:-1]) < 3 * MIN and (waits[-1] < 15 * MIN if owner_acts else waits[-1] >= 30 * MIN), waits
    assert pc.kazma[-1].how == "stopped" and pc.told("healthy again") == 1, "it did not come back for good"


# -- when the guard must keep its hands off --------------------------------------------------


def test_a_forgotten_update_pause_holds_everything_and_ends_by_itself(pc):
    pc.at(1000 + 10 * MIN, lambda: guard.write_pause("kazma update", 70 * MIN))
    pc.at(1000 + 11 * MIN, lambda: setattr(pc, "engine", False))
    over = 1000 + 80 * MIN
    pc.guard(until=over + 5 * MIN)
    assert pc.kazma[0].how == "stopped" and len(pc.kazma) == 2, "Kazma was started while its packages changed"
    assert 0 <= pc.kazma[1].born - over < 15, "Kazma stayed down after the pause ran out"
    assert pc.engine_starts and pc.engine_starts[0] > over, "Docker was started while the guard was on hold"
    assert (pc.told("supervision paused"), pc.told("still paused"), pc.told("supervision resumed")) == (1, 1, 1)


def test_nothing_is_started_behind_a_windows_shutdown_and_all_of_it_when_it_is_called_off(pc, tmp_path):
    off, on = 1000 + 10 * MIN, 1000 + 16 * MIN

    def shuts_down():
        pc.shutting_down, pc.engine = True, False
        pc.kazma[0].end("crashed", 3)

    pc.engine_heals = True
    pc.at(off, shuts_down)
    pc.at(on, lambda: setattr(pc, "shutting_down", False))
    pc.guard(until=on + 5 * MIN)
    assert len(pc.kazma) == 2 and 0 <= pc.kazma[1].born - on < 15, "started behind the shutdown, or not after it"
    assert pc.engine_starts[0] > on and pc.engine, "the engine was started behind the shutdown, or never again"
    assert not pc.told("Kazma stopped"), "a PC that shuts down paged that Kazma died"
    assert "process exited (code 3)" in (tmp_path / "guard.log").read_text(encoding="utf-8"), "why it ended is lost"


def test_a_second_guard_leaves_a_guarded_kazma_alone(pc):
    codes = []
    pc.at(1000 + 10 * MIN, lambda: codes.append(pc.guard(until=pc.now + 10 * MIN, pid=501)))
    for beat in range(120):  # the first guard goes on beating while the second one looks around
        pc.at(1000 + 10 * MIN + 10 * beat, lambda: guard._update_state(guard_pid=500, heartbeat=pc.wall()))
    pc.guard(until=1000 + 25 * MIN)
    assert codes == [2] and len(pc.kazma) == 1, "two guards fought over one Kazma"


def test_a_second_guard_waits_while_the_first_one_stops_kazma(pc):
    """A guard that waits for a hung Kazma to stop writes no heartbeat for up to 80 seconds."""
    slow, codes = 1000 + 10 * MIN, []
    pc.at(slow, lambda: setattr(pc.kazma[0], "hangs", True))
    pc.at(slow + 1, lambda: guard.request_reload(check=False))
    pc.at(slow + 8, lambda: codes.append(pc.guard(until=pc.now + 5 * MIN, pid=501)))
    for beat in range(12):
        pc.at(slow + 85 + 10 * beat, lambda: guard._update_state(guard_pid=500, heartbeat=pc.wall()))
    pc.guard(until=slow + 5 * MIN)
    assert codes == [2] and len(pc.kazma) == 2, "the first guard's Kazma was ended behind its back"


@pytest.mark.parametrize("silent", [20, HOUR])
@pytest.mark.parametrize("last_guard", ["ended", "its pid is another program's", "nobody knows whose the pid is"])
def test_a_guard_that_was_ended_hard_is_replaced_by_the_next(pc, last_guard, silent):
    """The control: Task Scheduler ends a guard without a word, and its Kazma runs on with nobody watching."""
    left = pc.spawn(["kazma-stand-in"])
    guard._record_child(left.pid)
    guard._update_state(guard_pid=500, heartbeat=pc.wall() - silent)
    if last_guard != "ended":
        pc.guards[500] = _Process(pc, 500)
        if last_guard.startswith("nobody"):
            pc.guards[500].born = None
    pc.guard(until=1000 + 8 * MIN, pid=501)
    assert left.how == "killed" and len(pc.kazma) == 2, "nobody looked after the Kazma it left"
    longest = 5 if not last_guard.startswith("nobody") else 3 * MIN if silent < HOUR else 80
    assert pc.kazma[1].born < 1000 + longest


def _a_guard_at_work(pc, until: float) -> _Process:
    """Another guard (pid 500) and its Kazma: its heartbeat moves until it is ended at *until*."""
    pc.guards[500] = _Process(pc, 500)
    guard._record_child(pc.spawn(["kazma-stand-in"]).pid)
    for beat in range(int((until - pc.now) / 10)):
        pc.at(pc.now + 10 * beat + 1, lambda: guard._update_state(guard_pid=500, heartbeat=pc.wall()))
    guard._update_state(guard_pid=500, heartbeat=pc.wall())
    pc.at(until, lambda: pc.guards[500].end("ended"))
    return pc.kazma[0]


def test_a_refused_guard_takes_over_when_the_other_one_ends_and_never_ends_too_fast(pc, capsys):
    """It looks for longer than a guard may write no heartbeat, and the service manager's next try takes over."""
    left = _a_guard_at_work(pc, until=1000 + 6 * MIN)
    assert pc.guard(until=1000 + HOUR, pid=501) == 2 and not left.how
    assert pc.now - 1000 > guard.GUARD_STALE_S, "it looked for less time than a guard may be silent"
    assert "Another guard (pid 500)" in capsys.readouterr().err and not pc.pages
    while pc.guard(until=1000 + 20 * MIN, pid=502) == 2:
        pc.sleep(5)
    assert left.how == "killed" and len(pc.kazma) == 2, "nobody guards Kazma after the other guard ended"
    assert pc.kazma[1].born < 1000 + 6 * MIN + 15, "it did not take over as soon as the other guard ended"


@pytest.mark.parametrize("second_starts", ["as the PC wakes up", "before the PC sleeps"])
def test_a_pc_that_slept_does_not_cost_a_guarded_kazma(pc, second_starts):
    """The first guard's heartbeat is an hour old, and it writes the next one 40 seconds after the PC woke up."""
    left, woke = _a_guard_at_work(pc, until=1000 + 20), 1000 + 25 + HOUR
    pc.plan.clear()
    for beat in range(30):
        pc.at(woke + 40 + 10 * beat, lambda: guard._update_state(guard_pid=500, heartbeat=pc.wall()))
    if second_starts.startswith("as"):
        pc.now = woke
    else:
        pc.at(1000 + 25, lambda: setattr(pc, "now", woke))
    assert pc.guard(until=woke + 6 * MIN, pid=501) == 2 and not left.how, "a healthy Kazma was ended"


def test_a_third_guard_waits_while_the_second_one_ends_the_old_kazma(pc, monkeypatch):
    """Two guards wait, the first one ends, and ending its Kazma takes the one that takes over some seconds."""
    left, real, third = _a_guard_at_work(pc, until=1000 + MIN), guard.reap_orphan, []

    def reap(log):
        if not third:
            third.append("starts")
            third[:] = [pc.guard(until=pc.now + 20, pid=502), len(pc.kazma), left.how]
        real(log)

    monkeypatch.setattr(guard, "reap_orphan", reap)
    pc.guard(until=1000 + 5 * MIN, pid=501)
    assert third == [0, 1, ""], "the third guard began as well"
    assert left.how == "killed" and len(pc.kazma) == 2, "nobody took over"


def test_a_guard_that_took_over_while_the_task_list_was_asked_is_seen(pc, monkeypatch):
    left, real = _a_guard_at_work(pc, until=1000 + 30), guard._pid_alive

    def alive(pid):
        if pid == 500 and not real(pid) and 502 not in pc.guards:
            pc.guards[502] = _Process(pc, 502)
            guard._update_state(guard_pid=502, heartbeat=pc.wall())
        return real(pid)

    monkeypatch.setattr(guard, "_pid_alive", alive)
    assert pc.guard(until=1000 + MIN, pid=501) == 0 and 502 in pc.guards
    assert not left.how and len(pc.kazma) == 1, "it began although another guard had taken over"


def test_a_busy_pc_or_a_file_being_replaced_does_not_hand_a_guarded_kazma_over(pc, monkeypatch):
    left, reads = _a_guard_at_work(pc, until=1000 + 6 * MIN), itertools.count()
    real = guard._read_state
    monkeypatch.setattr(guard, "_read_state", lambda: {} if next(reads) % 7 == 3 else real())
    for when in (20, 60, 100):
        pc.at(1000 + when, lambda: setattr(pc, "busy", 1))
    assert pc.guard(until=1000 + HOUR, pid=501) == 2 and not left.how, "one late answer, and its Kazma was ended"


def test_a_guard_asked_to_stop_while_it_looks_ends_without_touching_kazma(pc):
    left = _a_guard_at_work(pc, until=1000 + 6 * MIN)
    assert pc.guard(until=1000 + 30, pid=501) == 0 and not left.how and len(pc.kazma) == 1
    assert pc.now < 1000 + 35, "it was asked to stop and went on looking"


@pytest.mark.parametrize("beat", [float("nan"), 1e300, 10 ** 400, "now", None],
                         ids=["nan", "1e300", "huge", "word", "none"])
def test_a_heartbeat_that_is_no_time_never_keeps_a_guard_from_starting(pc, beat):
    pc.guards[500] = _Process(pc, 500)
    guard._update_state(guard_pid=500, heartbeat=beat)
    assert pc.guard(until=1000 + 8 * MIN, pid=501) == 0 and len(pc.kazma) == 1, "it refused for nobody"


def test_a_kazma_no_guard_started_is_paged_once_an_hour_and_not_at_every_start(pc):
    pc.spawn(["kazma-stand-in"])
    pc.sleep(2 * MIN)
    for _start in range(30):
        assert pc.guard(until=pc.now + HOUR, pid=501) == 2
        pc.sleep(4 * MIN)
    assert pc.told("Kazma guard did not start") == 2, pc.pages
    pc.kazma[0].end("stopped", 0)
    assert pc.guard(until=pc.now + 3 * MIN, pid=501) == 0 and len(pc.kazma) == 2, "no guard after that Kazma ended"
    assert guard._read_state()["refused_paged"] is None, "the next refusal would not be told"


@pytest.mark.parametrize("why", ["no network yet", "credentials not readable yet"])
def test_a_refusal_nobody_was_told_is_told_at_the_next_try(pc, monkeypatch, why):
    pc.spawn(["kazma-stand-in"])
    pc.sleep(2 * MIN)
    real = pc.urlopen

    def urlopen(request, timeout=None):
        if "telegram" in request.full_url and pc.now < 1000 + 5 * MIN:
            raise urllib.error.URLError(why)
        return real(request, timeout)

    if why.startswith("no"):
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    else:
        for name in ("KAZMA_GUARD_TELEGRAM_TOKEN", "KAZMA_GUARD_TELEGRAM_CHAT", "SWARM_BOT_TOKEN", "SWARM_CHAT_ID"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(guard.Notifier, "_from_config_store",
                            lambda _self: ("", "") if pc.now < 1000 + 5 * MIN else ("stand-in", "1"))
    for _start in range(4):
        assert pc.guard(until=pc.now + HOUR, pid=501) == 2
        pc.sleep(4 * MIN)
    assert pc.told("Kazma guard did not start") == 1, pc.pages


def test_a_crash_page_that_was_lost_does_not_silence_the_next_crash(pc, monkeypatch):
    """Kazma cannot start: told once an hour. Its first page is lost; it crashes again within a minute."""
    real, crash = pc.urlopen, 1000 + 10 * MIN

    def urlopen(request, timeout=None):
        if "telegram" in request.full_url and pc.now < crash + 40:
            raise urllib.error.URLError("no network")
        return real(request, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    for when, boots in ((crash, False), (crash + 80, True)):
        pc.at(when, lambda boots=boots: setattr(pc, "boots", boots))
    pc.at(crash, lambda: pc.kazma[0].end("crashed"))
    pc.guard(until=crash + 5 * MIN)
    assert len(pc.kazma) == 4 and (pc.told("Kazma stopped"), pc.told("healthy again")) == (1, 1), pc.pages


@pytest.mark.parametrize("error_at", [15 * MIN, 10 * MIN + 40], ids=["while Kazma serves", "while it starts"])
def test_an_error_of_the_guard_itself_does_not_keep_the_crash_count(pc, monkeypatch, error_at):
    """Three crashes, an error in the guard's own code, forty minutes of service, a crash."""
    real, fails = guard.probe, []

    def probe(*args):
        if fails:
            raise RuntimeError(fails.pop())
        return real(*args)

    monkeypatch.setattr(guard, "probe", probe)
    for when in (2, 5, 9):
        pc.at(1000 + when * MIN, lambda: pc.kazma[-1].end("crashed"))
    pc.at(1000 + error_at, lambda: fails.append("a fault of the guard"))
    pc.at(1000 + 55 * MIN, lambda: pc.kazma[-1].end("crashed"))
    pc.guard(until=1000 + HOUR)
    assert pc.told("error in its own code") == 1 and len(pc.kazma) == 5
    assert pc.kazma[4].born - pc.kazma[3].ended < 30, "Kazma waited for crashes of an hour ago"


@pytest.mark.parametrize("state", [
    "{half a", "[]", '{"child_pid": "?", "heartbeat": "never"}', '{"child_pid": 4000, "guard_pid": 3999}'])
def test_a_state_file_it_cannot_use_never_keeps_kazma_down(pc, tmp_path, state):
    (tmp_path / "guard.state.json").write_text(state, encoding="utf-8")
    pc.guard(until=1000 + 5 * MIN)
    assert len(pc.kazma) == 1 and pc.kazma[0].born < 1000 + 2 * MIN and pc.kazma[0].how == "stopped"
    assert json.loads((tmp_path / "guard.state.json").read_text(encoding="utf-8"))["child_pid"] == 0
    assert not pc.pages, pc.pages
