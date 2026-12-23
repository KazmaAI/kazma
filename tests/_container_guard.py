"""No test reaches a Docker container the run did not make (2026-12-23).

A pytest plugin, registered by the root ``conftest.py`` for every testpath.

``pg_bridge`` runs ``pg_dump`` in the container ``KAZMA_DB_CONTAINER``
names, or in ``kazma-db`` when nothing names one: an install's own
database, on a developer's machine. A test there with no ``pg_dump`` asked
that container for it. Two doors:

* **The default is taken away.** The root conftest sets
  ``KAZMA_DB_CONTAINER=-``, no container, unless the run opted in to a real
  database and named the container itself (the CI drills do). A process a
  test starts inherits it.
* **Every docker call of this process is read.** The containers that stand
  before the first test that runs real ones (``real_docker``), or before an
  engine's first call, are not the run's. A call that names one of them --
  ``exec``, ``stop``, ``rm``, ``cp`` ..., or a compose project of one -- is
  refused before it starts, on either docker route or in a shell line, and
  the test fails with the call site whatever the code under test did with
  the error. The containers the run named (:data:`NAMED_BY`) or made under a
  name stay open to it.

A stand-in ``docker`` in the temp folder is no engine and is let through.
``tests/test_suite_reaches_no_other_container.py`` holds both doors.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests import _egress_guard

#: Where a run names the containers it may reach.
NAMED_BY = ("KAZMA_DB_CONTAINER", "KAZMA_TEST_PG_OUTAGE_CONTAINER")
#: docker's own options that take a value, before the command.
_GLOBAL_VALUES = frozenset({"--config", "-c", "--context", "-H", "--host", "-l", "--log-level", "--tlscacert",
                            "--tlscert", "--tlskey"})
#: Commands that act on, or read inside, a container that is there.
_REACH = frozenset({"attach", "commit", "cp", "diff", "exec", "export", "inspect", "kill", "logs", "pause", "port",
                    "rename", "restart", "rm", "start", "stats", "stop", "top", "unpause", "update", "wait"})
_LISTING = ("ps", "-a", "--no-trunc", "--format", '{{.ID}}\t{{.Names}}\t{{.Label "com.docker.compose.project"}}')

#: What chooses an engine in a call's environment.
_ENGINE_ENV = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")
_SHELLS = frozenset({"sh", "bash", "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "bash.exe"})

_real_init = subprocess.Popen.__init__
#: Each engine -> the ids and names, and the compose projects, that stood on it.
_standing: dict[tuple[str, ...], tuple[frozenset[str], frozenset[str]]] = {}
#: The containers the run named, and those this process made under a name.
_own: set[str] = set()


class ContainerRefusedError(PermissionError):
    """A docker call of a test on a container the run did not make."""


@dataclass(frozen=True)
class Call:
    """One docker call: how its program is started, docker's own options, and the command."""

    program: tuple[str, ...]
    options: tuple[str, ...]
    command: tuple[str, ...]


def _base(word: str) -> str:
    return word.replace("\\", "/").rpartition("/")[2].lower()


def docker_calls(args: Any) -> list[Call]:
    """The docker calls *args* makes, by the product's reading of its two
    routes, or each one of a shell line (``cd x && docker stop y``)."""
    from kazma_core.docker_cli import docker_args_start

    line = isinstance(args, (str, bytes))
    words = [os.fsdecode(args)] if line or not isinstance(args, Sequence) else [os.fsdecode(a) for a in args]
    starts: list[tuple[int, int]] = []  # where the program is, where docker's arguments begin
    if line or words and _base(words[0]) in _SHELLS:
        words = " ".join(words).replace(";", " ; ").replace("&&", " && ").replace("|", " | ").split()
        words = [word.strip("\"'()") for word in words]
        starts = [(i, i + 1) for i, word in enumerate(words) if _base(word) in ("docker", "docker.exe")]
    elif (start := docker_args_start(words)) is not None:
        starts = [(0, start)]
    calls = []
    for program, start in starts:
        at = start
        while at < len(words) and words[at].startswith("-"):
            at += 2 if words[at] in _GLOBAL_VALUES else 1
        end = next((i for i in range(at, len(words)) if line and words[i] in (";", "&&", "|", "||")), len(words))
        command = words[at + 1:end] if words[at:at + 1] == ["container"] else words[at:end]
        calls.append(Call(tuple(words[program:start]), tuple(words[start:at]), tuple(command)))
    return calls


def _is_stand_in(program: str) -> bool:
    try:
        return Path(program).is_absolute() and Path(program).resolve().is_relative_to(
            Path(tempfile.gettempdir()).resolve())
    except OSError:
        return False


def _list_standing(call: Call, env: Mapping[str, str] | None) -> tuple[frozenset[str], frozenset[str]]:
    """What stands on *call*'s engine now; nothing where no engine answers
    (nor can the call then reach anything)."""
    process = subprocess.Popen.__new__(subprocess.Popen)
    try:
        _real_init(process, [*call.program, *call.options, *_LISTING], stdin=subprocess.DEVNULL,
                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    except OSError:
        return frozenset(), frozenset()
    try:
        out = process.communicate(timeout=60)[0].decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise ContainerRefusedError("docker did not say which containers stand: no call is let through") from None
    rows = [(line.split("\t") + ["", ""])[:3] for line in out.splitlines() if line.strip()]
    containers = {name for ident, names, _project in rows for name in (ident, *names.split(",")) if name}
    return frozenset(containers), frozenset(project for *_row, project in rows if project)


def _option(command: Sequence[str], *names: str) -> str:
    for i, word in enumerate(command):
        if word in names and i + 1 < len(command):
            return command[i + 1]
        if word.startswith(tuple(f"{name}=" for name in names if name.startswith("--"))):
            return word.partition("=")[2]
    return ""


def _refusal(call: Call, env: Mapping[str, str] | None) -> str:
    """Why *call* may not be made, or ""."""
    if not call.command or _is_stand_in(call.program[0]):
        return ""
    chosen = env if env is not None else os.environ
    engine = ("wsl" if _base(call.program[0]).startswith("wsl") else "cli", *call.options,
              *(chosen.get(name, "") for name in _ENGINE_ENV))
    if engine not in _standing:
        _standing[engine] = _list_standing(call, env)
    containers, projects = _standing[engine]
    verb, *rest = call.command
    if verb == "compose":
        project = _option(rest, "-p", "--project-name") or chosen.get("COMPOSE_PROJECT_NAME", "")
        return f"docker compose on the project {project}, which was there before the run" if project in projects else ""
    if verb in ("run", "create"):
        if (name := _option(rest, "--name")) and name not in containers:
            _own.add(name)
        return ""
    for word in rest if verb in _REACH else ():
        name = (word.partition(":")[0] if verb == "cp" else word).lstrip("/")
        found = name in containers or len(name) >= 12 and any(c.startswith(name) for c in containers)
        if found and name not in _own:
            return f"docker {verb} on the container {name}, which was there before the run"
    return ""


def refusal(args: Any, env: Mapping[str, str] | None = None) -> str:
    """Why this process may not be started, or "" (not docker's, or on its own containers)."""
    return next((why for call in docker_calls(args) if (why := _refusal(call, env))), "")


def _guarded_init(self: Any, args: Any, *more: Any, **kwargs: Any) -> None:
    why = refusal(args, kwargs.get("env"))
    if why:
        _egress_guard.note(why)
        self.returncode = -1  # Popen's own __del__ reads these
        self._child_created = False
        raise ContainerRefusedError(f"tests may not reach a container they did not make: {why}")
    _real_init(self, args, *more, **kwargs)


def install() -> None:
    """Read every docker call of this process from here on (idempotent)."""
    if subprocess.Popen.__init__ is _guarded_init:
        return
    _own.update(filter(None, (os.environ.get(name, "").strip() for name in NAMED_BY)))
    subprocess.Popen.__init__ = _guarded_init  # type: ignore[method-assign]


def pytest_configure(config: Any) -> None:
    install()


def pytest_collection_finish(session: Any) -> None:
    """Before the first test: a container a test's child process makes is
    then never taken for one that stood. The CLI itself, not the product's
    ``docker_command``: that reads the stored engine choice, which would open
    the settings store and its pool before any fixture has set them up."""
    if not session.config.option.collectonly and any(i.get_closest_marker("real_docker") for i in session.items):
        refusal(["docker", "ps"])
