"""What stops the guard's watches for a moment must not stop them for good.

A file with the wrong content, a data folder on the move, a Windows shutdown that
is called off: after each, a person was left without Kazma, its engine or its
database. Nothing here starts a program, asks Docker or opens an address.
"""
from __future__ import annotations

import json
import sys

import pytest

from tests.test_guard_database_service import _Harness as _DatabaseHarness
from tests.test_guard_database_service import guard as database_guard
from tests.test_guard_dependencies import _engine_contexts
from tests.test_guard_dependencies import _Harness as _EngineHarness
from tests.test_guard_dependencies import guard as engine_guard
from tests.test_guard_document_broker import _Harness as _BrokerHarness
from tests.test_guard_document_broker import guard


@pytest.mark.parametrize("content", [
    "1", "[]", '"stop"', '{"until": "later"}', '{"until": [5]}', '{"since": "today"}', "{half a",
    '{"until": NaN}', '{"until": Infinity}', '{"until": 1e300}', '{"since": NaN}', '{"since": -Infinity}'])
def test_a_pause_file_with_the_wrong_content_still_holds(content):
    """Somebody asked for quiet: Kazma must not be started under them."""
    guard._pause_path().write_text(content, encoding="utf-8")
    pause = guard.read_pause()
    assert pause == {"reason": "unreadable pause file", "until": 0.0, "since": 0.0}
    assert guard.clear_pause() and guard.read_pause() is None, "the hold could not be ended"


@pytest.mark.parametrize("ttl", ["nan", "inf", "1e300", "soon"])
def test_a_pause_without_an_end_that_is_a_date_is_refused_before_anything_stops(monkeypatch, capsys, ttl):
    asked: list[float] = []
    monkeypatch.setattr(guard, "_cmd_pause", lambda _reason, seconds, **_kw: asked.append(seconds) or 0)
    monkeypatch.setattr(sys, "argv", ["kazma_guard.py", "--pause", "--stop", "--ttl", ttl])
    with pytest.raises(SystemExit) as refused:
        guard.main()
    assert refused.value.code == 2 and not asked and "--ttl" in capsys.readouterr().err
    for good in ("0", "90"):
        monkeypatch.setattr(sys, "argv", ["kazma_guard.py", "--pause", "--ttl", good])
        assert guard.main() == 0
    assert asked == [0.0, 90.0], "a pause without an end, or of a minute and a half, was refused"


_INFINITE = float("inf")


@pytest.mark.parametrize("record", [
    "running", 7, ["pid", 4], True, {"port": 99999}, {"port": -1}, {"port": True}, {"pid": _INFINITE}])
def test_a_broker_record_of_the_wrong_kind_does_not_end_the_guard(monkeypatch, tmp_path, record):
    """Read before the guard's own error handling: an error here kept Kazma down at every start."""
    h = _BrokerHarness(monkeypatch, tmp_path)
    monkeypatch.delenv("KAZMA_GUARD_BROKER_PORT")

    def free(port: int) -> bool:
        if not 0 <= port <= 65535:
            raise OverflowError("bind(): port must be 0-65535.")
        return True

    monkeypatch.setattr(guard, "_port_is_free", free)
    guard._update_state(document_broker=record)
    h.b.port = None
    h.b.on_guard_start()
    h.b.before_spawn()
    h.run_for(3)
    assert h.b.state == "running" and len(h.procs) == 1, "the broker was not started"
    assert guard.BROKER_PORT_LOW <= h.b.port <= guard.BROKER_PORT_HIGH


def test_a_recorded_pid_no_process_can_have_is_nobody():
    guard._update_state(guard_pid=_INFINITE, child_pid=_INFINITE)
    assert guard._guard_alive() is False
    assert guard._stop_recorded_child(lambda *_a, **_kw: None) == 0


def test_the_broker_is_not_started_behind_a_windows_shutdown_but_after_one_called_off(monkeypatch, tmp_path):
    """Each start asks Docker through wsl.exe, which wakes the engine Windows is stopping."""
    leaving = [False]
    monkeypatch.setattr(guard, "windows_shutting_down", lambda: leaving[0])
    h = _BrokerHarness(monkeypatch, tmp_path)
    h.b.before_spawn()
    h.run_for(3)
    leaving[0] = True
    h.exit_current(guard.BROKER_EXIT_NO_ENGINE)
    h.run_for(200)
    assert len(h.procs) == 1, "the broker was started behind the shutdown"
    leaving[0] = False
    h.run_for(200)
    assert len(h.procs) == 2 and h.b.state == "running", "nobody started the broker after it was called off"


def test_an_engine_that_was_down_before_its_disk_moved_is_started_after_the_move(monkeypatch, tmp_path):
    """``kazma setup data-folder`` stopped the count of the outage, and nothing started it again."""
    _engine_contexts(monkeypatch)
    monkeypatch.setattr(engine_guard, "_data_dir_guess", lambda: tmp_path)
    h = _EngineHarness(monkeypatch, containers=None)
    h.write_record(["kazma-searxng"], engine="kazma")
    h.run(60)
    h.docker.engine = False
    h.run(60)
    assert h.deps.engine_up is False, "the outage was not seen before the move"

    def starts() -> int:
        return sum(call[:2] == ["schtasks", "/Run"] for call in h.docker.calls)

    journal = tmp_path / "setup_record.json"
    move = {"part": "engine", "stage": "moving", "since": h.clock.time()}
    journal.write_text(json.dumps({"data_folder_move": move}), encoding="utf-8")
    h.run(600)
    assert (starts(), h.pages) == (0, []), "the engine was started on a disk being moved"
    journal.unlink()
    h.run(400)
    assert starts() == 1, "nobody started the engine after the move"
    assert len(h.pages_titled("Docker does not answer")) == 1, "the owner was not told"


def test_a_database_is_not_started_behind_a_windows_shutdown_but_after_one_called_off(monkeypatch):
    """The one try of an outage was spent while Windows refuses every start."""
    leaving = [False]
    monkeypatch.setattr(database_guard, "windows_shutting_down", lambda: leaving[0])
    h = _DatabaseHarness(monkeypatch)
    h.run(300)
    leaving[0], h.running, h.answers = True, False, False
    h.run(600)
    assert (h.starts(), h.pages) == (0, []), "the database was started, or paged, behind the shutdown"
    leaving[0] = False
    h.run(200)
    assert h.starts() == 1, "nobody started the database after the shutdown was called off"
