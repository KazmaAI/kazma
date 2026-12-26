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
        if "tar" in argv:
            name = "graph" if any("src=graph," in arg for arg in argv) else "detached"
            events.append("save " + name)
            if name in faults:
                kw["stdout"].write(b"partial")
                return subprocess.CompletedProcess(argv, 1)
            if "empty" not in faults:
                with tarfile.open(fileobj=kw["stdout"], mode="w|") as archive:
                    info = tarfile.TarInfo(name)
                    info.size = 3
                    archive.addfile(info, io.BytesIO(b"abc"))
            return subprocess.CompletedProcess(argv, 0)
        if "volume" in argv and "rm" in argv:
            events.append("remove graph")
        if "compose" in argv:
            events.append("remove container")
        return subprocess.CompletedProcess(argv, int("/Query" in argv), "", "")

    def inventory(run, *args):
        if args == ("volume", "ls", "-q"):
            if "changed" in faults and "save detached" in events:
                return 0, "detached\nnew\n"
            return int("listing" in faults), "detached\n"
        if "inspect" in args:
            return 0, "/var/lib/docker/volumes/detached/_data"
        return 0, ""

    monkeypatch.setattr(engine, "_docker", inventory)
    monkeypatch.setattr(engine, "_distro_present", lambda run: True)
    monkeypatch.setattr(engine, "remove", lambda run: (True, events.append("remove engine") or "removed"))
    monkeypatch.setattr(docker_cli, "docker_argv", lambda args: ["fake", *args])
    monkeypatch.setattr(cs, "_image_state", lambda svc, *a, **kw: cs.ImageState(
        svc, "current" if svc.part == "graph_neo4j" else "absent", volumes=("graph",), image_id="sha256:abc"))
    machine = un.Machine("windows", tmp_path, data, tmp_path / "home", tmp_path, run=run,
                         record={"container_engine": {"installed": True}})
    return machine, events, faults


@pytest.mark.parametrize("missing", [False, True])
def test_both_archives_move_with_data(computer, missing):
    machine, events, _ = computer
    if missing:
        machine.data.rmdir()
    assert un.main(["--remove-data", "-y"], machine=machine) == un.EXIT_DONE
    assert events == ["remove container", "save graph", "remove graph", "save detached", "remove engine"]
    archives = list(machine.user_home.glob("Kazma-uninstalled-*/data/*.tar"))
    names = []
    for path in archives:
        with tarfile.open(path) as archive:
            names.extend(archive.getnames())
    assert sorted(names) == ["detached", "graph"]


@pytest.mark.parametrize("fault", ["graph", "empty", "detached", "listing", "changed"])
def test_failure_keeps_volume_and_engine(computer, fault):
    machine, events, faults = computer
    faults.add(fault)
    said = []
    assert un.main(["--remove-data", "-y"], machine=machine, say=said.append) == un.EXIT_NOT_DONE
    assert "remove engine" not in events
    if fault in ("graph", "empty"):
        assert "remove graph" not in events
    assert any("NOT DONE" in line and "engine" in line and "kept" in line for line in said)
    assert all(tarfile.is_tarfile(path) for path in machine.user_home.rglob("*.tar"))


def test_purge_skips_archives(computer):
    machine, events, _ = computer
    assert un.main(["--remove-data", "--purge", "-y"], machine=machine) == un.EXIT_DONE
    assert events == ["remove container", "remove graph", "remove engine"]
    assert not machine.data.exists()
