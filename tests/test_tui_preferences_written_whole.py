"""The terminal app writes ``preferences.json`` whole (2026-12-25).

Both writers of the file, the theme manager and the tour, wrote it in place
with ``write_text``: the file is empty between its truncation and its text.
The save runs on a thread, so a reader in that moment met an empty file. In CI
that was ``test_ctrl_l_switches_the_language_and_keeps_it`` (``Expecting value:
line 1 column 1``); in the app it is a second terminal that starts at that
moment, takes the file for unreadable, starts from the defaults and saves
them over the person's choices.

Now each write goes through ``kazma_core.atomic_files``: the old file or the
new one, never a part. The gate holds every write of the package to it.
"""
from __future__ import annotations

import ast
import json
import logging
import os
from pathlib import Path

import pytest

logger = logging.getLogger(__name__)

PACKAGE = Path(__file__).resolve().parent.parent / "kazma-tui" / "kazma_tui"

#: Calls that put bytes into a file where it stands.
IN_PLACE = ("write_text", "write_bytes")
WRITING_MODES = frozenset("wax+")


def in_place_writes(source: str) -> list[int]:
    """The lines of *source* that write a file where it stands."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in IN_PLACE:
            lines.append(node.lineno)
        elif name == "open":
            mode = next((k.value for k in node.keywords if k.arg == "mode"), None)
            if mode is None and len(node.args) > (0 if isinstance(func, ast.Attribute) else 1):
                mode = node.args[0 if isinstance(func, ast.Attribute) else 1]
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                if WRITING_MODES & set(mode.value):
                    lines.append(node.lineno)
            elif mode is not None:
                lines.append(node.lineno)  # a mode nobody can read here is taken for a writing one
    return sorted(lines)


def test_no_file_of_the_terminal_app_is_written_in_place():
    found = {
        f"{path.relative_to(PACKAGE).as_posix()}:{line}"
        for path in sorted(PACKAGE.rglob("*.py"))
        for line in in_place_writes(path.read_text(encoding="utf-8"))
    }
    assert not found, (
        "the terminal app writes a file where it stands: a reader can meet it empty or half written. "
        f"Write it with kazma_core.atomic_files.atomic_write_text: {sorted(found)}"
    )


def test_control_the_gate_sees_each_way_of_writing_in_place():
    source = (
        "p.write_text('x')\n"
        "p.write_bytes(b'x')\n"
        "open(name, 'w')\n"
        "p.open('a')\n"
        "open(name, mode='r+')\n"
        "open(name, mode)\n"
        "open(name)\n"
        "p.open('r')\n"
        "p.read_text()\n"
    )
    assert in_place_writes(source) == [1, 2, 3, 4, 5, 6]


def _manager(tmp_path, monkeypatch):
    from kazma_tui.themes import theme_manager

    path = tmp_path / "prefs" / "preferences.json"  # a folder of its own: tmp_path holds the test's data folder too
    monkeypatch.setattr("kazma_core.paths.preferences_path", lambda: path)
    manager = theme_manager.ThemeManager()
    assert manager.CONFIG_FILE == path
    return manager, path


def test_a_save_that_fails_leaves_the_old_preferences(tmp_path, monkeypatch):
    """Control of the repair: written in place, the old file was gone before
    the failure. ``os.fsync`` fails here, as a full disk makes it."""
    manager, path = _manager(tmp_path, monkeypatch)
    manager._preferences["language"] = "ar"
    assert manager._write_preferences() is True
    before = path.read_bytes()
    assert json.loads(before)["language"] == "ar"

    def full(_fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    manager._preferences["language"] = "en"
    assert manager._write_preferences() is False
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["preferences.json"]  # no half-written file beside it


def test_a_reader_never_meets_the_file_between_its_truncation_and_its_text(tmp_path, monkeypatch):
    """At the one moment the new file takes the old one's place, the old one
    is still whole and the new one is whole beside it."""
    from kazma_core import atomic_files

    manager, path = _manager(tmp_path, monkeypatch)
    assert manager._write_preferences() is True
    seen: list[tuple[dict, dict]] = []
    real = atomic_files.replace_shared

    def watched(src, dst, **kwargs):
        seen.append((json.loads(Path(dst).read_text(encoding="utf-8")), json.loads(Path(src).read_text(encoding="utf-8"))))
        return real(src, dst, **kwargs)

    monkeypatch.setattr(atomic_files, "replace_shared", watched)
    manager._preferences["language"] = "ar"
    assert manager._write_preferences() is True
    assert [(old["language"], new["language"]) for old, new in seen] == [("en", "ar")]
    assert json.loads(path.read_text(encoding="utf-8"))["language"] == "ar"


def test_the_tour_saves_the_preferences_whole_too(tmp_path, monkeypatch):
    from kazma_core import atomic_files
    from kazma_tui.widgets.tutorial import TutorialScreen

    path = tmp_path / "preferences.json"
    path.write_text(json.dumps({"language": "ar"}), encoding="utf-8")
    monkeypatch.setattr("kazma_core.paths.preferences_path", lambda: path)
    renamed: list[str] = []
    real = atomic_files.replace_shared

    def watched(src, dst, **kwargs):
        renamed.append(Path(dst).name)
        assert json.loads(Path(dst).read_text(encoding="utf-8")) == {"language": "ar"}
        return real(src, dst, **kwargs)

    monkeypatch.setattr(atomic_files, "replace_shared", watched)
    TutorialScreen._save_preferences()
    assert renamed == ["preferences.json"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"language": "ar", "tutorial_completed": True,
                                                              "theme": "kazma-dark"}


@pytest.mark.parametrize("left", ["", "{", "[1, 2]"])
def test_a_file_that_holds_no_preferences_starts_from_the_defaults(tmp_path, monkeypatch, left):
    """What a write in place could leave behind is still read without an error."""
    path = tmp_path / "preferences.json"
    path.write_text(left, encoding="utf-8")
    monkeypatch.setattr("kazma_core.paths.preferences_path", lambda: path)
    from kazma_tui.themes import theme_manager

    manager = theme_manager.ThemeManager()
    assert manager.language == "en"
