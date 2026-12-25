"""What the service managers do with a guard that refuses to start, and what --status says about it."""
from __future__ import annotations

import pytest

from tests.test_service_supervision import installer


def test_systemd_never_gives_a_refused_guard_up():
    """A refusal can end at once (another Kazma holds the port). systemd counts starts over 600 s only when [Unit]
    says so, or [Service] under the old name; over its own 10 s it never sees five starts, 5 s apart."""
    head, _, service = installer.systemd_unit().partition("[Service]")
    assert "StartLimit" not in head and "\nStartLimitInterval=" not in service, "five refusals end the guarding"
    assert "\nRestartSec=5\n" in service, "too fast for that limit, or too slow for a guard that crashed"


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
