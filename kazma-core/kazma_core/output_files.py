"""Portable names and exclusive creation for outputs named by Kazma."""
from __future__ import annotations

from collections.abc import Iterator
from itertools import count
from pathlib import Path

from kazma_core.workspace.projects_folder import output_stem as output_stem


def numbered(path: Path) -> Iterator[Path]:
    yield path
    for n in count(2):
        yield path.with_stem(f"{path.stem}-{n}")


def write_output(path: Path, data: bytes = b"", *, companion: str = "") -> Path:
    """Write once, or reserve empty files for the private export writer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for target in numbered(path):
        try:
            stream = target.open("xb")
        except FileExistsError:
            continue
        try:
            with stream:
                stream.write(data)
            if companion:
                target.with_suffix(companion).touch(exist_ok=False)
            return target
        except OSError as exc:
            target.unlink(missing_ok=True)
            if not companion or not isinstance(exc, FileExistsError):
                raise
