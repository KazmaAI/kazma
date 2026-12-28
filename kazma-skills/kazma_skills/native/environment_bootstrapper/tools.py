"""Environment Bootstrapper Native Skill — tools for package installation and diagnostics."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from kazma_core.tools.file_write import _get_workspace

# 90s pip/npm installs used to run ON the event loop (audit 2026-09-16 F-4).
from kazma_skills.native._subprocess import run_off_loop
from kazma_core.agent.tool_refusal import KnownEffectError, RefusedBeforeEffect, effect_unknown
from kazma_core.errors import ErrorInfo, redact_secrets, safe_error
from kazma_core.security.url_credentials import mask_url_userinfo

logger = logging.getLogger(__name__)


def _installer_error(name: str, exc: Exception, started: bool) -> str:
    kind = type(exc).__name__
    if not started:
        if isinstance(exc, RefusedBeforeEffect):
            raise exc
        reason = (exc.strerror or str(exc)) if isinstance(exc, OSError) else kind
        reason = redact_secrets(mask_url_userinfo(reason))
        raise RefusedBeforeEffect(f"Error: Could not start the {name} installer: {reason}") from None
    info = safe_error(exc, log=False)
    if isinstance(exc, subprocess.TimeoutExpired):  # its own words hold the command
        reason = ""
        message = f"Error: Some packages may be installed. The {name} installer was stopped after 90 seconds ({kind}, ref: {info.ref})."
    else:
        reason = redact_secrets(mask_url_userinfo(str(exc)))
        message = f"Error: Could not confirm {name} installation ({kind}, ref: {info.ref})."
    logger.warning("[error] ref=%s %s %s", info.ref, message, reason)
    return effect_unknown(ErrorInfo(message, code=info.code, ref=info.ref))


def _installer_output(res: subprocess.CompletedProcess[str]) -> str:
    output = "\n".join(part for part in (res.stderr.strip(), res.stdout.strip()) if part)
    output = redact_secrets(mask_url_userinfo(output))
    if len(output) > 12000:
        output = output[:6000] + "\n\n[... TRUNCATED MIDDLE CONTENT ...]\n\n" + output[-6000:]
    return output


def _refuse_bad_package_args(packages: list[str]) -> None:
    """Refuse, before anything runs, an argument that is not a package.

    Shell metacharacters, and any argument starting with ``-`` (audit
    2026-10-26 AUD-108): the list goes straight onto the installer's
    command line, so ``--index-url <host>``, ``-e <vcs url>``, ``-r file``
    or npm's ``--registry`` were options the approval card showed as
    "packages", installing from wherever they named.
    """
    for pkg in packages:
        text = str(pkg or "")
        if not text.strip() or any(char in text for char in ";|&<>`$()"):
            raise RefusedBeforeEffect(f"Error: Invalid package name: {redact_secrets(mask_url_userinfo(text))}")
        if text.lstrip().startswith("-"):
            raise RefusedBeforeEffect(
                f"Error: {redact_secrets(mask_url_userinfo(text))!r} is an installer option, not a package; "
                "options are not accepted (name each package)."
            )


async def install_python_packages(packages: list[str]) -> str:
    """Install Python packages safely inside the runtime virtual environment using uv or pip.

    Args:
        packages: A list of packages to install (e.g. ["pandas", "requests"]).

    Returns:
        Status message of the installation command.
    """
    if not packages:
        raise RefusedBeforeEffect("Error: No packages specified.")

    _refuse_bad_package_args(packages)

    # The interpreter Kazma runs on, named explicitly (audit 2026-10-26
    # AUD-108): without ``--python`` uv picks the environment from the
    # working directory -- the workspace's own ``.venv`` or an activated
    # one -- so the install could land somewhere other than the runtime the
    # tool says it installs into.
    venv_python = Path(sys.prefix) / "Scripts" / "python.exe" if os.name == "nt" else Path(sys.prefix) / "bin" / "python"
    interpreter = str(venv_python) if await asyncio.to_thread(venv_python.exists) else sys.executable

    # That environment is Kazma's own install (safety/install_edits, live
    # 2026-12-01): a package added there is a change to the install, and the
    # next deploy's sync takes it out again.
    from kazma_core.safety.install_edits import refuse_install_path

    await asyncio.to_thread(refuse_install_path, sys.prefix, door="install_python_packages", runs=True,
                            tool="install_python_packages")

    # Try uv first. Kazma's own environment, written at Kazma's own level:
    # nothing a project holds may steer it. uv read uv.toml and pyproject's
    # [tool.uv] (an index, a source) from the folder it ran in, the workspace,
    # which Kazma's Low-integrity tools can write (review of the trial,
    # 2 Dec 2026, H1): it runs in the system's temporary folder with
    # --no-config, pip with --isolated.
    from kazma_core.uv_cli import find_uv

    uv_path = await asyncio.to_thread(find_uv)
    if uv_path:
        cmd = [uv_path, "pip", "install", "--no-config", "--python", interpreter] + packages
    else:
        cmd = [interpreter, "-P", "-m", "pip", "install", "--isolated"] + packages
    neutral = await asyncio.to_thread(tempfile.gettempdir)

    started = threading.Event()
    try:
        logger.info("Executing Python package install")
        res = await run_off_loop(cmd, cwd=neutral, capture_output=True, text=True, timeout=90,
                                 on_started=lambda *_: started.set())
    except Exception as exc:
        return _installer_error("Python", exc, started.is_set())
    output = await asyncio.to_thread(_installer_output, res)
    if res.returncode == 0:
        names = redact_secrets(mask_url_userinfo(", ".join(packages)))
        return f"Successfully installed packages: {names}\n\nOutput:\n{output}"
    raise KnownEffectError(
        f"Error: Failed to install Python packages (Exit code {res.returncode}). "
        f"Some packages may be installed.\n{output}"
    )


async def install_npm_packages(packages: list[str]) -> str:
    """Install Node/npm packages inside the active workspace.

    Args:
        packages: A list of npm packages to install (e.g. ["lodash", "typescript"]).

    Returns:
        Status message of the installation.
    """
    if not packages:
        raise RefusedBeforeEffect("Error: No packages specified.")

    _refuse_bad_package_args(packages)

    cwd = await asyncio.to_thread(_get_workspace)
    # npm writes node_modules and the lock file in the package it reaches by
    # walking up from where it runs: never Kazma's own install
    # (safety/install_edits).
    from kazma_core.safety.install_edits import refuse_reached_install

    await asyncio.to_thread(refuse_reached_install, "npm", cwd, door="install_npm_packages",
                            tool="install_npm_packages")
    from kazma_core.host_programs import find

    npm_path = await asyncio.to_thread(find, "npm")
    if not npm_path:
        raise RefusedBeforeEffect("Error: npm command not found on PATH.")

    # Never a package's own scripts: ``npm install`` ran each package's
    # install scripts (a ``file:./x`` package's postinstall is node running
    # code the model wrote, which no check reads; review of the install
    # block's follow-ups, H4). The flag outranks an .npmrc's or the
    # environment's setting, and _refuse_bad_package_args refuses any option
    # a call names.
    cmd = [npm_path, "install", "--ignore-scripts", *packages]
    # At Low integrity while Kazma's tools run there (security/low_integrity),
    # its cache in the tool home: npm reads the project's .npmrc and writes
    # through node_modules, which Low tools can plant (review of the trial,
    # 2 Dec 2026, H1).
    from kazma_core.security.low_integrity import low_command

    cmd = await asyncio.to_thread(low_command, cmd, tool="npm", cwd=str(cwd), home=True)
    started = threading.Event()
    try:
        logger.info("Executing npm install")
        res = await run_off_loop(cmd, cwd=cwd, capture_output=True, text=True, timeout=90,
                                 on_started=lambda *_: started.set())
    except Exception as exc:
        return _installer_error("npm", exc, started.is_set())
    output = await asyncio.to_thread(_installer_output, res)
    if res.returncode == 0:
        names = redact_secrets(mask_url_userinfo(", ".join(packages)))
        return f"Successfully installed npm packages: {names}\n\nOutput:\n{output}"
    raise KnownEffectError(
        f"Error: Failed to install npm packages (Exit code {res.returncode}). "
        f"Some packages may be installed.\n{output}"
    )


async def check_environment() -> str:
    """Diagnose system binaries, active Python interpreter, PATH variables, and compile resources.

    Returns:
        Structured diagnostics report.
    """
    python_version = sys.version
    python_path = sys.executable
    os_name = os.name
    platform_system = sys.platform

    from kazma_core.host_programs import locate

    binaries = ["git", "uv", "node", "npm", "python", "pytest", "ruff", "mypy", "gcc"]
    binary_paths = {}
    for bin_name in binaries:
        # Each as Kazma's finder for it finds it: the report and the tools
        # that run the program give one answer (uv off the PATH, npm in
        # Node's install folder).
        binary_paths[bin_name] = await asyncio.to_thread(locate, bin_name) or "Not Found"

    cwd = await asyncio.to_thread(_get_workspace)

    report = [
        "=== Kazma Environment Diagnostic Report ===",
        f"OS Architecture: {os_name} ({platform_system})",
        f"Active Python: {python_path}",
        f"Python Version: {python_version}",
        f"Current Workspace CWD: {cwd}",
        "\n--- Binary Discovery ---",
    ]

    for bin_name, path in binary_paths.items():
        report.append(f"  {bin_name:<8}: {path}")

    report.append("\n--- Path Inspection ---")
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    report.append(f"Total PATH entries: {len(path_entries)}")
    for p in path_entries[:5]:  # List first 5 paths
        report.append(f"  - {p}")
    if len(path_entries) > 5:
        report.append("  - ... (truncated)")

    return "\n".join(report)
