"""The editor of the terminal app, used as a person uses it: open a file, type, save, leave.

What can go wrong for the owner: his text is lost, or a file of his is emptied or spoiled, while the screen says
"Saved" or says nothing. The keys are pressed on the real screen (Textual's own driver) and the files are real
ones in a folder of the test; only the owner's yes or no to a change is played by the test.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.ide import service as ide_service
from kazma_tui.app import KazmaTUI
from kazma_tui.editor import EditorScreen, PromptScreen
from kazma_tui.files import FilesPanel
from textual.app import App
from textual.widgets import RichLog, Static, TextArea

pytestmark = pytest.mark.asyncio

LETTER = "السلام عليكم،\r\nموعدنا يوم الأحد.\r\n"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """The folder the editor works in; ``answer`` is the owner's yes or no to each change."""
    home = tmp_path / "workspace"
    home.mkdir()
    monkeypatch.setenv("KAZMA_WORKSPACE", str(home))
    monkeypatch.setattr("kazma_core.workspace.binding._WORKSPACE_ROOT", home)
    monkeypatch.setattr("kazma_core.stores.get_workspace_store", lambda: Mock(get_active_workspace=lambda: None))
    monkeypatch.setattr(ide_service, "_ide_service", None)
    return home


@pytest.fixture
def answer(monkeypatch):
    asked = AsyncMock(return_value=True)
    safety = Mock(enabled=True, is_danger_tool=lambda name: name.startswith("file_"), check=asked)
    monkeypatch.setattr("kazma_core.swarm.safety.get_safety", lambda: safety)
    return asked


class _Person:
    """Someone at the keyboard, with one file open."""

    def __init__(self, pilot) -> None:
        self.pilot, self.app = pilot, pilot.app

    async def open(self, folder, name: str) -> None:
        await self.app.push_screen(EditorScreen(name, folder))
        await self.settle()

    async def press(self, *keys: str) -> None:
        await self.pilot.press(*keys)
        await self.settle()

    async def settle(self) -> None:
        await self.pilot.pause()
        if work := [worker for worker in self.app.workers if isinstance(worker.node, EditorScreen)]:
            await self.app.workers.wait_for_complete(work)
        await self.pilot.pause()

    @property
    def text(self) -> str:
        return self.app.screen.query_one(TextArea).text

    @property
    def said(self) -> str:
        """The line under the text."""
        return str(self.app.screen.query_one("#editor-status", Static).content)

    @property
    def output(self) -> str:
        return "\n".join(line.text.rstrip() for line in self.app.screen.query_one("#editor-output", RichLog).lines)

    @property
    def editing(self) -> bool:
        return isinstance(self.app.screen, EditorScreen)


@pytest.fixture
async def person(folder, answer):
    async with App().run_test(size=(120, 40)) as pilot:
        yield _Person(pilot)


async def test_what_is_typed_is_in_the_file_and_the_rest_is_as_it_was(folder, person) -> None:
    file = folder / "رسالة.txt"
    file.write_bytes(LETTER.encode())
    await person.open(folder, file.name)
    assert person.text.splitlines() == LETTER.splitlines()
    await person.press("أ", "م", "ا", "space", "ctrl+s", "ctrl+s")
    assert "Saved" in person.said
    assert file.read_bytes() == ("أما " + LETTER).encode()
    await person.press("escape")
    assert not person.editing, "a saved file asks for nothing more"


@pytest.mark.parametrize("why", ["the owner says no", "the disk refuses"])
async def test_text_that_was_not_saved_is_not_thrown_away(folder, person, answer, why) -> None:
    """The editor called a refused save saved: Esc closed it, with no question, and the text was gone."""
    file = folder / "note.txt"
    file.write_bytes(b"old\n")
    await person.open(folder, file.name)
    if why == "the owner says no":
        answer.return_value = False
    else:
        file.unlink()
        file.mkdir()
    await person.press("n", "e", "w", "ctrl+s")
    await person.press("ctrl+s")
    assert person.said and "Saved" not in person.said, person.said
    await person.press("escape")
    assert person.editing and "Unsaved changes" in person.said and person.text.startswith("new")
    await person.press("!", "escape")
    assert person.editing, "the question before was about less text"
    for between in (person.press("ctrl+s"), person.press("f5"), person.pilot.click(TextArea, offset=(2, 2))):
        await between
        await person.press("escape")
        assert person.editing and "Unsaved changes" in person.said, "something came after the question"
    await person.press("escape")
    assert not person.editing


@pytest.mark.parametrize("held", [b"\x00\x01picture", b"x" * 3_000_000, "كتبت بترميز قديم".encode("cp1256")],
                         ids=["a picture", "too large", "an old Arabic encoding"])
async def test_a_file_the_editor_cannot_show_whole_is_never_written_over(folder, person, held) -> None:
    """The box was empty, or full of question marks, and ^S put that in the file and said "Saved"."""
    file = folder / "old.txt"
    file.write_bytes(held)
    await person.open(folder, file.name)
    await person.press("a", "ctrl+s")
    assert file.read_bytes() == held and "Saved" not in person.said


@pytest.mark.parametrize("when", ["before the save", "while the owner is asked"])
@pytest.mark.parametrize("held, other", [
    (b"first\n", "كتبه غيري\n".encode()), (LETTER.encode(), None), (b"", b"\x00\x01picture"), (b"", b"x" * 3_000_000),
], ids=["other text", "deleted", "empty, now a picture", "empty, now too large"])
async def test_a_file_changed_meanwhile_is_replaced_only_when_asked_for(folder, person, answer, held, other, when) -> None:
    """What cannot be read counted as empty; a deleted file came back with an empty line after every line."""
    file = folder / "رسالة.txt"
    file.write_bytes(held)
    await person.open(folder, file.name)

    async def somebody(*_args, **_kwargs) -> bool:
        file.unlink() if other is None else file.write_bytes(other)
        return True

    if when == "before the save":
        await somebody()
    else:
        answer.side_effect = somebody
    await person.press("m", "escape")
    await person.press("ctrl+s")
    assert (file.read_bytes() if file.exists() else None) == other and "changed on disk" in person.said, person.said
    await person.press("escape")
    assert person.editing, "the question before was not about this"
    answer.side_effect = None
    await person.press("ctrl+s")
    assert file.read_bytes() == b"m" + held and "Saved" in person.said, person.said


async def test_quitting_over_unsaved_text_asks_once(folder, answer, tmp_path, monkeypatch) -> None:
    """^Q is one key from ^W and closed everything at once, the text with it."""
    (tmp_path / "preferences.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("kazma_core.paths.preferences_path", lambda: tmp_path / "preferences.json")
    (folder / "note.txt").write_bytes(b"old")
    left: list[bool] = []
    async with KazmaTUI().run_test(size=(120, 40)) as pilot:
        monkeypatch.setattr(App, "exit", lambda *_args, **_kwargs: left.append(True))
        person = _Person(pilot)
        await person.open(folder, "note.txt")
        await person.press("ك", "ctrl+q")
        assert not left and "Press ^Q again" in person.said and person.text == "كold"
        await person.press("escape")
        assert person.editing and "Press Esc again" in person.said, "a yes to ^Q is no yes to Esc"
        answer.return_value = False
        await person.press("ctrl+q", "ctrl+s")
        await person.press("ctrl+q")
        await person.pilot.click("#btn-diff")
        await person.press(":", "q", "enter")
        assert not left and "Press ^Q again" in person.said, "the command bar asks too"
        await person.press("right")
        person.app.query_one("ChatPanel")._handle_command("/quit")
        await person.settle()
        assert not left and "Press ^Q again" in person.said, "and so does the chat"
        await person.press("ctrl+q")
        assert left


async def test_the_preview_of_an_arabic_file_is_readable(folder, monkeypatch) -> None:
    """It was read in this PC's old encoding, so every Arabic letter was two wrong ones."""
    opened = Path.open  # that PC: on CI, and here (PYTHONUTF8=1), the encoding nobody names is UTF-8
    (folder / "رسالة.txt").write_bytes(LETTER.encode())
    monkeypatch.setattr(Path, "open", lambda file, mode="r", *, encoding=None, **more: opened(
        file, mode, encoding=encoding or (None if "b" in mode else "cp1256"), **more))
    assert FilesPanel._read_preview_text(folder / "رسالة.txt", 13) == (LETTER[:13], True)


async def test_the_keys_on_the_buttons_do_what_the_buttons_say(folder, person) -> None:
    """^D is named on a button, and in the text it deleted a letter."""
    file = folder / "key.txt"
    file.write_bytes(b"one two three\n")
    await person.open(folder, file.name)
    await person.press("ctrl+right", "ctrl+d")
    assert person.text == "one two three\n", "^D is \"Git diff\""
    await person.press("ctrl+f")
    assert isinstance(person.app.screen, PromptScreen), "^F is \"Grep\""


async def test_what_was_found_is_shown_as_it_is_written(folder, person) -> None:
    """Square brackets were read as colours: the line was missing, or the search looked empty."""
    file = folder / "a.py"
    file.write_bytes(b"rows = names[/all]\nkeys: list[str] = []\n")
    await person.open(folder, file.name)
    for wanted, line in (("rows", "rows = names[/all]"), ("keys", "keys: list[str] = []")):
        await person.press("ctrl+f", *wanted, "enter")
        assert line in person.output, person.output
