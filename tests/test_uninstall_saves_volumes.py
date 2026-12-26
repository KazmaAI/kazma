"""Fake Docker and engine for uninstall's volume_backup.py path."""

from __future__ import annotations

import io
import subprocess
import tarfile

import pytest
from kazma_cli import uninstall as un
from kazma_core import container_engine_setup as engine
from kazma_core import container_services as cs
from kazma_core import docker_cli


@pytest.fixture
def computer(tmp_path, monkeypatch):
    events = []
    faults = set()
    data = tmp_path / "data"
    data.mkdir()

    def run(argv, **kw):
        if "--pause" in argv:
            events.append("guard")
        if "tar" in argv:
            name = "graph" if any("src=graph," in arg for arg in argv) else "detached"
            events.append("save " + name)
            if "interrupt" in faults:
                kw["stdout"].write(b"partial")
                assert kw["stdout"].name.endswith(".tar.partial")
                raise KeyboardInterrupt
            if name == "graph":
                assert argv[argv.index("--log-driver") + 1] == "none"
                assert "readonly" in next(arg for arg in argv if "src=graph," in arg).split(",")
            if name in faults:
                kw["stdout"].write(b"partial")
                return subprocess.CompletedProcess(argv, 1)
            if "empty" not in faults:
                with tarfile.open(fileobj=kw["stdout"], mode="w|") as archive:
                    info = tarfile.TarInfo(name)
                    info.size = 3
                    archive.addfile(info, io.BytesIO(b"abc"))
            if "cut" in faults:
                kw["stdout"].truncate(1024)
            error = b"\n  \ntar: permission denied\ntar: Exiting with failure status due to previous errors\n"
            return subprocess.CompletedProcess(argv, int("exit" in faults), stderr=error)
        if "volume" in argv and "rm" in argv:
            events.append("remove graph")
        if "compose" in argv:
            events.append("stop" if "stop" in argv else "remove container")
            if "stop" in faults:
                return subprocess.CompletedProcess(argv, 1, "", "stop failed")
        return subprocess.CompletedProcess(argv, int("/Query" in argv), "", "")

    def inventory(run, *args):
        if args == ("volume", "ls", "-q"):
            if "changed" in faults and "save detached" in events:
                return 0, "detached\nnew\n"
            return (1, "") if "listing" in faults else (0, "detached\n")
        if args[0] == "ps":
            if "--filter" in args:
                return 0, "writer" if "busy" in faults and "{{.Names}}" in args else ""
            return 0, "foreign-db" if "foreign" in faults else ""
        if "inspect" in args:
            if "driver" in faults and '.Driver "local"' in args[-2]:
                return 0, ""
            if "mount" in faults:
                return 0, "/elsewhere"
            return 0, "/var/lib/docker/volumes/detached/_data"
        return 0, ""

    monkeypatch.setattr(engine, "_docker", inventory)
    monkeypatch.setattr(engine, "_distro_present", lambda run: True)
    monkeypatch.setattr(engine, "remove", lambda run: (True, events.append("remove engine") or "removed"))
    monkeypatch.setattr(docker_cli, "docker_argv", lambda args: ["fake", *args])
    monkeypatch.setattr(cs, "_image_state", lambda svc, *a, **kw: cs.ImageState(
        svc, "current" if svc.part == "graph_neo4j" and "remove container" not in events else "absent", volumes=("graph",), image_id="sha256:abc"))
    machine = un.Machine("windows", tmp_path, data, tmp_path / "home", tmp_path, run=run,
                         record={"container_engine": {"installed": True}})
    return machine, events, faults


@pytest.mark.parametrize("missing", [False, True])
def test_both_archives_move_with_data(computer, missing):
    machine, events, _ = computer
    if missing:
        machine.data.rmdir()
    assert un.main(["--remove-data", "-y"], machine=machine) == un.EXIT_DONE
    assert events == ["guard", "stop", "save graph", "remove container", "remove graph", "save detached", "remove engine"]
    archives = list(machine.user_home.glob("Kazma-uninstalled-*/data/*.tar"))
    names = []
    for path in archives:
        with tarfile.open(path) as archive:
            names.extend(archive.getnames())
    assert sorted(names) == ["detached", "graph"]


@pytest.mark.parametrize("fault", ["graph", "empty", "detached", "listing", "changed", "busy", "driver", "mount",
                                   "exit", "cut", "stop", "private"])
def test_failure_keeps_volume_and_engine(computer, fault, monkeypatch):
    from kazma_core.security import file_access

    if fault == "private":
        monkeypatch.setattr(file_access, "create_private", lambda path: False)
    machine, events, faults = computer
    faults.add(fault)
    said = []
    assert un.main(["--remove-data", "-y"], machine=machine, say=said.append) == un.EXIT_NOT_DONE
    assert "remove engine" not in events
    if fault == "busy":
        assert "writer" in str(said)
    if fault == "exit":
        assert "permission denied" in str(said)
    if fault == "private":
        assert "save graph" not in events
    if fault in ("graph", "empty", "cut", "exit", "stop", "private"):
        assert "remove container" not in events
        assert "remove graph" not in events
    assert any("NOT DONE" in line for line in said) and machine.data.exists()
    if fault != "stop":
        assert any("engine kept" in line and "NOT DONE" in line for line in said)
    assert all(tarfile.is_tarfile(path) for path in machine.user_home.rglob("*.tar"))


@pytest.mark.parametrize("creating", [False, True])
def test_interrupted_save(computer, creating, monkeypatch):
    if creating:
        from kazma_core.security import file_access

        def interrupt(path):
            path.touch(exist_ok=False)
            raise KeyboardInterrupt

        monkeypatch.setattr(file_access, "create_private", interrupt)
    machine, _, faults = computer
    faults.add("interrupt")
    with pytest.raises(KeyboardInterrupt):
        un.main(["--remove-data", "-y"], machine=machine)
    assert not list(machine.data.glob("volume-*"))


def test_purge_skips_archives(computer):
    machine, events, _ = computer
    assert un.main(["--remove-data", "--purge", "-y"], machine=machine) == un.EXIT_DONE
    assert events == ["guard", "remove container", "remove graph", "remove engine"]
    assert not machine.data.exists()


def test_retry(computer):
    machine, events, faults = computer
    machine.os_name = "linux"
    faults.add("graph")
    said = []
    assert un.main(["--remove-data", "-y"], machine=machine, say=said.append) == 1
    assert "engine kept" not in str(said)
    faults.clear()
    assert un.main(["--remove-data", "-y"], machine=machine) == 0
    assert events.count("save graph") == 2 and events[-1] == "remove graph"
    assert list(machine.user_home.glob("Kazma-uninstalled-*/data/volume-graph-*.tar"))


def test_foreign(computer):
    machine, events, faults = computer
    faults.add("foreign")
    said = []
    assert un.main(["--remove-data", "-y"], machine=machine, say=said.append) == 1
    assert not events and "foreign-db" in str(said)


def test_partial_engine_removal(computer, monkeypatch):
    machine, _, _ = computer
    monkeypatch.setattr(engine, "remove", lambda run: (False, "unregister failed"))
    said = []
    assert un.main(["--remove-data", "-y"], machine=machine, say=said.append) == 1
    assert "unregister failed" in str(said) and "engine kept" not in str(said)
    assert machine.data.exists()


def test_admin_before_stop(computer):
    machine, events, _ = computer
    machine.admin = False
    assert un.main(["--remove-data", "-y"], machine=machine) == 1
    assert not events and machine.data.exists()
