#!/usr/bin/env python3
"""Build the document worker image for the code on disk, and say which runs.

The container profile runs every untrusted document job in the worker image
(``deploy/document-worker/Dockerfile``), which holds a copy of ``kazma_core``.
The guard's broker asks for the image built from this checkout, tagged by a
fingerprint of everything the build reads
(``kazma_core/documents/worker_image.py``)::

    python scripts/document_worker_image.py build     # build (or say it is built),
                                                      # then remove older builds and
                                                      # build files unused for a week
    python scripts/document_worker_image.py status    # what is built, what serves
    python scripts/document_worker_image.py prune     # remove both

Run it in the install folder with the install's Python. A build takes a few
minutes the first time (the engines) and seconds after that (only the code
layer changes). A broker that serves an older image because this code's was
missing switches to the new one by itself within a minute.

Exit codes: 0 done, 1 the build failed (for ``prune``: a removal failed), 2
Docker or the checkout is missing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "kazma-core"))

from kazma_core import docker_cli  # noqa: E402
from kazma_core.atomic_files import read_shared_text  # noqa: E402
from kazma_core.container_services import docker_call  # noqa: E402
from kazma_core.docker_cli import docker_argv  # noqa: E402
from kazma_core.documents import worker_image  # noqa: E402
from kazma_core.documents.worker_bundle import code_fingerprint  # noqa: E402
from kazma_core.security.process_budget import run_bounded  # noqa: E402

DOCKERFILE = Path("deploy") / "document-worker" / "Dockerfile"
_ON_WINDOWS = os.name == "nt"


def _docker():
    """Kazma's one docker route (``docker_cli.docker_argv``: its engine
    through wsl.exe, else the docker CLI)."""
    if docker_argv(["version"]) is None:
        print("No Docker engine can be reached (Kazma's engine, or a docker CLI on PATH, "
              "KAZMA_DOCKER_BIN or Docker's install folders).", file=sys.stderr)
        raise SystemExit(2)
    return docker_argv


def _run(docker, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    argv = docker_call(docker, list(args))
    if not _ON_WINDOWS:  # run_bounded's limits there are not made for Docker's client
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",  # nosec B603 - fixed argv, no shell
                              errors="replace", timeout=timeout)
    # The whole tree ends in time: wsl.exe starts a second wsl.exe, and
    # subprocess.run waits past its limit for the output that one holds.
    return run_bounded(argv, env=dict(os.environ), text=True, timeout=timeout, output_bytes=8 * 1024 * 1024)


def _why(exc: Exception) -> str:
    """The reason first: a timeout's own words begin with the whole command."""
    return f"timed out after {exc.timeout:g} s" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)


def _image(docker, ref: str) -> dict | None:
    """``{id, created, labels}`` of a local image, or None."""
    # The whole object: Docker 29 leaves ``Labels`` out of ``.Config`` for an
    # unlabelled image, and a template naming it fails (worker_broker).
    result = _run(docker, "image", "inspect", "--format", "{{json .}}", ref)
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    config = data.get("Config") if isinstance(data.get("Config"), dict) else {}
    labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
    return {"id": str(data.get("Id") or ""), "created": str(data.get("Created") or ""), "labels": labels}


def _checkout_label() -> str:
    """Which checkout built an image: another install on this engine has its
    own guard, whose record can't be read from here."""
    return "io.kazma.document-worker-image.checkout=" + hashlib.sha256(str(REPO.resolve()).encode()).hexdigest()[:16]


def _built(docker, label: str = worker_image.SOURCE_LABEL) -> list[str]:
    """Every image this script built (with *label*), newest first, as ``repository:tag``."""
    result = _run(docker, "image", "ls", "--filter", f"label={label}",
                  "--format", "{{.Repository}}:{{.Tag}}")
    if result.returncode != 0:
        raise OSError(result.stderr.strip() or f"Docker exit {result.returncode}")
    return [line for line in result.stdout.split() if "<none>" not in line]


def _python_here() -> str:
    """This Python as typed in the install folder."""
    exe = sys.executable or "python"
    try:
        relative = os.path.relpath(exe, REPO)
    except ValueError:  # another drive
        relative = ""
    if relative and not relative.startswith(".."):
        exe = relative
    return f'"{exe}"' if " " in exe else exe


def _guard_broker() -> dict:
    """What the guard's state file says its broker serves (or {})."""
    named = os.environ.get("KAZMA_GUARD_STATE")
    home = Path(os.environ.get("KAZMA_USER_HOME") or REPO / ".kazma")
    path = Path(named) if named else home / "guard.state.json"
    try:
        data = json.loads(read_shared_text(path) or "{}")
    except (OSError, ValueError):
        return {}
    broker = data.get("document_broker") if isinstance(data, dict) else None
    return broker if isinstance(broker, dict) else {}


def _fingerprints() -> tuple[str, str]:
    try:
        source = worker_image.build_fingerprint(REPO)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from None
    documents = code_fingerprint(REPO / "kazma-core" / "kazma_core" / "documents")
    return source, documents


def cmd_build(args: argparse.Namespace) -> int:
    # deploy_live and engine_move allow an hour including the build and image removals.
    deadline = time.monotonic() + 3600 - 30
    docker = _docker()
    source, documents = _fingerprints()
    tag = worker_image.tag_for(source)
    existing = _image(docker, tag)
    # An image without this checkout's mark is built again (seconds, from the
    # cache): the checkout that made it would remove it once it moves on.
    mark, _, ours = _checkout_label().partition("=")
    if existing and existing["labels"].get(mark) == ours and not args.force:
        print(f"Already built for this code: {tag} ({existing['id'][:19]})")
        if not args.no_prune:
            _prune_older(docker, tag, deadline=deadline)
        return 0
    print(f"Building {tag} for the code in {REPO} ...", flush=True)
    # Absolute paths: through wsl.exe they are read as the engine's distro
    # names them (G:\x -> /g/x, docker_cli.docker_command).
    build = ["build", "-f", str((REPO / DOCKERFILE).resolve()), "-t", tag,
             "--label", f"{worker_image.SOURCE_LABEL}={source}",
             "--label", f"{worker_image.DOCUMENTS_LABEL}={documents}", "--label", _checkout_label()]
    if args.no_cache:
        build.append("--no-cache")
    build.append(str(REPO.resolve()))
    argv = docker_call(docker, build)
    code = subprocess.call(argv, cwd=str(REPO))  # nosec B603 - fixed argv, no shell
    if code != 0:
        print(f"The build failed (docker exit {code}).", file=sys.stderr)
        return 1
    built = _image(docker, tag)
    if not built or built["labels"].get(worker_image.SOURCE_LABEL) != source:
        print(f"{tag} was built but does not carry this code's label.", file=sys.stderr)
        return 1
    print(f"Built {tag} ({built['id'][:19]}).")
    print("The guard's broker switches to it by itself within a minute when it serves an "
          "older one, or starts with it the next time it starts.")
    if not args.no_prune:
        _prune_older(docker, tag, deadline=deadline)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    docker = _docker()
    source, _documents = _fingerprints()
    tag = worker_image.tag_for(source)
    current = _image(docker, tag)
    try:
        built = _built(docker)
    except OSError as exc:
        built = []
        print(f"Could not list the images: {exc}"[:200], file=sys.stderr)
    broker = _guard_broker()
    report = {
        "code": tag,
        "built": bool(current),
        "image_id": current["id"] if current else None,
        "built_images": built,
        "broker": {key: broker.get(key) for key in (
            "state", "image", "image_requested", "image_fallback", "url", "log")} if broker else None,
    }
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(f"this code needs : {tag} ({'built' if current else 'NOT BUILT'})")
    print(f"built here      : {', '.join(report['built_images']) or 'none'}")
    if broker:
        serving = broker.get("image") or "-"
        note = " (an older build)" if broker.get("image_fallback") else ""
        print(f"guard's broker  : {broker.get('state')}, serving {serving}{note}")
    else:
        print("guard's broker  : no record (no guard runs one here)")
    if not current:
        print(f"Build it: {worker_image.build_command(_python_here())}")
    return 0


def _prune_cache(docker, deadline: float | None) -> int:
    """Count a refused cache cleanup like a refused image removal."""
    def own_engine(args):
        # Pin the route even if the active Docker context changes after the check.
        argv = docker(args, context=docker_cli.KAZMA_CONTEXT)
        if not argv:
            raise OSError("Kazma's Docker engine is unavailable")
        return argv

    try:
        # BUILDX_BUILDER sends the command to that builder, whatever the engine.
        if docker_cli.engine_in_force() != "kazma" or os.environ.get("BUILDX_BUILDER"):
            return 0
        timeout = 300 if deadline is None else min(300, deadline - time.monotonic())
        if timeout <= 0:
            raise subprocess.TimeoutExpired("builder prune", 0)
        result = _run(own_engine, "builder", "prune", "--force", "--filter", "until=168h", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        reason = _why(exc)
    else:
        if result.returncode == 0:
            last = result.stdout.rstrip().rpartition("\n")[2]
            label, _, size = last.partition(":")
            if label in ("Total reclaimed space", "Total") and any(c in "123456789" for c in size):
                print(f"Build cache reclaimed: {size.strip()}")
            return 0
        reason = result.stderr.strip() or result.stdout.strip() or f"Docker exit {result.returncode}"
    print(("Could not clear build cache: " + " ".join(reason.split()))[:200], file=sys.stderr)
    return 1


def _prune_older(docker, tag: str, *, keep_older: int | None = None, deadline: float | None = None) -> int:
    """Remove the builds of other code, keeping this code's (*tag*), what the
    guard's broker serves or asks for, and the *keep_older* newest others. By
    default that is one: the newest without this checkout's mark (another
    install's guard may serve it), or the newest of all where this checkout's
    guard has no record of a served image. An image still in use (a job's container) is kept and
    said. Returns the number of removals that failed.

    Every build used to stay: one per deploy, 34 of them (about 7.7 GB) on
    the live engine by 2026-11-14, and nothing ran ``prune``."""
    keep = {tag}
    broker = _guard_broker()
    for key in ("image", "image_requested"):
        if broker.get(key):
            keep.add(str(broker[key]))
    try:
        older = [ref for ref in _built(docker) if ref not in keep]
        if keep_older is None:
            ours = _built(docker, _checkout_label()) if broker.get("image") else []
            keep.update([ref for ref in older if ref not in ours][:1])
        older = [ref for ref in older if ref not in keep][max(0, keep_older or 0):]
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not list older builds: {_why(exc)}"[:200], file=sys.stderr)
        return 1 + _prune_cache(docker, deadline)
    failed = 0
    for ref in older:
        try:
            result = _run(docker, "image", "rm", ref, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Could not remove {ref}: {_why(exc)}"[:200], file=sys.stderr)
            failed += 1
            break
        if result.returncode == 0:
            print(f"removed older build {ref}")
        else:
            failed += 1
            print(f"kept {ref}: {(result.stderr or result.stdout).strip()[:200]}")
    if not older:
        print("No older builds to remove.")
    return failed + _prune_cache(docker, deadline)


def cmd_prune(args: argparse.Namespace) -> int:
    docker = _docker()
    source, _documents = _fingerprints()
    return 1 if _prune_older(docker, worker_image.tag_for(source), keep_older=args.keep) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The document worker image for the code on disk.")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="build the image for this code (if not built)")
    build.add_argument("--force", action="store_true", help="build even when it is built")
    build.add_argument("--no-cache", action="store_true", help="rebuild every layer")
    build.add_argument("--no-prune", action="store_true",
                       help="keep older builds and the build cache")
    build.set_defaults(func=cmd_build)
    status = sub.add_parser("status", help="what this code needs, what is built, what serves")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)
    prune = sub.add_parser("prune", help="remove older builds and week-old unused cache on Kazma's engine")
    prune.add_argument("--keep", type=int, default=None,
                       help="older builds to keep besides (default: only the newest one this checkout can't judge)")
    prune.set_defaults(func=cmd_prune)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
