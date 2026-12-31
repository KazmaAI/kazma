"""The system's own lock: small processes take it on a file of the test, and do nothing else of a guard's."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_service_supervision import guard

_HOLDER = """
import sys, time, kazma_guard as guard
from pathlib import Path
name, *child = sys.argv[1:]
def say(line):  # one write: print hands over each word by itself when Python does not buffer
    sys.stdout.write(line + "\\n"); sys.stdout.flush()
if (lock := guard._take_guard_lock()) is None:
    say("waits " + name)
while lock is None and (lock := guard._take_guard_lock()) is None:
    print(name, file=open("tries", "a")); time.sleep(0.01)
if child:
    guard.spawn([sys.executable, "-c", *child], Path.cwd(), lambda *a, **k: None)
say("holds " + name)
time.sleep(600)
"""
_KAZMA = "import os, time\nwhile True: print(os.getpid(), file=open('kazma', 'a')); time.sleep(0.05)"


def _lines(path: Path, least: int) -> list[str]:
    """The lines of *path* once it has so many; the test fails when they never come."""
    for _ in range(3000):
        # The last piece is empty, or a line that is still being written.
        if path.exists() and len(found := path.read_text().split("\n")[:-1]) >= least:
            return found
        time.sleep(0.02)
    pytest.fail(f"{path.name} never had {least} lines")


def test_when_the_holder_is_killed_one_of_those_that_wait_begins(tmp_path, monkeypatch):
    """The Kazma that the killed one leaves behind does not keep the lock."""
    for name in ("KAZMA_USER_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(Path(guard.__file__).parent))
    said, kazma, tries, running = tmp_path / "said", tmp_path / "kazma", tmp_path / "tries", {}
    out = said.open("a")

    def start(name: str, *child: str) -> None:
        running[name] = subprocess.Popen([sys.executable, "-c", _HOLDER, name, *child], cwd=tmp_path, stdout=out)

    try:
        start("first", _KAZMA)
        held = _lines(said, 1)
        for name in "abc":
            start(name)
        _lines(said, 4)
        for begun in range(2, 5):
            assert guard._take_guard_lock() is None, "two hold the lock"
            running[held[-1].split()[1]].kill()
            _lines(said, 3 + begun)
            _lines(tries, len(_lines(tries, 1)) + 30 * (4 - begun))  # those that still wait have tried again
            held = [line for line in _lines(said, 1) if line.startswith("holds")]
            assert len(held) == begun, f"two guards began at once: {held}"
        _lines(kazma, len(_lines(kazma, 1)) + 2)
    finally:
        for proc in running.values():
            proc.kill()
            proc.wait()
        out.close()
        os.kill(int(_lines(kazma, 1)[0]), signal.SIGTERM)


def test_a_second_probe_is_not_a_hung_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_GUARD_STATE", str(tmp_path / "guard.state.json"))
    with guard._take_guard_lock() as held:
        monkeypatch.setattr(guard.time, "sleep", lambda seconds: held.close())
        assert not guard._reload_blocked(lambda *a, **kw: None)


def test_old_number_cannot_name_an_unrelated_program(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_GUARD_STATE", str(tmp_path / "guard.state.json"))
    guard._state_path().with_suffix(".lock").write_bytes(b"1234\n")
    monkeypatch.setattr(guard, "_windows_image_name", lambda pid: "editor.exe")
    monkeypatch.setattr(guard.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 0, "editor"))
    assert "1234" not in guard._guard_recovery()


def test_full_disk_keeps_lock_and_partial_pid_is_ignored(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("KAZMA_GUARD_STATE", str(tmp_path / "guard.state.json"))
    path = guard._state_path().with_suffix(".lock")
    with path.open("a+b") as stream:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", lambda *a, **kw: stream)
            patch.setattr(stream, "write", lambda data: os.write(stream.fileno(), data[:-1]))
            assert guard._take_guard_lock() is stream
        assert "short write" in capsys.readouterr().err and guard._take_guard_lock() is None
        assert str(os.getpid()) not in guard._guard_recovery()


def test_only_the_holder_records_its_pid(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_GUARD_STATE", str(tmp_path / "guard.state.json"))
    path = guard._state_path().with_suffix(".lock")
    path.write_bytes(b"99999999")
    assert not guard._reload_blocked(lambda *a, **kw: pytest.fail("free lock"))
    assert path.read_bytes() == b"99999999"
    with guard._take_guard_lock():
        assert guard._take_guard_lock() is None
        assert path.read_bytes().strip() == str(os.getpid()).encode()


def test_a_backup_can_copy_the_file_while_a_guard_runs(tmp_path):
    """Windows keeps every other program from a locked byte: a backup of the folder would fail at each run."""
    path = guard._state_path().with_suffix(".lock")
    with guard._take_guard_lock():
        shutil.copy(path, tmp_path / "copy")
        assert guard._take_guard_lock() is None
    path.unlink()
    path.mkdir()
    with pytest.raises(OSError):  # not "another guard has it": the guard starts, and says so
        guard._take_guard_lock()
