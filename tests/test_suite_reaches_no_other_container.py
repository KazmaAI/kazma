"""A test run cannot reach a Docker container it did not make.

``tests/_container_guard.py`` and the root ``conftest.py``: the product's
default container is taken away from the run and from what it starts, and a
docker call on a container that stood before the run is refused before it
starts. No engine is asked here: what stands is planted.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import _container_guard as guard
from tests import _egress_guard

#: An install's own containers, as they stand on a developer's machine.
LIVE = "kazma-db-win"
LIVE_ID = "0123456789abcdef" * 4
WSL = ["wsl.exe", "-d", "kazma-engine", "-u", "root", "--exec", "docker"]


@pytest.fixture
def engine(monkeypatch):
    """An engine where an install's containers stand; what is started on it is recorded, never started."""
    started: list = []
    monkeypatch.setattr(guard, "_standing", {})
    monkeypatch.setattr(guard, "_own", {"kazma-drill-pg"})
    monkeypatch.setattr(guard, "_list_standing", lambda _call, _env: (
        frozenset({LIVE, "kazma-db", LIVE_ID, "kazma-drill-pg"}), frozenset({"kazma"})))
    monkeypatch.setattr(guard, "_real_init", lambda _self, args, *_a, **_k: started.append(args))
    return started


def _start(args, **kwargs) -> None:
    process = subprocess.Popen.__new__(subprocess.Popen)
    process._child_created = False  # nothing started: nothing for __del__ to wait for
    process.returncode = 0
    subprocess.Popen.__init__(process, args, **kwargs)


@pytest.mark.parametrize("args", [
    ["docker", "exec", "-i", LIVE, "pg_dump"],
    ["docker", "exec", "kazma-db", "which", "pg_dump"],  # the product's own first question
    [r"C:\Program Files\Docker\Docker\resources\bin\docker.exe", "--context", "desktop-linux", "stop", LIVE],
    [*WSL, "exec", "-i", "-e", "PGPASSWORD", LIVE, "pg_restore"],
    ["docker", "container", "rm", "-f", LIVE],
    ["docker", "kill", LIVE_ID[:12]],
    ["docker", "cp", f"{LIVE}:/var/lib/postgresql/data", "out"],
    ["docker", "restart", "kazma-drill-pg", LIVE],
    ["docker", "compose", "-p", "kazma", "down", "-v"],
    ["docker", "compose", "--project-name=kazma", "stop"],
    f"cd /srv && docker stop {LIVE}",
    ["bash", "-c", f"docker ps; docker exec '{LIVE}' psql"],
])
def test_a_call_on_a_container_that_stood_is_refused_and_fails_the_test(args, engine):
    with pytest.raises(guard.ContainerRefusedError, match="did not make"):
        _start(args)
    # Noted, so a test whose code swallows the error fails all the same.
    [hit] = _egress_guard._take()
    assert "before the run" in hit and engine == []


@pytest.mark.parametrize("args", [
    ["docker", "exec", "kazma-drill-pg", "pg_isready"],  # the run named it
    ["docker", "ps", "-a"],
    ["docker", "run", "--rm", "postgres:18", "pg_dump", "--version"],
    ["docker", "compose", "-p", "kazmapgdrill1", "down"],
    ["git", "add", LIVE],
    [sys.executable, "-c", f"print('docker stop {LIVE}')"],
])
def test_a_call_on_its_own_containers_or_none_is_made(args, engine):
    _start(args)
    assert engine == [args] and _egress_guard._take() == []


def test_a_container_made_by_the_run_is_its_own_on_every_route(engine, monkeypatch):
    """Made through one spelling of the engine, removed through another that lists it as standing."""
    _start(["docker", "run", "-d", "--name", "mine", "postgres:18"])
    monkeypatch.setattr(guard, "_list_standing", lambda _call, _env: (frozenset({"mine", LIVE}), frozenset()))
    _start(["docker", "--context", "desktop-linux", "rm", "-f", "mine"])
    with pytest.raises(guard.ContainerRefusedError):
        _start(["docker", "--context", "desktop-linux", "rm", "-f", LIVE])
    # A name that stood does not become the run's by asking for it again.
    with pytest.raises(guard.ContainerRefusedError):
        _start(["docker", "--context", "desktop-linux", "run", "--name", LIVE, "x"])
        _start(["docker", "--context", "desktop-linux", "rm", "-f", LIVE])
    assert len(_egress_guard._take()) == 2


def test_what_stands_is_read_before_the_first_test_that_runs_containers(engine, monkeypatch):
    """A container a test's child process makes is then not one that stood --
    and nothing of the product is opened to read it."""
    from types import SimpleNamespace

    from kazma_core import docker_cli

    monkeypatch.setattr(docker_cli, "docker_command", lambda *_a, **_k: pytest.fail("the product was asked"))
    marked = SimpleNamespace(get_closest_marker=lambda name: name == "real_docker" or None)
    plain = SimpleNamespace(get_closest_marker=lambda _name: None)
    config = SimpleNamespace(option=SimpleNamespace(collectonly=False))
    guard.pytest_collection_finish(SimpleNamespace(config=config, items=[plain]))
    assert guard._standing == {}  # a run with no such test asks no engine
    guard.pytest_collection_finish(SimpleNamespace(config=config, items=[plain, marked]))
    assert len(guard._standing) == 1
    monkeypatch.setattr(guard, "_list_standing", lambda _call, _env: (frozenset({"made-by-a-child"}), frozenset()))
    _start([r"C:\Docker\docker.exe", "rm", "-f", "made-by-a-child"])
    assert _egress_guard._take() == []


def test_a_stand_in_docker_is_no_engine(engine, tmp_path):
    fake = tmp_path / "docker.exe"
    _start([str(fake), "exec", LIVE, "x"])
    assert engine == [[str(fake), "exec", LIVE, "x"]]


# ── the default, taken away from the run and what it starts ──────────────


def _tools_of(env: dict[str, str]) -> str:
    """What a process started with *env*, on a machine with no pg_dump, finds."""
    code = ("import subprocess\nfrom kazma_core.migration import pg_bridge as b\n"
            "b.shutil.which = lambda _n: None\nb._installed_tool = lambda _t: None\n"
            "import kazma_core.docker_cli as d\n"
            "d.docker_command = lambda args, **_k: print('ASKED', args[1])\n"
            "try:\n    b.resolve_pg_dump()\nexcept b.PgToolNotFound as exc:\n    print('REFUSED', exc)\n")
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_a_run_that_names_no_container_has_none_and_its_children_neither():
    named = os.environ["KAZMA_DB_CONTAINER"]
    if os.environ.get("KAZMA_TEST_ALLOW_REAL_DB") != "1":
        assert named == "-"
    if named == "-":
        assert "ASKED" not in _tools_of(dict(os.environ))
    # Control: without the root conftest's value the child asks the install's container.
    assert "ASKED kazma-db" in _tools_of({k: v for k, v in os.environ.items() if k != "KAZMA_DB_CONTAINER"})


def test_the_guard_reads_every_process_of_the_run():
    """Registered for every testpath, and in place now."""
    root = Path(__file__).resolve().parents[1]
    assert '"tests._container_guard"' in (root / "conftest.py").read_text(encoding="utf-8")
    assert subprocess.Popen.__init__ is guard._guarded_init
