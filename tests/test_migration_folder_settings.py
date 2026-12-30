"""A move keeps the destination's folders when the source paths don't exist here."""
from __future__ import annotations

import json
from pathlib import PurePosixPath, PureWindowsPath

import pytest
import yaml
from kazma_core import config_store, paths, settings_validation
from kazma_core.backup import folder_copy
from kazma_core.migration import importer
from kazma_core.workspace import projects_folder
from tests.test_importer_failure_paths import _bundle, _sqlite_bytes
from tests.test_migrate_cli_holds_kazma import _Hold, _run


@pytest.fixture
def target(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(paths, "data_dir", lambda **_: data)
    monkeypatch.setattr(paths, "settings_db", lambda: str(data / "settings.db"))
    store = config_store._InMemoryStore(writable=True)
    monkeypatch.setattr(config_store, "_config_store", store)
    return store


def _archive(tmp_path, values, legacy=False):
    files = {"meta.env": "", "pathmap.json": "{}", "config.yaml": "{}"}
    if legacy:
        files["data/cron.db"] = _sqlite_bytes(tmp_path, "cron", "old")
        files["config.yaml"] = yaml.safe_dump({
            "workspace": {"home": values["workspace.home"]},
            "backups": {"folder": {"path": values["backups.folder.path"]}},
            "agent": {"language": values["agent.language"]},
        })
    else:
        files["settings_rows.json"] = json.dumps([dict(key=k, value=v) for k, v in values.items()])
    return _bundle(tmp_path / "move.zip", files)


@pytest.mark.parametrize("legacy", [False, True], ids=["rows", "yaml"])
@pytest.mark.parametrize("system,old", [(PurePosixPath, r"Q:\old"), (PureWindowsPath, "/mnt/old")])
def test_move_across_systems(tmp_path, monkeypatch, target, capsys, system, old, legacy):
    class TargetPath(system):
        def expanduser(self):
            return self

    for module in (projects_folder, folder_copy, settings_validation):
        monkeypatch.setattr(module, "Path", TargetPath)
    target.set("workspace.home", "kept")
    source = PureWindowsPath(old) if system is PurePosixPath else PurePosixPath(old)
    # A backup folder may be a whole drive.
    folders = {"workspace.home": str(source / "projects"), "backups.folder.path": source.anchor}
    bundle = _archive(tmp_path, {**folders, "agent.language": "ar"}, legacy)
    code = _run([str(bundle), "--workspace", str(tmp_path)], _Hold(), monkeypatch)
    output = capsys.readouterr().out
    assert code == 0, output
    assert "import aborted" not in output
    warnings, done = output.split("warnings:")[1].split("Import complete.")
    assert "Kazma is running again." in done
    for key, path in folders.items():
        lines = [line for line in warnings.splitlines() if key in line]
        assert len(lines) == 1 and path in lines[0] and "Choose a folder in Settings" in lines[0]
    assert target.get("workspace.home") == "kept" and target.get("backups.folder.path") is None
    assert target.get("agent.language") == "ar"


@pytest.mark.parametrize("key", ["workspace.home", "tenant.a.backups.folder.path"])
def test_a_folder_of_this_system_is_kept_as_before(tmp_path, target, key):
    """A drive that isn't plugged in yet: the setting waits for it, and nothing makes the folder."""
    folder = tmp_path / "projects"
    report = importer.import_bundle(_archive(tmp_path, {key: str(folder)}), server_stopped=True)
    assert report.ok and target.get(key) == str(folder) and not folder.exists()
    assert not any(key in w for w in report.warnings)


@pytest.mark.parametrize("key", ["workspace.home", "backups.folder.path"])
def test_other_refusals_still_abort(tmp_path, target, key):
    forbidden = paths.data_dir() / "missing"
    foreign = r"C:\\old" if paths.data_dir().as_posix().startswith("/") else "/mnt/old"
    for value in (str(forbidden), "relative", r"\\.\pipe\bad", foreign + "\nImport complete.", 42):
        report = importer.import_bundle(_archive(tmp_path, {key: value}), server_stopped=True)
        assert not report.ok and any(key in e for e in report.errors), value
        assert not any(key in w for w in report.warnings)
    assert not forbidden.exists()


@pytest.mark.parametrize("name", ["مشاريع\u200f", "می\u200cخواهم", "a\u00a0b", "\U0001f468\u200d\U0001f4bb"])
def test_a_folder_name_in_any_language_is_skipped(tmp_path, target, name):
    foreign = "C:\\old\\" if paths.data_dir().as_posix().startswith("/") else "/home/old/"
    report = importer.import_bundle(_archive(tmp_path, {"workspace.home": foreign + name}), server_stopped=True)
    assert report.ok and [w for w in report.warnings if foreign + name in w], report.errors


def test_the_warning_hides_a_secret_and_other_marks_stay_refused(tmp_path, target):
    foreign = "C:\\old\\" if paths.data_dir().as_posix().startswith("/") else "/home/old/"
    secret = "api_key=" + "a1B2" * 9
    report = importer.import_bundle(_archive(tmp_path, {"workspace.home": foreign + secret}), server_stopped=True)
    assert report.ok and secret not in " ".join(report.warnings)
    for mark in ("\x1b[2J", "\u2028", "\x85", "a\tb"):
        report = importer.import_bundle(_archive(tmp_path, {"workspace.home": foreign + mark}), server_stopped=True)
        assert not report.ok, ascii(mark)


def test_only_a_folder_setting_is_skipped(tmp_path, target):
    """The same text in another setting, or a folder of this system, is never called a folder of the other one."""
    foreign = "C:\\old" if paths.data_dir().as_posix().startswith("/") else "/home/old"
    report = importer.import_bundle(_archive(tmp_path, {"agent.max_iterations": foreign}), server_stopped=True)
    assert not report.ok and not any("agent.max_iterations" in w for w in report.warnings)
    assert not settings_validation._other_systems_folder(str(tmp_path))


def test_a_skipped_folder_does_not_hide_a_bad_row(tmp_path, target):
    foreign = r"C:\old\projects" if paths.data_dir().as_posix().startswith("/") else "/home/old/projects"
    bundle = _archive(tmp_path, {"workspace.home": foreign, "agent.max_iterations": -1})
    report = importer.import_bundle(bundle, server_stopped=True)
    assert not report.ok and any("agent.max_iterations" in e for e in report.errors)
    assert any("workspace.home" in w for w in report.warnings)
