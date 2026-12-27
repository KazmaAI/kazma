"""Code Analyzer Linter Native Skill — tools for linting, formatting, and running tests."""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import shutil
import subprocess
import tempfile
import threading

from kazma_core.errors import ErrorInfo, redact_secrets, safe_error
from kazma_core.security.url_credentials import mask_url_userinfo
from kazma_core.agent.tool_scope import resolve_in_scope
from kazma_core.security.process_budget import OutputLimitExceeded
from kazma_core.tools.file_write import _get_workspace

# `subprocess` stays imported for TimeoutExpired / PIPE; every RUN goes
# through run_off_loop so a 60s pytest does not freeze the whole server
# (audit 2026-09-16 F-4).
from kazma_skills.native._subprocess import run_off_loop
from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect, effect_unknown

logger = logging.getLogger(__name__)


def _scope_error(reason: str) -> str:
    return f"Error: {reason}" if reason.startswith("Safety:") else reason


async def lint_code(path: str) -> str:
    """Execute static checks on Python files using ruff linter to detect errors and unused imports.

    Args:
        path: Path to the file or directory to lint.

    Returns:
        Structured linter warnings or success messages.
    """
    p, scope_err = await resolve_in_scope(path, "searches")
    if scope_err:
        return _scope_error(scope_err)

    if not await asyncio.to_thread(p.exists):
        return f"Error: Path not found: {path}"

    ruff_path = await asyncio.to_thread(shutil.which, "ruff")
    if not ruff_path:
        # Fallback to basic python compile check
        if p.is_file() and p.suffix == ".py":
            import py_compile
            try:
                py_compile.compile(str(p), doraise=True)
                return f"[py_compile Fallback] File compiled successfully. No syntax errors in: {path}"
            except py_compile.PyCompileError as e:
                return f"[py_compile Fallback] Syntax error in file: {e}"
        return "Error: ruff linter command not found. Run 'pip install ruff' to enable complete static checks."

    # In the workspace, with no cache: run from the server's folder, ruff
    # left .ruff_cache in Kazma's install (safety/install_edits).
    cmd = [ruff_path, "check", "--no-cache", str(p)]
    try:
        workspace = await asyncio.to_thread(_get_workspace)
        # At Low integrity while Kazma's tools run there: it reads the
        # project's configuration, which Low tools can write.
        from kazma_core.security.low_integrity import low_command

        cmd = await asyncio.to_thread(low_command, cmd, tool="ruff_check", cwd=str(workspace))
        res = await run_off_loop(cmd, cwd=str(workspace), capture_output=True, text=True, timeout=30)
        # ruff check returns exit code 1 if errors found, which is normal behavior
        output = res.stdout.strip() or res.stderr.strip()
        if res.returncode == 0:
            return f"Linter passed! No issues detected in: {path}\n{output}"
        if res.returncode != 1:
            return f"Error: Linter failed (Exit code {res.returncode}):\n{output}"
        return f"Linter found potential issues (Exit code {res.returncode}):\n{output}"
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
        logger.error("Error executing ruff check on %s: %s", path, e)
        return f"Error: executing linter: {e}"


def _why(exc: BaseException) -> str:
    """The system's own words for a program that did not start, else the kind."""
    return redact_secrets(mask_url_userinfo(exc.strerror or str(exc))) if isinstance(exc, OSError) else type(exc).__name__


def _stopped(message: str, exc: BaseException) -> str:
    """An unknown outcome whose sentence the person reads (ErrorInfo), too."""
    info = safe_error(exc, log=False)
    # A time limit's own words hold the whole command.
    reason = "" if isinstance(exc, subprocess.TimeoutExpired) else redact_secrets(mask_url_userinfo(str(exc)))
    logger.warning("[error] ref=%s %s %s", info.ref, message, reason)
    return effect_unknown(ErrorInfo(f"{message} (ref: {info.ref})", code=info.code, ref=info.ref))


async def format_code(path: str) -> str:
    """Format source code files using ruff format to maintain styling guidelines.

    Args:
        path: Path to the file or directory to format.

    Returns:
        Success or failure message.
    """
    p, scope_err = await resolve_in_scope(path, "writes")
    if scope_err:
        raise RefusedBeforeEffect(_scope_error(scope_err))

    if not await asyncio.to_thread(p.exists):
        raise RefusedBeforeEffect(f"Error: Path not found: {path}")

    ruff_path = await asyncio.to_thread(shutil.which, "ruff")
    if not ruff_path:
        raise RefusedBeforeEffect("Error: ruff formatter command not found. Run 'pip install ruff' to enable code formatting.")

    # In the workspace, with no cache (see lint_code).
    note = " If the path is a folder, some files may already be formatted."
    cmd = [ruff_path, "format", "--no-cache", str(p)]
    try:
        workspace = await asyncio.to_thread(_get_workspace)
        # At Low integrity while Kazma's tools run there: it writes files in a
        # folder Low tools can plant a junction in.
        from kazma_core.security.low_integrity import low_command

        cmd = await asyncio.to_thread(low_command, cmd, tool="ruff_format", cwd=str(workspace))
    except (OSError, RuntimeError, ValueError) as exc:
        raise RefusedBeforeEffect(f"Error: preparing formatter: {exc}") from exc
    started = threading.Event()
    try:
        res = await run_off_loop(cmd, cwd=str(workspace), capture_output=True, text=True, timeout=30,
                                 on_started=lambda *_: started.set())
    except RefusedBeforeEffect:
        raise
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        if not started.is_set():
            raise RefusedBeforeEffect(f"Error: starting formatter: {_why(exc)}") from None
        if isinstance(exc, (subprocess.TimeoutExpired, OutputLimitExceeded)):
            return _stopped(f"Error: Formatting stopped at a time or output limit.{note}", exc)
        return _stopped(f"Error: formatting code: {type(exc).__name__}.{note}", exc)
    output = res.stdout.strip() or res.stderr.strip()
    if res.returncode == 0:
        return f"Formatting successfully completed on: {path}\n{output}"
    raise KnownEffectError(f"Error: Formatting failed (Exit code {res.returncode}).{note}\n{output}")


async def run_unit_tests(test_path: str) -> str:
    """Execute tests in the test path using pytest and return a structured summary of successes or traceback errors.

    Args:
        test_path: Path to the test file or folder.

    Returns:
        pytest execution summary.
    """
    p, scope_err = await resolve_in_scope(test_path, "searches")
    if scope_err:
        raise RefusedBeforeEffect(_scope_error(scope_err))

    if not await asyncio.to_thread(p.exists):
        raise RefusedBeforeEffect(f"Error: Test path not found: {test_path}")

    # Never Kazma's own install (live 2026-12-01: a test run there left
    # folders that broke the deploy): neither the folder pytest runs in, nor
    # the tests it imports, nor a folder holding the install's code (its tests
    # and conftest.py would run). What pytest would reach above the workspace
    # is cut off below (pytest_isolation_args).
    from kazma_core.safety.install_edits import collected_install_refusal, refuse_install_path
    from kazma_core.safety.install_guard_boot import guarded_pytest_command

    workspace = await asyncio.to_thread(_get_workspace)
    for place in (workspace, p):
        await asyncio.to_thread(refuse_install_path, place, door="run_unit_tests", runs=True,
                                tool="run_unit_tests")
    collected = await asyncio.to_thread(collected_install_refusal, p, door="run_unit_tests",
                                        tool="run_unit_tests")
    if collected:
        raise RefusedBeforeEffect(_scope_error(collected))

    scratch = None
    try:
        spec = await asyncio.to_thread(importlib.util.find_spec, "pytest")
        if spec is None or spec.loader is None:
            from kazma_core.install_components import annotate_extras

            extra = {"name": "test"}
            annotate_extras([extra], {})
            raise RefusedBeforeEffect(f"Error: pytest isn't installed. Run {extra['install_cmd']}.")
        scratch = await asyncio.to_thread(tempfile.mkdtemp, prefix="kazma_tests_")
        # This interpreter's pytest, with the install guard in its process
        # (the tests are code the model may have written: a write into the
        # install, a process or a native call is refused as it happens), held
        # to the workspace and out of the install's configuration and
        # conftest.py (safety/install_guard_boot, install_edits).
        guarded = await asyncio.to_thread(guarded_pytest_command, workspace, [p],
                                          scratch=scratch, tool="run_unit_tests")
        cmd = [*guarded, str(p), "-v", "--basetemp", os.path.join(scratch, "basetemp")]
    except RefusedBeforeEffect:
        raise
    except Exception as exc:
        raise RefusedBeforeEffect(f"Error: preparing tests: {exc}") from exc
    else:
        started = threading.Event()
        try:
            res = await run_off_loop(cmd, cwd=str(workspace), capture_output=True, text=True, timeout=60,
                                     on_started=lambda *_: started.set())
        except RefusedBeforeEffect:
            raise
        except Exception as exc:
            if not started.is_set():
                raise RefusedBeforeEffect(f"Error: starting pytest: {_why(exc)}") from None
            if isinstance(exc, OutputLimitExceeded):
                return _stopped("Error: Test run stopped for excessive output. Use a smaller path or reduce output.", exc)
            if isinstance(exc, subprocess.TimeoutExpired):
                return _stopped("Error: Test suite execution timed out (limit: 60s).", exc)
            return _stopped(f"Error: running tests: {type(exc).__name__}.", exc)
        output = res.stdout.strip()
        err = res.stderr.strip()
        combined = f"{output}\n{err}".strip()
        if len(combined) > 12000:
            combined = combined[:6000] + "\n\n[... TRUNCATED MIDDLE CONTENT ...]\n\n" + combined[-6000:]
        report = f"Test results (Exit code {res.returncode}):\n{combined}"
        # The run ended and its output was read: known, whatever the code. A
        # project chooses its own codes, so a list of them always misses one.
        if res.returncode not in (0, 1):
            raise KnownEffectError(f"Error: {report}")
        return report
    finally:
        if scratch is not None:
            from kazma_core.safety.install_guard_boot import remove_guard_folder

            await asyncio.to_thread(remove_guard_folder, scratch)
