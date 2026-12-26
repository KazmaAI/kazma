"""Stream volume archives to private files before uninstall removes their sources."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tarfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
Runner = Callable[..., Any]


def _discard(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove a partial volume archive")


def _archive(run: Runner, data: Path, name: str, argv: list[str]) -> None:
    data.mkdir(parents=True, exist_ok=True)
    from kazma_core.errors import redact_secrets
    from kazma_core.security.file_access import create_private

    path = data / f"volume-{name}-{uuid.uuid4().hex}.tar.partial"
    for stale in data.glob("volume-*.tar.partial"):
        if stale != path:
            _discard(stale)
    cleanup = True
    try:
        try:
            private = create_private(path)
        except FileExistsError:
            cleanup = False
            raise
        if not private:
            raise OSError("could not restrict archive access to its owner")
        with path.open("wb") as output:
            done = run(argv, stdout=output, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=3600,
                       env={**os.environ, "WSL_UTF8": "1"})
            if done.returncode:
                error = done.stderr or b""
                text = error.decode("utf-8", "replace") if isinstance(error, bytes) else error
                lines = redact_secrets(text.replace("\x00", "")).splitlines()
                cause = "; ".join(line.strip() for line in lines if line.strip() and
                                  not line.strip().endswith("Exiting with failure status due to previous errors"))
                raise OSError(cause[-300:] or f"tar exited with {done.returncode}")
            output.flush()
            os.fsync(output.fileno())
        with path.open("rb") as saved, tarfile.open(fileobj=saved, mode="r:") as archive:
            for _ in archive:
                archive.members.clear()
            saved.seek(archive.offset)
            if not archive.offset or saved.read(1024) != bytes(1024):
                raise OSError("incomplete tar archive")
        path.rename(path.with_suffix(""))
    finally:
        if cleanup:
            _discard(path)


def _valid(name: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name))


def save_container(run: Runner, data: Path, volumes: tuple[str, ...], image: str) -> str:
    """Use the service's local image, without network access or writes to the volume."""
    from kazma_core.docker_cli import docker_argv

    for name in volumes:
        if not _valid(name) or not image or image.startswith("-"):
            return "invalid volume name or missing service image"
        argv = docker_argv(["run", "--rm", "--pull=never", "--network", "none", "--log-driver", "none",
                            "--user", "0:0", "--entrypoint", "tar", "--mount", f"type=volume,src={name},dst=/v,readonly,volume-nocopy",
                            image, "-C", "/v", "-cf", "-", "."])
        if not argv:
            return "Docker is unavailable"
        try:
            _archive(run, data, name, argv)
        except (OSError, subprocess.SubprocessError, tarfile.TarError) as exc:
            return f"could not save {name} ({exc})"
    return ""


def save_engine(run: Runner, data: Path) -> str:
    """Detached volumes may have no image left. Use tar inside the managed distro."""
    from kazma_core import container_engine_setup as engine

    code, listing = engine._docker(run, "volume", "ls", "-q")
    if code:
        return "" if engine._distro_present(run) is False else "could not list the engine's volumes"
    names = listing.split()
    for name in names:
        if not _valid(name):
            return "invalid volume name"
        code, users = engine._docker(run, "ps", "--format", "{{.Names}}", "--filter", f"volume={name}")
        if users.strip() and not code:
            return f"{name} is in use by {users.strip()}"
        if code:
            return f"could not confirm that {name} is idle"
        # A plugin or bind mount may show an empty directory while detached.
        template = "{{if and (eq .Driver \"local\") (not .Options)}}{{.Mountpoint}}{{end}}"
        code, mount = engine._docker(run, "volume", "inspect", "--format", template, name)
        source = f"/var/lib/docker/volumes/{name}/_data"
        if code or mount.strip() != source:
            return f"could not locate local volume {name}"
        try:
            _archive(run, data, name, ["wsl.exe", "-d", engine.DISTRO, "-u", "root", "--",
                                       "tar", "-C", source, "-cf", "-", "."])
        except (OSError, subprocess.SubprocessError, tarfile.TarError) as exc:
            return f"could not save {name} ({exc})"
    if names:
        code, current = engine._docker(run, "volume", "ls", "-q")
        if code or set(current.split()) != set(names):
            return "the engine's volume list changed or could not be checked"
    return ""
