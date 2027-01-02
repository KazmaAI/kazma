"""Update two versions in a made-up Python environment. No package command runs."""

from __future__ import annotations

import json
import subprocess
import sys
from importlib import metadata
from shutil import copytree
from unittest import mock

import pytest

from kazma_cli import release_tree, update
from kazma_core import atomic_files
from tests.test_projects_folder import _junction


class _Machine:
    def __init__(self, root):
        self.root = root
        self.prefix = root / "python"
        self.record = self.prefix / "kazma-packages.json"
        self.lock = root / "uv.lock"
        self.calls = []
        self.installed = {}
        self.uv = True
        self.failure = ""
        self.add("e2b")
        self.add("wcmatch", "10.1", "bracex>=2")
        self.add("bracex", "2.0")

    def add(self, name, version="1", requires=""):
        info = self.prefix / f"{name}-{version}.dist-info"
        info.mkdir(parents=True)
        text = f"Name: {name}\nVersion: {version}\n"
        if requires:
            text += f"Requires-Dist: {requires}\n"
        (info / "METADATA").write_text(text, encoding="utf-8")
        self.installed[name] = metadata.PathDistribution(info)
        return info

    def run(self, cmd, **kwargs):
        self.calls.append(cmd)
        if cmd[0] == "uv" and not self.uv:
            raise FileNotFoundError("uv")
        if "uninstall" in cmd:
            for name in cmd[cmd.index(sys.executable) + 1:]:
                del self.installed[name]
            failed = self.failure == "uninstall"
        elif update._WHOLE_PROBE in cmd:
            failed = self.failure == "before" or self.failure in ("import", "gone") and "wcmatch" not in self.installed
        elif "--no-deps" in cmd:
            failed = self.failure == "gone"
            for pin in [] if failed else cmd[cmd.index("--no-deps") + 1:]:
                name, version = pin.split("==")
                self.installed[name] = metadata.PathDistribution(self.prefix / f"{name}-{version}.dist-info")
        else:
            failed = self.failure == "install"
        return subprocess.CompletedProcess(cmd, int(failed), "", "fake error" if failed else "")

    def write_lock(self, *names):
        self.lock.write_text("version = 1\n" + "".join(
            f'[[package]]\nname = "{name}"\nversion = "1"\n' for name in names
        ), encoding="utf-8")

    def update(self, *names):
        self.write_lock(*names)
        assert update._reinstall_local(str(self.root))


@pytest.fixture
def machine(tmp_path, monkeypatch):
    m = _Machine(tmp_path)
    _junction(tmp_path / "linked", m.prefix)  # an install may be reached through a link
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "linked"))
    monkeypatch.setattr(metadata, "distributions", lambda: m.installed.values())
    monkeypatch.setattr(update, "_install_root", lambda: tmp_path)
    monkeypatch.setattr(update, "detect_install_type", lambda: "git")
    monkeypatch.setattr(update, "get_current_version", lambda: "1.0.0")
    monkeypatch.setattr(update, "_load_guard", lambda root: None)
    monkeypatch.setattr(update, "_launcher_refusal", lambda command: None)
    monkeypatch.setattr(update, "_update_state_path", lambda cwd: tmp_path / "state")
    monkeypatch.setattr(update, "_is_server_running", lambda port: False)
    monkeypatch.setattr(update, "_resolve_server_port", lambda: 9090)
    monkeypatch.setattr(update, "_cleanup_broken_distributions", lambda: None)
    monkeypatch.setattr(update, "detect_active_extras", lambda cwd: ["rag"])
    monkeypatch.setattr(update, "persist_extras", lambda extras: None)
    monkeypatch.setattr(update, "_REPAIR_PAUSE_S", 0)
    monkeypatch.setattr(update, "_run_cmd", m.run)
    monkeypatch.setattr(update, "_locked_versions", lambda cwd, folder:
                        (folder / "pins", "") if m.uv else (None, "uv is not installed"))
    return m


@pytest.mark.parametrize("uv", [True, False])
def test_success_clears_only_empty_records_before_checking_imports(tmp_path, monkeypatch, uv):
    import site

    packages = tmp_path / "Lib" / "site-packages"
    empty = packages / "old-1.dist-info"
    good = packages / "old-2.dist-info" / "METADATA"
    good.parent.mkdir(parents=True)
    good.write_text("Name: old\nVersion: 2\n", encoding="utf-8")
    monkeypatch.setattr(site, "getsitepackages", lambda: [str(tmp_path), str(packages)])
    monkeypatch.setattr(update, "_packages_in_use", lambda: False)
    monkeypatch.setattr(update, "_install_root", lambda: tmp_path)

    def install(cmd, **kwargs):
        if cmd[0] == "uv" and not uv:
            raise FileNotFoundError
        if "install" in cmd:
            (empty / "licenses").mkdir(parents=True)
        else:
            assert not empty.exists()
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(update, "_run_cmd", install)
    assert update._install_editable(str(tmp_path), ".", [], 10, [])
    assert good.is_file() and not empty.exists()


def test_a_record_without_a_name_does_not_stop_removal(machine):
    machine.update(*machine.installed)
    info = machine.add("broken")
    (info / "METADATA").unlink()
    (info / "RECORD").touch()
    machine.update("e2b")
    assert set(machine.installed) == {"e2b", "broken"}
    assert (info / "RECORD").exists()


def test_wcmatch_and_its_dependency_go_together(machine, capsys):
    machine.update(*machine.installed)
    assert "Removed" not in capsys.readouterr().out
    machine.calls.clear()
    machine.update("e2b")
    assert set(machine.installed) == {"e2b"}
    install, before, remove, after = machine.calls
    assert "install" in install and before == after and update._WHOLE_PROBE in before
    assert remove == ["uv", "pip", "uninstall", "--python", sys.executable, "bracex", "wcmatch"]
    assert "Removed 2 packages that only the older version used: bracex, wcmatch." in capsys.readouterr().out


@pytest.mark.parametrize("reason", ["unrecorded", "upgraded", "locked", "required", "extra", "requested", "outside"])
def test_each_reason_alone_keeps_the_package(machine, reason):
    info = machine.add("zope-interface")
    machine.update("e2b", *([] if reason == "unrecorded" else ["zope-interface"]))
    if reason == "upgraded":
        machine.add("zope-interface", "2")
    if reason == "required":
        machine.add("other", requires="Zope.Interface>=1")
    if reason == "extra":
        machine.add("other", requires='Zope.Interface[docs] ; extra == "unused"')
    if reason == "requested":
        (info / "INSTALLER").write_text("uv\n", encoding="utf-8")
        (info / "REQUESTED").touch()
    if reason == "outside":
        machine.installed["zope-interface"] = metadata.PathDistribution(copytree(info, machine.root / info.name))
    machine.update("e2b", *(["Zope.Interface"] if reason == "locked" else []))
    assert not any("uninstall" in cmd for cmd in machine.calls)


@pytest.mark.parametrize(("installer", "goes"), [("uv", True), ("pip", False), (None, False)])
def test_a_mark_the_update_itself_made_keeps_nothing(machine, installer, goes):
    """uv up to 0.13 marks every pinned package as asked for by name: 325 of 325 in a real install."""
    info = machine.add("zope-interface")
    (info / "REQUESTED").touch()
    if installer:
        (info / "INSTALLER").write_text(f"{installer}\n", encoding="utf-8")
    machine.update("e2b", "wcmatch", "bracex", "zope-interface")
    machine.update("e2b", "wcmatch", "bracex")
    assert ("zope-interface" not in machine.installed) is goes


def test_an_update_whose_clean_up_broke_kazma_says_so(machine, capsys):
    machine.update(*machine.installed)
    machine.write_lock("e2b")
    machine.failure = "gone"
    assert not update._reinstall_local(str(machine.root))
    assert "so did restoring bracex==2.0, wcmatch==10.1" in capsys.readouterr().out


def test_protected_parts_and_one_package(machine, capsys):
    for name in ("kazma", "kazma-core", "pip", "wheel", "setuptools", "uv"):
        machine.add(name)
    machine.update(*machine.installed)
    machine.write_lock("e2b", "bracex")
    update.run(["--reinstall", "-y"])
    assert [cmd for cmd in machine.calls if "uninstall" in cmd] == [
        ["uv", "pip", "uninstall", "--python", sys.executable, "wcmatch"]]
    assert "Removed 1 package that only" in capsys.readouterr().out


@pytest.mark.parametrize("damage", [None, "{", '{"packages":{"wcmatch":"10.1","bad":2},"kept":{}}'])
def test_first_record_is_only_installed_lock_entries(machine, damage):
    if damage:
        machine.record.write_text(damage, encoding="utf-8")
    machine.update("e2b", "absent", "bracex")
    assert json.loads(machine.record.read_text()) == {"packages": {"e2b": "1", "bracex": "2.0"}, "kept": {}, "marked": []}
    assert not any("uninstall" in cmd for cmd in machine.calls)


@pytest.mark.parametrize("why", ["missing", "invalid", "empty", "stale", "server", "install", "before", "check",
                                 "metadata", "write", "no uv"])
def test_no_cleanup_or_record_change(machine, why, monkeypatch):
    machine.update(*machine.installed)
    old = machine.record.read_bytes()
    machine.write_lock("e2b")
    machine.calls.clear()
    if why == "missing":
        machine.lock.unlink()
    if why in ("invalid", "empty"):
        machine.lock.write_text("[" if why == "invalid" else "package = []", encoding="utf-8")
    if why == "stale":
        monkeypatch.setattr(update, "_locked_versions", lambda *args: (None, "stale"))
    if why == "server":
        monkeypatch.setattr(update, "_is_server_running", lambda port: bool(machine.calls))
    if why == "metadata":
        machine.add("unknown", requires="???")
    if why == "write":
        monkeypatch.setattr(atomic_files, "replace_shared", mock.Mock(side_effect=PermissionError("read only")))
    machine.uv = why != "no uv"
    if why == "check":
        update.run(["--check", "--reinstall", "-y"])
        assert not machine.calls
    else:
        machine.failure = why
        assert update._reinstall_local(str(machine.root)) == (why not in {"install", "before"})
    assert not any("uninstall" in cmd for cmd in machine.calls)
    assert machine.record.read_bytes() == old


@pytest.mark.parametrize("failure", ["uninstall", "import"])
def test_restore_exact_versions_and_never_retry(machine, failure, capsys):
    machine.update(*machine.installed)
    machine.failure = failure
    machine.update("e2b")
    assert machine.calls[-2] == ["uv", "pip", "install", "--python", sys.executable, "--reinstall", "--no-deps",
                                 "bracex==2.0", "wcmatch==10.1"]
    assert update._WHOLE_PROBE in machine.calls[-1]
    assert "restored" in capsys.readouterr().out
    assert "fake error" in (machine.root / ".kazma/update.log").read_text(encoding="utf-8")
    assert json.loads(machine.record.read_text())["kept"] == {"bracex": "2.0", "wcmatch": "10.1"}
    machine.failure = ""
    machine.update("e2b")
    machine.update(*machine.installed)
    machine.update("e2b")
    assert sum("uninstall" in cmd for cmd in machine.calls) == 1


def test_child_reports_cleanup(machine, monkeypatch, capsys):
    line = "Removed 1 package that only the older version used: wcmatch."
    monkeypatch.setattr(update, "_run_cmd", lambda *a, **kw: subprocess.CompletedProcess([], 0, line, ""))
    assert update._reinstall_via_subprocess(str(machine.root))
    assert line in capsys.readouterr().out


def test_source_release_uses_the_same_cleanup(machine, monkeypatch):
    machine.update(*machine.installed)
    machine.write_lock("e2b")
    release = update.ReleaseInfo("1.0.1", source_url="fake")
    applied = release_tree.Applied(machine.root, machine.root, "1.0.0", release.version)
    monkeypatch.setattr(update, "_download_source", lambda *args: machine.root)
    monkeypatch.setattr(release_tree, "apply_archive", lambda *args: applied)
    monkeypatch.setattr(update, "_reinstall_via_subprocess", update._reinstall_local)
    assert update.do_release_update(release, machine.root, "update", finishing=True)
    assert set(machine.installed) == {"e2b"}
