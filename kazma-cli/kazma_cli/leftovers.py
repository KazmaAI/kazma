"""What a previous Kazma update can safely give up in this Python environment."""

from __future__ import annotations

import json
import logging
import sys
import tomllib
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from kazma_core.atomic_files import atomic_write_text

logger = logging.getLogger(__name__)


@dataclass
class _Plan:
    record: Path
    packages: dict[str, str]
    kept: dict[str, str]
    marked: list[str]
    remove: dict[str, str]

    def save(self, *, protect: bool) -> None:
        """Mark the entire batch before uninstalling. Clear only after a good import."""
        kept = self.kept | self.remove if protect else self.kept
        atomic_write_text(self.record, json.dumps(
            {"packages": self.packages, "kept": kept, "marked": self.marked}, sort_keys=True))


def _previous(path: Path) -> tuple[dict[str, str], dict[str, str], set[str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        for group in (data["packages"], data["kept"]):
            for name, version in group.items():
                if canonicalize_name(name, validate=True) != name:
                    raise ValueError("Unexpected package name")
                Version(version)
        return data["packages"], data["kept"], set(data["marked"])
    except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError):
        logger.debug("No usable package record yet", exc_info=True)
        return {}, {}, set()


def _requested(dist: metadata.Distribution, name: str, marked: set[str]) -> bool:
    """Whether somebody asked for it by name. uv up to 0.13 marks every package an update pins,
    so uv's mark counts only when it is newer than the record (*marked*)."""
    folder = getattr(dist, "_path", None)
    inside = isinstance(folder, Path) and folder.resolve().is_relative_to(Path(sys.prefix).resolve())
    if not inside or folder.suffix != ".dist-info":
        return True
    try:
        (folder / "REQUESTED").lstat()
    except FileNotFoundError:
        return False
    return name not in marked or ((by := folder / "INSTALLER").exists() and by.read_text(encoding="utf-8").strip()) != "uv"


def plan(root: Path) -> _Plan:
    """Read all lock platforms and groups, even those omitted by uv export."""
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    if lock.get("version") != 1 or not isinstance(lock.get("package"), list) or not lock["package"]:
        raise ValueError("Unusable uv.lock")
    locked: set[str] = set()
    for row in lock["package"]:
        Version(row["version"])
        locked.add(canonicalize_name(row["name"], validate=True))

    record = Path(sys.prefix) / "kazma-packages.json"
    old, kept, marked = _previous(record)
    marks: list[str] = []
    packages: dict[str, str] = {}
    candidates: dict[str, str] = {}
    needs: dict[str, set[str]] = {}
    for dist in metadata.distributions():
        raw_name = (dist.metadata or {}).get("Name")
        if not raw_name:
            continue
        name = canonicalize_name(raw_name, validate=True)
        if name in needs:
            raise ValueError(f"Ambiguous installed distribution: {name}")
        # Markers are not evaluated: even an unused extra may need a package.
        needs[name] = {canonicalize_name(Requirement(req).name) for req in dist.requires or ()}
        if name in locked:
            Version(dist.version)
            packages[name] = dist.version
            if _requested(dist, name, set()):
                marks.append(name)
        elif (name in old and old[name] == dist.version and kept.get(name) != dist.version
              and name not in {"kazma", "pip", "setuptools", "wheel", "uv"}
              and not name.startswith("kazma-") and not _requested(dist, name, marked)):
            candidates[name] = old[name]

    # Peel off unreferenced packages and their edges. Cycles stay installed.
    remove = {}
    while candidates:
        free = candidates.keys() - set().union(*needs.values())
        if not free:
            break
        for name in free:
            remove[name] = candidates.pop(name)
            del needs[name]
    return _Plan(record, packages, kept, sorted(marks), dict(sorted(remove.items())))
