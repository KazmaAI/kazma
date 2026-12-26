"""Engine previews must stop before any prompt, removal or rollback."""

from __future__ import annotations

from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kazma_cli import setup
from kazma_core import container_engine_setup as engine
from kazma_core import engine_move
from kazma_core.postgres_service import Platform


@pytest.fixture
def machine(monkeypatch):
    fake = Mock()
    fake.ask.return_value = "no"
    fake.check.return_value = engine.EngineCheck(False, "missing task", ["task"], "")
    fake.remove.return_value = (True, "removed")
    monkeypatch.setattr(engine, "check", fake.check)
    monkeypatch.setattr(engine, "_foreign_containers", fake.foreign)
    fake.foreign.return_value = []
    monkeypatch.setattr(engine, "remove", fake.remove)
    monkeypatch.setattr(setup, "_setup_engine", partial(
        setup._setup_engine, run=fake.run, ask=fake.ask, platform=Platform("windows", "winget")))
    return fake


@pytest.mark.parametrize("preview", ["--check", "--dry-run"])
@pytest.mark.parametrize("flags", [(), ("-y",), ("-y", "--force")])
@pytest.mark.parametrize("distro", [True, False], ids=["installed", "leftovers"])
def test_remove_only_previews(machine, capsys, preview, flags, distro):
    if not distro:
        machine.check.return_value = engine.EngineCheck(False, "missing distro", ["distro", "docker"], "")
    code = setup.run(["engine", "--remove", preview, *flags])
    assert machine.foreign.call_count == (0 if "--force" in flags else 1)
    machine.ask.assert_not_called()
    machine.remove.assert_not_called()
    machine.check.assert_called_once_with(machine.run)
    machine.run.assert_not_called()
    assert code == 0
    out = capsys.readouterr().out
    if distro:
        assert "NO   the KazmaEngine task" in out
        assert "Would remove Kazma's engine" in out
        assert "all its containers, images and volumes" in out
        assert "another project's containers" in out and "--force" in out
    else:
        assert "NO   the kazma-engine WSL distro" in out
        assert "only leftovers" in out
        assert "Would remove Kazma's engine" not in out


def test_no_private_engine_to_preview_elsewhere(machine, capsys):
    options = SimpleNamespace(remove=True, check=True, move_from_desktop=False)
    assert setup._setup_engine(options, platform=Platform("debian", "apt")) == 0
    machine.check.assert_not_called()
    machine.run.assert_not_called()
    machine.remove.assert_not_called()
    assert "there is no engine of Kazma's own to remove" in capsys.readouterr().out


@pytest.mark.parametrize(("flags", "answer", "removed"), [
    ((), "no", False),
    ((), "yes", True),
    (("-y", "--force"), "no", True),
])
def test_remove_without_preview(machine, flags, answer, removed):
    machine.ask.return_value = answer
    code = setup.run(["engine", "--remove", *flags])
    machine.check.assert_called_once_with(machine.run)
    assert machine.ask.call_count == (0 if "-y" in flags else 1)
    if removed:
        machine.remove.assert_called_once_with(machine.run, setup._say, force="--force" in flags)
        assert code == 0
    else:
        machine.remove.assert_not_called()
        assert code == 1


def test_remove_still_reports_refusal(machine, capsys):
    machine.remove.return_value = (False, "another project's containers")
    assert setup.run(["engine", "--remove", "-y"]) == 1
    assert "Not removed: another project's containers" in capsys.readouterr().out


@pytest.mark.parametrize("preview", ["--check", "--dry-run"])
@pytest.mark.parametrize("flags", [("-y",), ("--remove",), ("--remove", "-y", "--force")])
def test_preview_never_rolls_back_an_interrupted_move(machine, monkeypatch, capsys, preview, flags):
    machine.journal.unfinished.return_value = True
    machine.hold.held = False
    machine.recover.return_value = "finished"
    monkeypatch.setattr(engine_move, "recover", machine.recover)
    monkeypatch.setattr(setup, "_move_from_desktop", partial(
        setup._move_from_desktop, docker=machine.docker, journal=machine.journal, hold=machine.hold))
    code = setup.run(["engine", "--move-from-desktop", preview, *flags])
    machine.journal.unfinished.assert_called_once_with()
    machine.recover.assert_not_called()
    machine.remove.assert_not_called()
    machine.ask.assert_not_called()
    machine.run.assert_not_called()
    machine.hold.adopt_leftover.assert_not_called()
    machine.hold.resume.assert_not_called()
    assert code == 0
    assert "unfinished" in capsys.readouterr().out
