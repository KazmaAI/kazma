"""Moving Docker's Postgres to a new major: each step starts docker the way this machine does."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest
from kazma_core import postgres_compose_upgrade as upgrade


@pytest.mark.parametrize("docker, first", [("docker", ["docker"]), (lambda args: ["wsl.exe", "docker", *args], ["wsl.exe", "docker"])],
                         ids=["a program", "through Kazma's own engine"])
def test_the_last_step_takes_the_functions_away_however_docker_is_started(docker, first):
    """From 2026-11-26 ``docker`` could be a function, and this one step still put it in a command line: every
    move stopped here with an error. The one test of the whole move needs real containers, and ran in no job."""
    started, said = [], []

    def run(argv, **_):
        started.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    dep = SimpleNamespace(d=SimpleNamespace(docker=docker), name="kazma-db", user="kazma", database="kazma")
    upgrade._close_functions(dep, run, said.append)
    (argv,), wanted = started, [*first, "exec", "kazma-db", "psql"]
    assert argv[:len(wanted)] == wanted and all(isinstance(word, str) for word in argv) and not said
