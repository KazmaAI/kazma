"""Fake Docker and engine for uninstall's volume_backup.py path."""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
from kazma_cli import uninstall as un
from kazma_core import container_engine_setup as engine
from kazma_core import container_services as cs
from kazma_core import docker_cli, paths, store_registry as reg, volume_backup as vb
from kazma_core.memory.memory_stores import ERASURE_HORIZON
from kazma_core.security import file_access


@pytest.fixture
def computer(tmp_path, monkeypatch):
    events, faults = [], set()
    (data := tmp_path / "data").mkdir()

    def run(argv, **kw):
        if "--pause" in argv:
            events.append("guard")
        if "tar" in argv:
            name = "graph" if any("src=graph," in arg for arg in argv) else "detached"
            events.append("save " + name)
            if faults & {"interrupt", "locked"}:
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
            assert kw["env"] == {**os.environ, "WSL_UTF8": "1"}
            error = "WSL starting\n\ntar: permission denied password=demoSecret\ntar: Exiting with failure status due to previous errors".encode("utf-16-le")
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
            return 0, "/elsewhere" if "mount" in faults else "/var/lib/docker/volumes/detached/_data"
        return 0, ""

    monkeypatch.setattr(engine, "_docker", inventory)
    monkeypatch.setattr(engine, "_distro_present", lambda run: True)
    monkeypatch.setattr(engine, "remove", lambda run: (True, events.append("remove engine") or "removed"))
    monkeypatch.setattr(docker_cli, "docker_argv", lambda args: ["fake", *args])
    monkeypatch.setattr(cs, "_image_state", lambda svc, *a, **kw: cs.ImageState(
        svc, "current" if svc.part == "graph_neo4j" and "remove container" not in events else "absent", volumes=("graph",), image_id="sha256:abc"))
    machine = un.Machine("windows", tmp_path, data, tmp_path / "home", tmp_path, run=run,
                         record={"container_engine": {"installed": True}})
    said = []
    def execute(*extra):
        return un.main(["--remove-data", "-y", *extra], machine=machine, say=said.append)
    return machine, events, faults, said, execute


@pytest.mark.parametrize("missing", [False, True])
def test_both_archives_move_with_data(computer, missing):
    machine, events, _, _, execute = computer
    if missing:
        machine.data.rmdir()
    assert execute() == un.EXIT_DONE
    assert events == ["guard", "stop", "save graph", "remove container", "remove graph", "save detached", "remove engine"]
    names = []
    for path in machine.user_home.glob("Kazma-uninstalled-*/data/*.tar"):
        with tarfile.open(path) as archive:
            names.extend(archive.getnames())
    assert sorted(names) == ["detached", "graph"]


@pytest.mark.parametrize("fault", """
    graph empty detached listing changed busy driver mount exit cut stop private
    foreign admin unregister taken interrupt creating locked purge retry
""".split())
def test_uninstall(computer, fault, monkeypatch):
    machine, events, faults, said, execute = computer
    faults.add(fault)
    if fault == "purge":
        assert execute("--purge") == 0 and not machine.data.exists()
        assert events == ["guard", "remove container", "remove graph", "remove engine"]
        return
    if fault in ("interrupt", "creating", "locked"):
        old = machine.data / "volume-old.tar"
        old.write_bytes(b"keep")
        def interrupt(path):
            path.touch(exist_ok=False)
            raise KeyboardInterrupt
        def locked(path, **kw):
            assert path.suffix == ".partial"
            raise PermissionError
        with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
            if fault == "creating":
                patch.setattr(file_access, "create_private", interrupt)
            if fault == "locked":
                patch.setattr(Path, "unlink", locked)
            execute()
        assert bool(list(machine.data.glob("*.partial"))) == (fault == "locked")
        assert list(machine.data.glob("*.tar")) == [old]
        faults.clear()
        assert execute() == 0 and not list(machine.root.rglob("*.partial"))
        assert next(machine.root.rglob(old.name)).read_bytes() == b"keep"
        return
    taken = machine.data / "volume-graph-fixed.tar.partial"
    if fault == "taken":
        taken.write_bytes(b"taken")
        monkeypatch.setattr(vb.uuid, "uuid4", lambda: type("Fixed", (), {"hex": "fixed"}))
    if fault == "private":
        monkeypatch.setattr(file_access, "create_private", lambda path: False)
    if fault == "unregister":
        monkeypatch.setattr(engine, "remove", lambda run: (False, "unregister failed"))
    if fault == "retry":
        machine.os_name = "linux"
        faults.add("graph")
    machine.admin = fault != "admin"
    assert execute() == un.EXIT_NOT_DONE and machine.data.exists()
    assert "remove engine" not in events and "NOT DONE" in str(said)
    if fault in ("admin", "foreign"):
        assert not events and (fault == "admin" or "foreign-db" in str(said))
    elif fault == "retry":
        assert "engine kept" not in str(said)
        faults.clear()
        assert execute() == 0 and events.count("save graph") == 2 and events[-1] == "remove graph"
        assert list(machine.root.glob("Kazma-uninstalled-*/data/volume-graph-*.tar"))
    elif fault == "unregister":
        assert "unregister failed" in str(said) and "engine kept" not in str(said)
    elif fault != "stop":
        assert any("engine kept" in line and "NOT DONE" in line for line in said)
    if fault == "busy":
        assert "writer" in str(said)
    if fault == "exit":
        assert "WSL starting; tar: permission denied" in str(said)
        assert "demoSecret" not in str(said) and "previous errors" not in str(said)
    if fault in ("private", "taken"):
        assert "save graph" not in events and (fault == "private" or taken.read_bytes() == b"taken")
    if fault in ("graph", "empty", "cut", "exit", "stop", "private"):
        assert not {"remove container", "remove graph"}.intersection(events)
    assert all(tarfile.is_tarfile(path) for path in machine.user_home.rglob("*.tar"))


@pytest.mark.parametrize("suffix", [".tar", ".tar.partial"])
def test_registry(suffix):
    name = "volume-graph-ab12" + suffix
    for write in (True, False):
        assert reg.is_kazma_store(paths.data_dir() / name, write=write)
        assert not reg.is_kazma_store(paths.data_dir() / "workspace/volume-1.tar", write=write)
    assert reg.kept_out_of_backups(name) and not reg.carried_in_bundle(name)
    assert "volume-*" + suffix in str(ERASURE_HORIZON)
