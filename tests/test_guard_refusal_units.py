"""What the service managers do with a guard that refuses to start, and what --status says about it."""
from __future__ import annotations

import re

import pytest

from tests.test_service_supervision import installer


def test_systemd_never_gives_a_refused_guard_up():
    """A refusal may end at once (another Kazma holds the port). The limit counts only in [Unit]."""
    unit = installer.systemd_unit()
    head, service = unit[unit.index("[Unit]"):unit.index("[Service]")], unit[unit.index("[Service]"):]

    def seconds(name: str, part: str) -> int:
        return int(re.search(rf"^{name}=(\d+)$", part, re.M).group(1))

    assert "StartLimit" not in service, "systemd ignores the interval there"
    wait = seconds("RestartSec", service)
    assert wait * (seconds("StartLimitBurst", head) - 1) > seconds("StartLimitIntervalSec", head)
    assert 15 <= wait <= 60, "too fast to leave alone, or too slow for a guard that crashed"


def test_the_windows_task_says_what_exit_code_2_means():
    words = installer.explain_task_result(2)
    assert "another guard" in words and "guard.log" in words and "tried again" in words


@pytest.mark.parametrize(("target", "answer", "said"), [
    ("linux", "Main PID: 7 (code=exited, status=2/INVALIDARGUMENT)", True),
    ("linux", "Main PID: 7 (code=exited, status=203/EXEC)", False),
    ("macos", '"LastExitStatus" = 512;', True),
    ("macos", '"LastExitStatus" = 0;', False),
])
def test_the_status_of_a_unit_explains_a_refused_guard(monkeypatch, capsys, target, answer, said):
    monkeypatch.setattr(installer, "_run", lambda _cmd: (3, answer))
    assert installer.do_status(target) == 3
    out = capsys.readouterr().out
    assert answer in out and ("another guard" in out) is said
