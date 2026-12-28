"""The links a copy of the data folder meets (``workspace.real_paths.own_files``
walks it and follows none).

Directly in the data folder a link is an install's own layout -- a database, a
file or ``document-store`` on another disk -- and every copy takes what it
leads to. Anywhere below, a link is left out, and each one is named: in the
copy's manifest, in one WARNING and, when it leads to files that are nowhere in
the copy, in the gap alert. Nothing is left out in silence.

Standard library only, and *real_paths* can be handed in: ``scripts/
backup_kazma.py`` loads both by their path.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from types import ModuleType
from typing import Any

__all__ = ["leads_out", "linked_files_at_top", "links_below", "named"]

#: A manifest names at most this many links (its count is always whole).
NAMED = 1000


@contextmanager
def _no_half(src: Path, dest: Path) -> Iterator[None]:
    """A copy that breaks off leaves no half behind. What stood at *dest* before stays (a backup path
    can name the person's own file), and so does a whole copy whose date or rights were refused."""
    new = not os.path.lexists(dest)
    try:
        yield
    except (subprocess.SubprocessError, OSError):
        whole = False
        with suppress(OSError):
            whole = dest.stat().st_size == src.stat().st_size
        with suppress(OSError):
            if new and not whole:
                dest.unlink(missing_ok=True)
        raise


def _raw(src: Path, dest: Path, main: Path | None = None) -> None:
    """Copy one file of the database *main* byte for byte, whole or not at all."""
    from kazma_core.security.child_env import tool_child_env

    try:
        with _no_half(src, dest):
            if os.name == "nt":
                shutil.copy2(src, dest)
            else:
                subprocess.run(["/bin/cp", "-p", src.absolute(), dest.absolute()], check=True, timeout=120,
                               env=tool_child_env(), capture_output=True)
    except (subprocess.SubprocessError, OSError) as exc:
        said = (getattr(exc, "stderr", None) or str(exc).encode()).decode(errors="replace").strip()
        # Callers skip a database that is gone. A missing /bin/cp or journal must not read as one.
        gone = not (main or src).exists()
        raise (FileNotFoundError if gone else OSError)(f"Database recovery copy failed: {said[-160:]}") from exc


def copy_asset(src: Path, dest: Path) -> bool:
    """Prefer a locked snapshot. Preserve recovery files if SQLite cannot read it."""
    from kazma_core.db.sqlite_snapshot import is_database, snapshot_copy
    from kazma_core.store_registry import _DB_SIDECARS

    # Check the main file first. Never probe shared memory with SQLite.
    if src.name.lower().endswith(_DB_SIDECARS):
        base = src.name.rsplit("-", 1)[0]
        if base and is_database(src.with_name(base), damaged=True):
            return False
    # SQLite on Windows keeps the log beside the link. POSIX uses the target.
    src = src if os.name == "nt" else src.resolve()
    # Shared memory isn't read here: closing a plain handle would drop the database's locks.
    if not src.name.lower().endswith("-shm") and is_database(src, damaged=True):
        sides = [(Path(str(src) + suffix), Path(str(dest) + suffix)) for suffix in ("-journal", "-wal")]
        if any(os.path.islink(p) for p, _ in sides):
            raise OSError("Cannot snapshot a database with a linked recovery file")
        try:
            # SQLite cleans up its own temporary WAL files on a normal last close.
            snapshot_copy(src, dest, read_only=src.stat().st_nlink > 1 or any(p.exists() for p, _ in sides))
            shutil.copystat(src, dest)
        except sqlite3.Error as exc:
            if "locked" in str(exc) or "busy" in str(exc):
                raise OSError(f"Database snapshot failed: {exc}") from exc
            with tempfile.TemporaryDirectory(dir=dest.parent) as folder:  # every part, or none
                stage = Path(folder)
                for part, target in [*sides, (src, dest)]:
                    if target == dest or part.is_file():
                        _raw(part, stage / target.name, src)
                for part in sorted(stage.iterdir(), key=lambda p: p.name == dest.name):  # the database last
                    os.replace(part, dest.with_name(part.name))
        return True
    if src.name.lower().endswith(_DB_SIDECARS) or any(Path(f"{src}{end}").exists() for end in ("-shm", "-journal")):
        _raw(src, dest)
    else:
        with _no_half(src, dest):
            shutil.copy2(src, dest)
    return True


def _links(real_paths: ModuleType | None) -> Any:
    if real_paths is not None:
        return real_paths
    from kazma_core.workspace import real_paths as own

    return own


def linked_files_at_top(root: Path, *, real_paths: ModuleType | None = None) -> list[Path]:
    """The links directly in *root* that are no folder: one that leads to
    nothing now (its disk is away) too, so that a copy says it could not take
    it. A linked folder there is the walk's (``linked_at_top``)."""
    paths = _links(real_paths)
    try:
        with os.scandir(root) as found:
            names = sorted(entry.path for entry in found)
    except OSError:
        return []
    return [Path(name) for name in names if paths.is_linked(name) and not os.path.isdir(name)]


def links_below(folders: Iterable[Path], *, top: Path | None = None, keep: Callable[[Path], bool] | None = None,
                real_paths: ModuleType | None = None) -> list[Path]:
    """The links in *folders* (the ones a walk read), which the walk left:
    not those directly in *top*, and not those whose name a copy leaves out
    anyway (*keep*)."""
    paths = _links(real_paths)
    left: list[Path] = []
    for folder in folders:
        if folder == top:
            continue
        try:
            with os.scandir(folder) as found:
                names = sorted(entry.path for entry in found)
        except OSError:
            continue  # gone since the walk read it
        left += [Path(name) for name in names if paths.is_linked(name) and (keep is None or keep(Path(name)))]
    return left


def leads_out(link: Path, root: Path, *, real_paths: ModuleType | None = None) -> bool:
    """Whether *link* leads to something that is there and not inside *root*:
    files no copy of *root* holds."""
    return os.path.exists(link) and not _links(real_paths).inside(link, root)


def named(paths: list[str], *, most: int = 20) -> str:
    """*paths* in one line."""
    more = f" (+{len(paths) - most} more)" if len(paths) > most else ""
    return ", ".join(paths[:most]) + more
