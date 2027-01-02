"""Tests for the sandboxed Python code execution tool."""

from __future__ import annotations

import asyncio
import inspect
import os
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.tools import code_exec
from kazma_core.tools.code_exec import python_exec, use_docker_jail, reset_docker_probe



def _cli_route(args, env=None):
    """The jail's docker call on the Windows CLI route (docker_cli.docker_command)."""
    from kazma_core.docker_cli import DockerCommand

    return DockerCommand(["docker", *args], None, "cli")

@pytest.fixture(autouse=True)
def _force_local_sandbox(monkeypatch: pytest.MonkeyPatch):
    """Unit tests use local sandbox so CI does not require Docker."""
    monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "0")
    reset_docker_probe()
    yield
    reset_docker_probe()


class TestPythonExec:
    """Tests for python_exec tool."""

    @pytest.mark.asyncio
    async def test_python_exec_hello_world(self) -> None:
        """Simple print statement returns output."""
        result = await python_exec("print('hello world')")
        assert "[Exit code: 0]" in result
        assert "hello world" in result

    @pytest.mark.asyncio
    async def test_python_exec_syntax_error(self) -> None:
        """Bad syntax returns stderr with line info."""
        result = await python_exec("def foo(")
        assert "[Exit code:" in result
        assert "SyntaxError" in result

    @pytest.mark.asyncio
    async def test_python_exec_runtime_error(self) -> None:
        """NameError returns traceback in output."""
        result = await python_exec("print(undefined_variable)")
        assert "[Exit code:" in result
        assert "NameError" in result

    @pytest.mark.asyncio
    async def test_python_exec_timeout(self) -> None:
        """Infinite loop is killed after timeout."""
        result = await python_exec("while True: pass", timeout=2)
        assert "timed out" in result
        assert "124" in result or "2s" in result

    @pytest.mark.asyncio
    async def test_python_exec_multiline(self) -> None:
        """Multi-line script works correctly."""
        code = """
import math
for i in range(5):
    print(f"{i}: {math.factorial(i)}")
"""
        result = await python_exec(code)
        assert "[Exit code: 0]" in result
        assert "0: 1" in result
        assert "4: 24" in result

    @pytest.mark.asyncio
    async def test_python_exec_large_output(self) -> None:
        """Output exceeding 4000 chars is truncated."""
        code = "print('x' * 5000)"
        result = await python_exec(code)
        assert "truncated" in result
        assert len(result) < 5000

    @pytest.mark.asyncio
    async def test_python_exec_isolated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Isolated mode (-I) ignores caller-controlled import paths."""
        with tempfile.TemporaryDirectory() as tmpdir:
            module_path = os.path.join(tmpdir, "shadowmod.py")
            with open(module_path, "w", encoding="utf-8") as module_file:
                module_file.write("VALUE = 1\n")

            monkeypatch.setenv("PYTHONPATH", tmpdir)
            result = await python_exec("import shadowmod")

        assert "[Exit code:" in result
        assert "ModuleNotFoundError" in result

    @pytest.mark.asyncio
    async def test_python_exec_blocks_socket_import(self) -> None:
        """Network modules are blocked after HITL (defense-in-depth)."""
        result = await python_exec("import socket")
        assert "[Exit code:" in result
        assert "blocked" in result.lower() or "ImportError" in result

    @pytest.mark.asyncio
    async def test_python_exec_blocks_subprocess_import(self) -> None:
        result = await python_exec("import subprocess")
        assert "[Exit code:" in result
        assert "blocked" in result.lower() or "ImportError" in result

    @pytest.mark.asyncio
    async def test_python_exec_allows_math(self) -> None:
        result = await python_exec("import math; print(math.sqrt(16))")
        assert "[Exit code: 0]" in result
        assert "4.0" in result

    # math was the one import this file checked -- and one of the three that
    # still worked while the process-wide block broke the rest (2026-09-26:
    # 17 of 20 ordinary snippets died, an approved date calculation three
    # times). The standard library runs; the snippet's own escapes do not.
    STDLIB = {
        "from datetime import datetime, timedelta; print((datetime(2026, 9, 26) + timedelta(days=2)).strftime('%a'))": "Mon",
        "from datetime import datetime; print(datetime.strptime('2026-09-26', '%Y-%m-%d').year)": "2026",
        "import zoneinfo, datetime; print(datetime.datetime(2026, 9, 26, tzinfo=zoneinfo.ZoneInfo('UTC')).isoformat())": "2026-09-26T00:00:00+00:00",
        "import json; print(json.dumps({'a': [1, 2]}))": '{"a": [1, 2]}',
        "import re; print(re.findall(r'[0-9]+', 'a1b22'))": "['1', '22']",
        "import statistics; print(statistics.median([3, 1, 2]))": "2",
        "from decimal import Decimal; print(Decimal('1.10') + Decimal('2.20'))": "3.30",
        "import random; random.seed(7); print(len([random.random() for _ in range(3)]))": "3",
        "from collections import namedtuple; P = namedtuple('P', 'x'); print(P(5).x)": "5",
        "from dataclasses import dataclass\n@dataclass\nclass P:\n    x: int\nprint(P(6))": "P(x=6)",
        "from typing import NamedTuple\nclass P(NamedTuple):\n    x: int\nprint(P(7).x)": "7",
    }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", sorted(STDLIB))
    async def test_the_standard_library_runs_in_the_sandbox(self, code: str) -> None:
        result = await python_exec(code)
        assert "[Exit code: 0]" in result, result
        assert self.STDLIB[code] in result, result

    REFUSED = {
        "import os": "blocked",
        "from os import path": "blocked",
        "__import__('subprocess')": "blocked",
        "import builtins": "blocked",
        "exec('print(1)')": "exec() is disabled",
        "print(eval('1 + 1'))": "eval() is disabled",
        "compile('1', 'x', 'eval')": "compile() is disabled",
    }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("code", sorted(REFUSED))
    async def test_the_snippets_own_escapes_stay_refused(self, code: str) -> None:
        result = await python_exec(code)
        assert "[Exit code: 0]" not in result, result
        assert self.REFUSED[code] in result, result

    @pytest.mark.asyncio
    async def test_tracebacks_count_the_snippets_own_lines(self) -> None:
        result = await python_exec("x = 1\nraise ValueError('on line two')")
        assert 'File "snippet.py", line 2' in result, result

    @pytest.mark.asyncio
    async def test_a_main_guard_runs(self) -> None:
        result = await python_exec("if __name__ == '__main__':\n    print('ran as main')")
        assert "ran as main" in result, result

    def test_negative_control_a_process_wide_block_breaks_the_stdlib(self) -> None:
        """The pre-2026-09-26 design, reduced to its core: patch the builtins
        MODULE instead of the snippet's builtins, and `import json` dies in
        the import system's own exec. This is what the tests above catch."""
        import subprocess

        process_wide = (
            "import builtins as _b\n"
            "def _deny(*a, **k):\n"
            "    raise RuntimeError('exec() is disabled in the code_exec sandbox')\n"
            "_b.exec = _deny\n_b.compile = _deny\n"
            "import json\n"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-c", process_wide],
            capture_output=True, text=True, timeout=60,
        )
        assert proc.returncode != 0 and "exec() is disabled" in proc.stderr

    @pytest.mark.asyncio
    async def test_python_exec_cleanup(self, monkeypatch) -> None:
        """The temp directory python_exec makes is gone when it returns.

        Checks the directory it made, not a listing of the machine's temp
        directory: another process running python_exec at the same moment --
        another fast_test chunk, a second suite run -- used to show up here as
        "not cleaned" (2026-09-26, a 7-way split). Cleanup is in python_exec's
        `finally`, so there is nothing to wait for.
        """
        made: list[str] = []
        real_mkdtemp = tempfile.mkdtemp

        def recording_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            made.append(path)
            return path

        monkeypatch.setattr(code_exec.tempfile, "mkdtemp", recording_mkdtemp)
        await python_exec("print('cleanup test')")

        assert made, "python_exec made no temp directory -- this no longer measures cleanup"
        leftover = [p for p in made if os.path.exists(p)]
        assert not leftover, f"Temp dirs not cleaned: {leftover}"

    @pytest.mark.asyncio
    async def test_python_exec_empty_code(self) -> None:
        """Empty code is refused before anything runs."""
        from kazma_core.agent.tool_refusal import RefusedBeforeEffect

        with pytest.raises(RefusedBeforeEffect, match="No code provided"):
            await python_exec("")

    @pytest.mark.asyncio
    async def test_python_exec_exit_code_format(self) -> None:
        """Output format includes exit code."""
        result = await python_exec("raise SystemExit(42)")
        assert "[Exit code: 42]" in result


class TestDockerJailConfig:
    """Docker jail selection without requiring a real daemon."""

    def test_force_local(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "0")
        reset_docker_probe()
        assert use_docker_jail() is False

    def test_force_docker_even_if_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "1")
        reset_docker_probe()
        assert use_docker_jail() is True

    def test_hitl_note_names_docker_when_forced(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kazma_core.tools.code_exec import jail_note_for_tool

        monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "force")
        reset_docker_probe()
        note = jail_note_for_tool("python_exec")
        assert "Docker" in note
        assert "no network" in note
        host = jail_note_for_tool("shell_exec")
        assert "BLOCKED" in host
        assert "execution policy" in host

    def test_host_shell_blocked_under_docker_force(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kazma_core.safety.post_hitl import host_shell_allowed

        monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "force")
        monkeypatch.delenv("KAZMA_HOST_SHELL", raising=False)
        assert host_shell_allowed() is False
        monkeypatch.setenv("KAZMA_HOST_SHELL", "1")
        assert host_shell_allowed() is True

    def test_hitl_note_names_host_when_local(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kazma_core.tools.code_exec import jail_note_for_tool

        monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "0")
        monkeypatch.delenv("KAZMA_PRODUCTION", raising=False)
        reset_docker_probe()
        note = jail_note_for_tool("python_exec")
        assert "HOST" in note

    @pytest.mark.asyncio
    async def test_docker_path_builds_network_none_cmd(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: list[tuple] = []

        class _FakeProc:
            returncode = 0

            async def communicate(self, input: bytes) -> tuple[bytes, bytes]:
                assert b"print('hi')" in input
                return (b"hi\n", b"")

            def kill(self) -> None:
                pass

            async def wait(self) -> int:
                return 0

        async def _fake_exec(*args, **kwargs):
            captured.append(args)
            return _FakeProc()

        monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "1")
        monkeypatch.setenv("KAZMA_CODE_EXEC_IMAGE", "python:3.12-slim")
        reset_docker_probe()
        monkeypatch.setattr(code_exec, "_docker_command", _cli_route)
        monkeypatch.setattr(code_exec.asyncio, "create_subprocess_exec", _fake_exec)

        result = await python_exec("print('hi')")
        assert "docker" in result.lower() or "sandbox: docker" in result
        assert captured, "docker run was not invoked"
        args = captured[0]
        assert args[0] == "docker"
        assert "run" in args
        assert "--network" in args
        assert "none" in args
        assert "--memory" in args


@pytest.mark.asyncio
@pytest.mark.parametrize("selector_fallback", [False, True])
@pytest.mark.parametrize("times_out", [False, True])
async def test_docker_stdin_avoids_private_temp_mount(
    tmp_path, monkeypatch: pytest.MonkeyPatch, selector_fallback: bool, times_out: bool
) -> None:
    """Both subprocess paths transport exact source and retain jail restrictions."""
    import asyncio
    import subprocess

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    private_temp = tmp_path / "private-temp"
    private_temp.mkdir()
    source = private_temp / "snippet.py"
    payload = code_exec._build_sandbox_script("print('مرحبا')").encode("utf-8")
    source.write_bytes(payload)
    captured: dict = {}

    class SyncProcess:
        returncode = 0

        def communicate(self, *, input: bytes, timeout: int):
            captured.update(input=input, timeout=timeout)
            if times_out:
                raise subprocess.TimeoutExpired("docker", timeout)
            return "مرحبا\n".encode(), b""

        def kill(self):
            captured["killed"] = True

        def wait(self):
            captured["waited"] = True
            return 0

    class AsyncProcess:
        returncode = 0

        async def communicate(self, *, input: bytes):
            captured["input"] = input
            if times_out:
                raise TimeoutError
            return "مرحبا\n".encode(), b""

        def kill(self):
            captured["killed"] = True

        async def wait(self):
            captured["waited"] = True
            return 0

    async def spawn_async(*args, **kwargs):
        if selector_fallback:
            raise NotImplementedError
        captured.update(args=args, kwargs=kwargs)
        return AsyncProcess()

    def spawn_sync(args, **kwargs):
        captured.update(args=args, kwargs=kwargs)
        return SyncProcess()

    stopped: list[str] = []
    monkeypatch.setattr(code_exec, "_docker_command", _cli_route)
    monkeypatch.setattr(code_exec, "_kill_jail", stopped.append)
    monkeypatch.setattr(code_exec._fw, "_get_workspace", lambda: workspace)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_async)
    monkeypatch.setattr(subprocess, "Popen", spawn_sync)
    result = await code_exec._run_docker_jail(source, str(private_temp), 5)

    args = captured["args"]
    assert captured["input"] == payload
    assert captured["kwargs"]["stdin"] == subprocess.PIPE
    assert tuple(args[-3:]) == ("python", "-I", "-")
    assert "-i" in args
    mounts = [args[i + 1] for i, value in enumerate(args) if value == "--mount"]
    assert len(mounts) == 1 and str(workspace.resolve()) in mounts[0]
    assert mounts[0].endswith(",ro") and str(private_temp) not in str(args)
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--user") + 1] == "65534:65534"
    for flag in ("--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"):
        assert flag in args
    assert args[args.index("--memory") + 1] == "512m"
    assert args[args.index("--pids-limit") + 1] == "64"
    name = args[args.index("--name") + 1]
    assert name.startswith(code_exec.JAIL_NAME_PREFIX)
    if times_out:
        assert "Exit code: 124" in result
        assert captured["killed"] and captured["waited"]
        # Review L1 (2026-11-26): killing the client left the container
        # running; it is stopped by its name.
        assert stopped == [name]
    else:
        assert "sandbox: docker" in result and "Exit code: 0" in result and "مرحبا" in result
        assert stopped == []  # the control: a run that ends stops nothing


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize("reply", [
    BrokenPipeError("private"), FileNotFoundError("private"), NotImplementedError(),
    RuntimeError("daemon unavailable"), (b"", b"docker: error waiting for container: connection refused"),
    (b"", b"\xff"), (b"", b""), (b"partial", b"docker: error waiting for container: EOF"),
    (b"", b"docker: Error response from daemon: connection reset after start"),
])
async def test_docker_once_after_submission(monkeypatch, sync, reply):
    from kazma_core.agent.effect_journal import tool_safe_reason

    monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "auto")
    monkeypatch.setattr(code_exec, "_docker_command", _cli_route)
    monkeypatch.setattr(code_exec, "_kill_jail", Mock())
    host = AsyncMock(return_value="repeated")
    monkeypatch.setattr(code_exec, "_run_on_host", host)
    proc = Mock(returncode=125, wait=Mock() if sync else AsyncMock())
    proc.communicate = (Mock if sync else AsyncMock)(side_effect=[reply])
    launch = AsyncMock(side_effect=NotImplementedError if sync else None, return_value=proc)
    second = Mock(return_value=proc, side_effect=None if sync else AssertionError)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(subprocess, "Popen", second)
    result = await python_exec("print(1)")
    assert launch.await_count == 1 and second.call_count == int(sync)
    host.assert_not_called()
    assert result.startswith("Error:") and "may have run in Docker" in result and "قد يكون" in result
    assert "E2B" not in result and "private" not in result and tool_safe_reason({"content": result})


@pytest.mark.parametrize("sync", [False, True])
async def test_a_script_that_takes_too_long_is_stopped_and_says_so(monkeypatch, sync):
    monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "auto")
    monkeypatch.setattr(code_exec, "_docker_command", _cli_route)
    monkeypatch.setattr(code_exec, "_kill_jail", kill := Mock())
    monkeypatch.setattr(code_exec, "_run_on_host", host := AsyncMock())
    proc = Mock(wait=Mock() if sync else AsyncMock())
    proc.communicate = (Mock if sync else AsyncMock)(
        side_effect=subprocess.TimeoutExpired("docker", 1) if sync else TimeoutError())
    monkeypatch.setattr(asyncio, "create_subprocess_exec",
                        AsyncMock(side_effect=NotImplementedError if sync else None, return_value=proc))
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    assert "timed out after 7s" in await python_exec("while True: pass", timeout=7)
    kill.assert_called_once()
    host.assert_not_called()


@pytest.mark.parametrize("status,error,began", [
    # As Docker 29 says them: the engine is away (Windows, Linux), no right to ask it, no image and no network.
    (1, b"failed to connect to the docker API at npipe:////./pipe/docker_engine; check if the path is correct and if "
        b"the daemon is running: open //./pipe/docker_engine: The system cannot find the file specified.", False),
    (1, b"failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct", False),
    (1, b'error during connect: Get "http://127.0.0.1:1/_ping": dial tcp 127.0.0.1:1: connection refused', False),
    (126, b"docker: permission denied while trying to connect to the docker API at unix:///var/run/docker.sock", False),
    (125, b"Unable to find image 'python:3.12-slim' locally\ndocker: Error response from daemon: Get "
          b'"https://registry-1.docker.io/v2/": dial tcp: lookup registry-1.docker.io: no such host', False),
    (127, b'docker: Error response from daemon: failed to create task for container: exec: "python": executable file '
          b"not found in $PATH\n\nRun 'docker run --help' for more information", False),
    (125, b"Unable to find image 'a' locally\nStatus: Downloaded newer image for a\ndocker: error waiting for "
          b"container: EOF", True),
    (125, b"Unable to find image 'a' locally\nStatus: Downloaded newer image for a\ndocker: Error response from "
          b"daemon: failed to create task for container: no", False),
    (125, b'docker: error during connect: Post "http://x/v1/containers/abc/start": EOF', True),
    (137, b"Unable to find image 'a' locally\n1: Pulling from library/a\nDigest: sha256:1", True),
    (137, b"", True), (1, b"Killed", True), (1, b"write /dev/stdout: broken pipe", True),
])
def test_what_docker_says_before_the_code_can_start(status, error, began):
    with pytest.raises(OSError if began else code_exec._DockerNotStarted):
        code_exec._docker_result(status, b"", error)


@pytest.mark.parametrize("error", [
    b"docker: Cannot connect to the Docker daemon at unix:///var/run/docker.sock.",
    b'docker: failed to connect to the docker API at tcp://localhost:2375: dial tcp: connect: connection refused',
    b"Unable to find image 'missing' locally\ndocker: Error response from daemon: pull access denied for missing",
    b"docker: Error response from daemon: failed to create task for container",
])
async def test_docker_once_before_start(monkeypatch, error):
    monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "auto")
    monkeypatch.setattr(code_exec, "_docker_command", _cli_route)
    note = await asyncio.to_thread(code_exec.jail_note_for_tool, "python_exec")
    assert "Docker" in note and "HOST" in note
    host = AsyncMock(return_value="local")
    monkeypatch.setattr(code_exec, "_run_on_host", host)
    proc = Mock(returncode=125, communicate=AsyncMock(return_value=(b"", error)))
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    assert "local-fallback" in await python_exec("raise SystemExit(125)")
    assert "لم يبدأ" in code_exec.localize_jail_note(note, "ar")
    # Run the generated bootstrap with a harmless exit and reproduce a diagnostic on its stderr.
    ran = await asyncio.to_thread(subprocess.run, [sys.executable, "-I", "-"], capture_output=True,
                                  input=proc.communicate.call_args.kwargs["input"], timeout=30)
    assert ran.returncode == 125 and ran.stderr == code_exec._DOCKER_STARTED
    proc.communicate.return_value = b"", ran.stderr + error
    result = await python_exec("raise SystemExit(125)")
    assert "Exit code: 125" in result and error.decode() in result and code_exec._DOCKER_STARTED.decode() not in result
    spawn.side_effect = FileNotFoundError()
    assert "local-fallback" in await python_exec("print(1)")
    monkeypatch.setattr(code_exec, "_docker_command", lambda args: None)
    assert "local-fallback" in await python_exec("print(1)")
    monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "force")
    assert "HOST" not in await asyncio.to_thread(code_exec.jail_note_for_tool, "python_exec")
    assert "Docker jail" in await python_exec("print(1)")
    assert host.await_count == 3


async def test_docker_once_recheck(monkeypatch):
    now, probes = 0, []
    loop_thread = threading.get_ident()

    def route(args):
        assert threading.get_ident() != loop_thread
        probes.append(args[0])
        return _cli_route(args) if now >= 60 else None

    monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "auto")
    monkeypatch.setattr(code_exec, "monotonic", lambda: now, raising=False)
    monkeypatch.setattr(code_exec, "_docker_command", route)
    monkeypatch.setattr(code_exec, "_run_on_host", AsyncMock(return_value="local"))
    monkeypatch.setattr(code_exec, "_run_docker_jail", AsyncMock(return_value="docker"))
    assert "HOST" in await asyncio.to_thread(code_exec.jail_note_for_tool, "python_exec")
    now = 59
    assert await python_exec("pass") == "local"
    now = 60
    assert await asyncio.gather(*(python_exec("pass") for _ in range(4))) == ["docker"] * 4
    assert probes == ["version", "version"]


class TestCodeExecWindowsPortability:
    """Tests ensuring code_exec.py works on Windows (and all platforms)."""

    def test_code_exec_imports_without_resource_error(self) -> None:
        """Module imports cleanly on Windows (no ModuleNotFoundError for 'resource')."""
        # If we got here, the import at top of file already succeeded.
        assert hasattr(code_exec, "python_exec")

    def test_no_hardcoded_python3_in_source(self) -> None:
        """Source must not contain a hardcoded 'python3' subprocess binary."""
        source = inspect.getsource(code_exec)
        # Allow references in comments/docstrings but not as a subprocess binary.
        # The subprocess binary must be sys.executable, never literal "python3".
        assert '"python3"' not in source, "Hardcoded \"python3\" found in code_exec.py source"

    def test_subprocess_uses_sys_executable(self) -> None:
        """Local sandbox path must invoke sys.executable, not 'python3'."""
        source = inspect.getsource(code_exec._run_local_subprocess)
        assert "sys.executable" in source, "local sandbox does not use sys.executable"
        assert '"python3"' not in source, "local sandbox still references 'python3'"

    def test_limits_wrap_the_command_only_on_posix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """POSIX limits come from the rlimit launcher, not preexec_fn (audit 2026-09-22).

        This lock used to check that ``preexec_fn=_set_limits`` was set only on
        Unix. preexec_fn is gone — it can deadlock the child in a threaded
        server — and test_static_gates forbids it; the platform split is here.
        """
        from pathlib import Path

        target = Path("snippet.py")
        monkeypatch.setattr(code_exec, "_IS_UNIX", False)
        assert code_exec._sandbox_argv(target) == [sys.executable, "-I", "snippet.py"]

        monkeypatch.setattr(code_exec, "_IS_UNIX", True)
        argv = code_exec._sandbox_argv(target)
        assert argv[0] == sys.executable and argv[-3:] == [sys.executable, "-I", "snippet.py"]
        assert str(code_exec.MEMORY_LIMIT_MB * 1024 * 1024) in argv
        assert str(code_exec.DEFAULT_TIMEOUT + 5) in argv

    def test_no_posix_only_path_fallback(self) -> None:
        """PATH fallback must not be the POSIX-only /usr/bin:/bin."""
        source = inspect.getsource(code_exec)
        assert "/usr/bin:/bin" not in source, (
            "POSIX-only /usr/bin:/bin PATH fallback remains in code_exec.py"
        )

    @pytest.mark.asyncio
    async def test_python_exec_uses_sys_executable_at_runtime(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """At runtime, subprocess must be invoked with sys.executable as first arg."""
        captured_args: list[tuple] = []

        class _FakeProc:
            returncode = 0

            async def communicate(self) -> tuple[bytes, bytes]:
                return (b"ok", b"")

            def kill(self) -> None:
                pass

            async def wait(self) -> int:
                return 0

        async def _fake_create_subprocess_exec(*args, **kwargs):
            captured_args.append(args)
            return _FakeProc()

        monkeypatch.setenv("KAZMA_CODE_EXEC_DOCKER", "0")
        code_exec.reset_docker_probe()
        monkeypatch.setattr(code_exec.asyncio, "create_subprocess_exec", _fake_create_subprocess_exec)
        await python_exec("print('test')")
        assert len(captured_args) == 1
        assert captured_args[0][0] == sys.executable


def test_a_timed_out_jail_is_killed_through_the_one_docker_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_kill_jail`` asks ``docker_command`` (the wsl.exe route included) and
    runs ``docker kill <name>``; a container already gone is no warning."""
    import subprocess

    ran: list[list[str]] = []
    envs: list[dict] = []

    def fake_run(argv, **kwargs):
        ran.append(list(argv))
        envs.append(kwargs["env"])
        return subprocess.CompletedProcess(argv, 1, "", "Error response from daemon: No such container: x")

    routed = ["wsl.exe", "-d", "kazma-engine", "-u", "root", "--exec", "docker"]
    monkeypatch.setenv("KAZMA_VAULT_KEY", "not-for-a-child")
    monkeypatch.setattr(code_exec, "_docker_command", lambda args, env=None: SimpleNamespace(
        argv=[*routed, *args], env={**(env or {}), "WSL_UTF8": "1"}, route="wsl"))
    monkeypatch.setattr(subprocess, "run", fake_run)
    code_exec._kill_jail("kazma-code-abc")
    assert ran == [[*routed, "kill", "kazma-code-abc"]]
    # The child's environment is the secret-free one, with the route's entry.
    assert "KAZMA_VAULT_KEY" not in envs[0] and envs[0]["WSL_UTF8"] == "1"
