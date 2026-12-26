"""Exercise preview switches with fake machines and fail at the first effect."""
from __future__ import annotations

import argparse
from pathlib import Path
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
    assert "Would turn tools at Low" in capsys.readouterr().out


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
def no_settings_writes(monkeypatch, request):
    from kazma_core import atomic_files, env_files
    from kazma_core.security import file_access

    if "machine" in request.fixturenames:
        request.getfixturevalue("machine")
    if getattr(request.node, "callspec", None) and request.node.callspec.params.get("command") in ("install", "postgres"):
        request.getfixturevalue("box" if request.node.callspec.params["command"] == "install" else "install")
    _forbid(monkeypatch, env_files, "set_env_values")
    _forbid(monkeypatch, atomic_files, "atomic_write_text")
    _forbid(monkeypatch, file_access, "write_private")

    from kazma_core import config_store

    for store in (config_store.ConfigStore, config_store._InMemoryStore):
        _forbid(monkeypatch, store, "set", "batch_set", "set_if_absent", "atomic_update", "delete", "reset_all")


def test_effect_guard_rejects_a_write():
    from kazma_core.config_store import ConfigStore

    with pytest.raises(pytest.fail.Exception, match="preview attempted set"):
        ConfigStore.set(None, "example", True)


CASES = [
    *((command, flag) for command in ("update", "integrity", "spaces", "engine", "data-folder", "system", "install", "postgres")
      for flag in ("--check", "--dry-run")),
    *((command, "--check") for command in ("port", "workspace")),
    *((command, "--dry-run") for command in ("uninstall", "report", "import", "migrate")),
]


def _inventory(monkeypatch, plant=False):
    from kazma_cli import history_import, report, spaces, uninstall

    found = set()
    add = argparse._ActionsContainer.add_argument

    def record(self, *args, **kwargs):
        for flag in {"--check", "--dry-run"}.intersection(args):
            found.add((self.prog, flag))
        return add(self, *args, **kwargs)

    monkeypatch.setattr(argparse._ActionsContainer, "add_argument", record)
    if plant:
        argparse.ArgumentParser(prog="kazma planted").add_argument("--dry-run")
    for run in (setup.run, spaces.run, history_import.main, report.main, uninstall.main):
        with pytest.raises(SystemExit) as stop:
            run(["--help"])
        assert stop.value.code == 0
    names = {"spaces": "spaces migrate", "import": "import", "report": "report", "uninstall": "uninstall"}
    assert found == {("kazma " + names.get(cmd, "setup " + cmd), flag)
                     for cmd, flag in CASES if cmd not in ("update", "migrate")}


def test_preview_inventory(monkeypatch):
    _inventory(monkeypatch)
    _check_files(Path(setup.__file__).parent)


def _check_files(root):
    assert {p.relative_to(root).as_posix() for p in root.rglob("*.py")
            if any(flag in p.read_text(encoding="utf-8") for flag in ("--check", "--dry-run"))} == {
        "main.py", "setup.py", "install.py", "integrity_setup.py", "port_setup.py", "workspace_setup.py",
        "history_import.py", "report.py", "spaces.py", "uninstall.py", "update.py", "migrate.py"}


def test_planted_command(monkeypatch):
    with pytest.raises(AssertionError, match="planted"):
        _inventory(monkeypatch, plant=True)


def test_planted_file(tmp_path):
    (tmp_path / "extra.py").write_text('flag = "--dry-run"', encoding="utf-8")
    with pytest.raises(AssertionError, match="extra.py"):
        _check_files(tmp_path)


@pytest.mark.parametrize("writer", ["set_env_values", "atomic_write_text", "write_private"])
def test_preview_write_control(tmp_path, writer):
    from kazma_cli import port_setup
    from kazma_core import atomic_files, env_files
    from kazma_core.security import file_access

    def planted(*args, **kwargs):
        path = tmp_path / ".env"
        if writer == "set_env_values":
            env_files.set_env_values(path, {"EXAMPLE": "1"})
        elif writer == "atomic_write_text":
            atomic_files.atomic_write_text(path, "EXAMPLE=1")
        else:
            file_access.write_private(path, "EXAMPLE=1")

    with pytest.raises(pytest.fail.Exception, match=writer):
        port_setup.run(SimpleNamespace(port=9999, check=True), root=tmp_path, env_path=tmp_path / "port",
                       problem=planted)


def test_update_help(capsys):
    update.run(["--help"])
    assert "--dry-run" in capsys.readouterr().out


@pytest.mark.parametrize("option", ["-cr", "--check=yes", "--unknown"])
def test_unknown_update_option(monkeypatch, capsys, option):
    _forbid(monkeypatch, update, "detect_install_type")
    with pytest.raises(SystemExit) as stop:
        update.run([option, "--reinstall", "-y"])
    assert stop.value.code == 2
    out = capsys.readouterr().out
    assert option in out and "kazma update --help" in out


@pytest.mark.parametrize("command,flag", CASES)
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
        from kazma_cli import integrity_setup
        from kazma_core.security import low_integrity, low_integrity_setup

        monkeypatch.setattr(low_integrity, "supported", lambda: True)
        monkeypatch.setattr(low_integrity_setup, "plan", lambda: [])
        monkeypatch.setattr(integrity_setup, "_report", lambda **kw: 0)
        _forbid(monkeypatch, low_integrity_setup, "apply", "undo", "set_switch")
        assert setup.run(["integrity", flag]) == 0
    elif command == "update":
        monkeypatch.setattr(update, "detect_install_type", lambda: "git")
        monkeypatch.setattr(update, "get_current_version", lambda: "1")
        monkeypatch.setattr(update, "check_git_behind", lambda: (1, []))
        monkeypatch.setattr(update, "get_git_commit", lambda ref: "abc")
        monkeypatch.setattr(update, "_find_git_root", lambda: tmp_path)
        _forbid(monkeypatch, update, "_refuse_or_note", "do_git_update")
        update.run([flag])
        assert "not installing" in capsys.readouterr().out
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
            path = test_setup_system._record(tmp_path, patch)
            patch.setattr(setup, "_setup_system", partial(
                setup._setup_system, run=system.run, which=system.which,
                platform=test_setup_system.PLATFORMS["dnf"], finders=system.finders()))
            assert setup.run(["system", flag, "-y"]) == (1 if flag == "--check" else 0)
            if flag == "--dry-run":
                system.soffice = True
                assert setup.run(["system", flag]) == 0
            assert not path.exists()
            assert not any(a[:2] == ["sudo", "dnf"] for a in system.ran)
    elif command == "install":
        fake = request.getfixturevalue("box")
        _forbid(monkeypatch, installer, "_execute")
        monkeypatch.setattr(installer, "install", partial(installer.install, machine=test_install_modes._machine(fake)))
        assert setup.run(["install", "--mode", "full", flag, "-y"]) == (1 if flag == "--check" else 0)
        assert not test_install_modes._installs(fake)
        assert not (fake.home / "install.log").exists()
        assert not (fake.home / "setup_record.json").exists()
    elif command == "postgres":
        request.getfixturevalue("install")
        runner = test_setup_postgres._Runner(installed=False)
        monkeypatch.setattr(setup, "_setup_postgres", partial(setup._setup_postgres, run=runner))
        assert setup.run(["postgres", flag, "-y"]) == (1 if flag == "--check" else 0)
        assert all(call["argv"][0] == "sc" for call in runner.calls)
    else:
        pytest.fail(f"No preview case for {command}")
