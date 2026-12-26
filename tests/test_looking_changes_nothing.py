"""Exercise preview switches with fake machines and fail at the first effect."""
from __future__ import annotations

from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kazma_cli import setup, update
from kazma_core import container_engine_setup as engine
from kazma_core import postgres_service as pgs
from kazma_core import postgres_upgrade as pgu
from tests.test_install_modes import box  # noqa: F401
from tests.test_postgres_upgrade import machine  # noqa: F401
from tests.test_setup_postgres import install  # noqa: F401


def _forbid(monkeypatch, obj, *names):
    for name in names:
        def forbidden(*args, effect=name, **kwargs):
            pytest.fail(f"preview attempted {effect}")

        monkeypatch.setattr(obj, name, forbidden)


@pytest.mark.parametrize("flag", ["--check", "--dry-run"])
@pytest.mark.parametrize("action", ["--off", "--undo"])
def test_integrity_preview(monkeypatch, capsys, action, flag):
    _integrity(monkeypatch, capsys, action, flag)


def _integrity(monkeypatch, capsys, action, flag):
    from kazma_core.security import low_integrity, low_integrity_marker, low_integrity_setup

    monkeypatch.setattr(low_integrity, "supported", lambda: True)
    monkeypatch.setattr(low_integrity_marker, "read", lambda: None)
    _forbid(monkeypatch, low_integrity_setup, "set_switch", "undo", "apply")
    assert setup.run(["integrity", action, flag, "-y"]) == 0
    assert "off" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("args", [["--check", "--reinstall"], ["-c", "-r", "-y"], ["--check", "--reinstall", "-y"]])
def test_reinstall_preview(monkeypatch, capsys, args):
    _reinstall(monkeypatch, capsys, args)


def _reinstall(monkeypatch, capsys, args):
    monkeypatch.setattr(update, "detect_install_type", lambda: "git")
    monkeypatch.setattr(update, "get_current_version", lambda: "1.0")
    _forbid(monkeypatch, update, "_refuse_or_note", "_reinstall_local", "_reinstall_release_wheel")
    update.run(args)
    assert "would reinstall" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("flag", ["--check", "--dry-run"])
@pytest.mark.parametrize("switched", [False, True])
def test_upgrade_preview(machine, monkeypatch, capsys, flag, switched):
    from kazma_cli import postgres_upgrade
    from tests.test_postgres_upgrade import OLD, _Hold

    if switched:
        monkeypatch.setattr(pgu, "journal", lambda: {"stage": "switched", "to": OLD})
    _forbid(monkeypatch, postgres_upgrade, "_finish")
    _forbid(monkeypatch, pgu, "write_journal", "clear_journal")
    monkeypatch.setattr(postgres_upgrade, "upgrade_postgres", partial(
        postgres_upgrade.upgrade_postgres, run=machine.run, hold=_Hold(machine.events)))
    assert setup.run(["postgres", "--upgrade", flag, "-y"]) == 0
    assert "PostgreSQL" in capsys.readouterr().out
    assert not machine.events
    assert all(call[0] == "sc" for call in machine.calls)


@pytest.mark.parametrize("flag", ["--check", "--dry-run"])
@pytest.mark.parametrize("foreign", [["other-db"], None])
def test_engine_refusal(monkeypatch, capsys, flag, foreign):
    run = Mock(side_effect=AssertionError("unexpected command"))
    monkeypatch.setattr(engine, "_foreign_containers", lambda run: foreign)
    monkeypatch.setattr(engine, "_distro_present", lambda run: True)
    monkeypatch.setattr(engine, "check", lambda run: engine.EngineCheck(True, "", [], ""))
    monkeypatch.setattr(setup, "_setup_engine", partial(
        setup._setup_engine, run=run, platform=pgs.Platform("windows", "winget")))
    ok, reason = engine.remove(run)
    assert not ok
    _forbid(monkeypatch, engine, "remove")
    assert setup.run(["engine", "--remove", flag, "-y"]) == 0
    out = capsys.readouterr().out
    assert reason in out and "Would remove" not in out
    run.assert_not_called()


@pytest.fixture(autouse=True)
def no_settings_writes(monkeypatch):
    from kazma_core import config_store

    for store in (config_store.ConfigStore, config_store._InMemoryStore):
        _forbid(monkeypatch, store, "set", "batch_set", "set_if_absent", "atomic_update", "delete", "reset_all")


def test_effect_guard_rejects_a_write():
    from kazma_core.config_store import ConfigStore

    with pytest.raises(pytest.fail.Exception, match="preview attempted set"):
        ConfigStore.set(None, "example", True)


@pytest.mark.parametrize("command,flag", [
    *((command, flag) for command in ("integrity", "spaces", "engine", "data-folder", "system", "install", "postgres")
      for flag in ("--check", "--dry-run")),
    *((command, "--check") for command in ("update", "port", "workspace")),
    *((command, "--dry-run") for command in ("uninstall", "report", "import", "migrate")),
])
def test_all_preview_commands(command, flag, monkeypatch, tmp_path, request, capsys):
    from kazma_cli import history_import, migrate, port_setup, report, spaces, uninstall, workspace_setup
    from kazma_cli import install as installer
    from kazma_core import data_folder, data_folder_move, migration
    from kazma_core.memory import history_import as history
    from kazma_core.spaces import preconditions
    from kazma_core.support import problem_report
    from tests import test_install_modes, test_setup_postgres, test_setup_system

    windows = pgs.Platform("windows", "winget")
    if command == "integrity":
        _integrity(monkeypatch, capsys, "--off", flag)
    elif command == "update":
        _reinstall(monkeypatch, capsys, [flag, "--reinstall", "-y"])
    elif command == "port":
        _forbid(monkeypatch, port_setup, "keep")
        path = tmp_path / "port"
        assert port_setup.run(SimpleNamespace(port=9999, check=True), root=tmp_path, env_path=path,
                              problem=lambda *a, **kw: None) == 0
        assert not path.exists()
    elif command == "workspace":
        projects = Mock()
        projects.path_problem.return_value = None
        assert workspace_setup.run(SimpleNamespace(folder=str(tmp_path), check=True), projects=projects) == 0
        projects.save.assert_not_called()
    elif command == "uninstall":
        _forbid(monkeypatch, uninstall, "_run_plan")
        monkeypatch.setattr(uninstall, "build_plan", lambda *a, **kw: [SimpleNamespace(
            how="delete", what="fake data", why="")])
        assert uninstall.main([flag, "--remove-data", "--purge", "-y"], machine=Mock()) == 0
    elif command == "report":
        _forbid(monkeypatch, problem_report, "send")
        monkeypatch.setattr(problem_report, "collect", lambda *a, **kw: {})
        monkeypatch.setattr(problem_report, "preview", lambda report: "preview")
        assert report.main([flag, "-y"]) == 0
    elif command == "import":
        _forbid(monkeypatch, history, "import_history")
        export = Mock(source="chatgpt")
        export.summary.return_value = dict(chats=1, turns=1, first=None, last=None)
        monkeypatch.setattr(history, "read_export", lambda path: export)
        assert history_import.main(["export.zip", flag, "-y"]) == 0
    elif command == "migrate":
        def preview(*args, **kwargs):
            assert kwargs["dry_run"]
            return SimpleNamespace(vault_status="", rows_rewritten={}, files_restored=[], warnings=[], errors=[], ok=True)

        _forbid(monkeypatch, migrate, "_import_hold")
        monkeypatch.setattr(migrate, "_refuse_unreadable", lambda path: None)
        monkeypatch.setattr(migration, "import_bundle", preview)
        migrate.run(["import", "bundle", flag])
    elif command == "spaces":
        _forbid(monkeypatch, spaces, "_migrate")
        for name in ("check", "once_on", "notes", "plan"):
            monkeypatch.setattr(preconditions, name, lambda **kwargs: [])
        assert spaces.run(["migrate", flag, "-y"]) == 0
    elif command == "engine":
        _forbid(monkeypatch, setup, "_run_engine_steps")
        _forbid(monkeypatch, engine, "remove")
        monkeypatch.setattr(engine, "check", lambda run: engine.EngineCheck(False, "missing task", ["task"], ""))
        monkeypatch.setattr(engine, "preflight", lambda run: None)
        monkeypatch.setattr(setup, "_setup_engine", partial(
            setup._setup_engine, run=Mock(side_effect=AssertionError), platform=windows))
        assert setup.run(["engine", flag, "-y"]) == (1 if flag == "--check" else 0)
    elif command == "data-folder":
        _forbid(monkeypatch, data_folder, "record_choice")
        _forbid(monkeypatch, data_folder_move, "move", "recover")
        monkeypatch.setattr(data_folder_move, "plan_move", lambda *a, **kw: SimpleNamespace(
            refusals=[], already=[], parts=[]))
        monkeypatch.setattr(setup, "_setup_data_folder", partial(
            setup._setup_data_folder, machine=SimpleNamespace(record_path=tmp_path / "record"),
            platform=windows, hold=Mock()))
        assert setup.run(["data-folder", "D:", flag, "-y"]) == 0
    elif command == "system":
        _forbid(monkeypatch, setup, "run_system_step")
        with monkeypatch.context() as patch:
            system = test_setup_system._Machine()
            system.soffice = False
            test_setup_system._record(tmp_path, patch)
            patch.setattr(setup, "_setup_system", partial(
                setup._setup_system, run=system.run, which=system.which,
                platform=test_setup_system.PLATFORMS["dnf"], finders=system.finders()))
            assert setup.run(["system", flag, "-y"]) == (1 if flag == "--check" else 0)
            assert not any(a[:2] == ["sudo", "dnf"] for a in system.ran)
    elif command == "install":
        fake = request.getfixturevalue("box")
        _forbid(monkeypatch, installer, "_execute")
        monkeypatch.setattr(installer, "install", partial(installer.install, machine=test_install_modes._machine(fake)))
        assert setup.run(["install", "--mode", "full", flag, "-y"]) == (1 if flag == "--check" else 0)
        assert not test_install_modes._installs(fake)
    elif command == "postgres":
        request.getfixturevalue("install")
        runner = test_setup_postgres._Runner(installed=False)
        monkeypatch.setattr(setup, "_setup_postgres", partial(setup._setup_postgres, run=runner))
        assert setup.run(["postgres", flag, "-y"]) == (1 if flag == "--check" else 0)
        assert all(call["argv"][0] == "sc" for call in runner.calls)
    else:
        pytest.fail(f"No preview case for {command}")
