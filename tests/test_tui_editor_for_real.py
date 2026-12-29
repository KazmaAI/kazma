"""The editor of the terminal app, used as a person uses it: open a file, type, save, leave.

The keys are pressed on the real screen (Textual's own driver) and the files are real ones in a folder of the test;
only the owner's yes or no to a change is played by the test.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.ide import service as ide_service
from kazma_tui.app import KazmaTUI
from kazma_tui.editor import EditorScreen, PromptScreen
from kazma_tui.files import FilesPanel
from textual.app import App
from textual.events import Key, Paste
from textual.widgets import Button, RichLog, Static, TextArea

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

    # What is on the screen now; "said" is the line under the text.
    text = property(lambda self: self.app.screen.query_one(TextArea).text)
    said = property(lambda self: str(self.app.screen.query_one("#editor-status", Static).content))
    output = property(lambda self: "\n".join(line.text.rstrip() for line in self.app.screen.query_one(RichLog).lines))
    editing = property(lambda self: isinstance(self.app.screen, EditorScreen))


@pytest.fixture
async def person(folder, answer):
    async with App().run_test(size=(120, 40)) as pilot:
        yield _Person(pilot)


@pytest.mark.parametrize("body,letter", [(LETTER, "أ"), ("a\ufeffb\n", "x"), ("", "x"), ("\ufefftext", "أ")])
async def test_edit_starts_after_the_utf8_mark(folder, person, body, letter) -> None:
    file = folder / "note.txt"
    file.write_bytes(body.encode("utf-8-sig"))
    await person.open(folder, file.name)
    await person.press(letter, "ctrl+s")
    assert file.read_bytes() == (letter + body).encode("utf-8-sig")
    assert person.text == letter + body
    await person.press("ctrl+s", "escape")
    assert not person.editing
    assert file.read_bytes() == (letter + body).encode("utf-8-sig")

    await person.open(folder, file.name)
    assert person.text == letter + body
    await person.press("escape")
    assert not person.editing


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
    for key in ("!", "escape"):  # handed over at once, as after a pause of the app
        person.app.post_message(Key(key, "!"))
    await person.settle()
    assert person.editing and "!" in person.text, "the question before was about less text"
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

    answer.side_effect = somebody
    if when == "before the save":
        await answer()
    await person.press("m", "escape")
    for since in ("escape", "ctrl+g", "backspace", "m"):  # each takes the notice, and the answer to it, off the screen
        await person.press("ctrl+s")
        assert (file.read_bytes() if file.exists() else None) == other and "changed on disk" in person.said, since
        answer.side_effect = None
        await person.press(since)
        assert person.editing, "the question before was not about this"
    await person.press("ctrl+s")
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
        await person.press("ctrl+q")
        assert left


async def test_the_preview_of_an_arabic_file_is_readable(folder, monkeypatch) -> None:
    """It was read in this PC's old encoding, so every Arabic letter was two wrong ones."""
    opened = Path.open  # that PC: on CI, and here (PYTHONUTF8=1), the encoding nobody names is UTF-8
    (folder / "رسالة.txt").write_bytes(LETTER.encode())
    monkeypatch.setattr(Path, "open", lambda file, mode="r", *, encoding=None, **more: opened(
        file, mode, encoding=encoding or (None if "b" in mode else "cp1256"), **more))
    assert FilesPanel._read_preview_text(folder / "رسالة.txt", 13) == (LETTER[:13], True)


@pytest.mark.parametrize(("language", "label"), [("en", "Swarm"), ("ar", "السرب")])
async def test_the_keys_on_the_buttons_do_what_the_buttons_say(folder, person, monkeypatch, language, label) -> None:
    """^D is named on a button, and in the text it deleted a letter."""
    person.app.theme_manager = Mock(language=language)
    file = folder / "key.txt"
    file.write_bytes(b"one two three\n")
    await person.open(folder, file.name)
    assert str(person.app.screen.query_one("#btn-swarm", Button).label) == label
    await person.press("ctrl+right", "ctrl+d")
    assert person.text == "one two three\n", "^D is \"Git diff\""
    sent = AsyncMock(return_value={"ok": True, "task_id": "t1"})
    monkeypatch.setattr(ide_service.IdeService, "send_to_swarm", sent)
    await person.press("end", "ctrl+w", "ctrl+w", "ctrl+w")
    assert person.text == "\n" and not sent.await_count, "in the text ^W deletes a word; a swarm costs money"
    await person.pilot.click("#btn-diff")
    await person.press("ctrl+w")
    assert person.text == "\n" and sent.await_count == 1, "outside the text ^W is \"Swarm\""
    person.app.screen.query_one("#btn-swarm").press()
    await person.settle()
    assert sent.await_count == 2, "and so is its button"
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


@pytest.mark.parametrize("held", [
    *(f"a = 1\n{mark}\nb = 2\n" for mark in "\v\f\x1c\x1d\x1e\x85\u2028\u2029"),
    "a\rb\nc\n", "a\r\nb\nc\n", "50%\r60%\r100%\ndone\n",
], ids=ascii)
async def test_a_save_changes_nothing_that_was_not_typed(folder, person, held) -> None:
    """It said Saved, and a character or a line end nobody touched was another one."""
    file = folder / "a.py"
    file.write_bytes(held.encode())
    await person.open(folder, file.name)
    assert "mixed line ends" in person.said, "it is locked, and says why"
    await person.press("x", "ctrl+s")
    assert file.read_bytes() == held.encode() and "mixed line ends" in person.said, person.said


async def test_a_locked_file_is_shown_and_says_why_it_takes_no_text(folder, answer, tmp_path, monkeypatch) -> None:
    """Its letters went to the app: `m` changed the tab behind the editor."""
    (tmp_path / "preferences.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("kazma_core.paths.preferences_path", lambda: tmp_path / "preferences.json")
    (folder / "a.py").write_bytes(b"a = 1\n\x0c\nb = 2\n")
    async with KazmaTUI().run_test(size=(120, 40)) as pilot:
        person = _Person(pilot)
        sent = AsyncMock(return_value={"ok": True, "task_id": "t1"})
        monkeypatch.setattr(ide_service.IdeService, "send_to_swarm", sent)
        await person.open(folder, "a.py")
        assert "b = 2" in person.text and "form feed" in person.said
        await person.press("m", "?", "ctrl+w")
        assert person.editing and person.app.query_one("#main-tabs").active == "dashboard" and not sent.await_count
        await person.press("ctrl+s")
        assert "form feed" in person.said
        await person.press("escape")
        assert not person.editing


async def test_a_file_another_program_holds_is_not_called_changed(folder, person, answer, monkeypatch) -> None:
    file = folder / "note.txt"
    file.write_bytes(b"old")
    await person.open(folder, file.name)
    with monkeypatch.context() as held:
        held.setattr(Path, "read_bytes", Mock(side_effect=PermissionError("in use")))
        await person.press("a", "ctrl+s")
        assert "in use" in person.said, person.said
        assert not answer.await_count, "the owner was asked for a save that cannot be right"
    assert file.read_bytes() == b"old"
    await person.press("ctrl+s")
    assert file.read_bytes() == b"aold" and "Saved" in person.said, person.said


@pytest.mark.parametrize("clipboard", [False, True])
@pytest.mark.parametrize("language", ["ar", "en"])
async def test_paste_keeps_the_selection_if_it_would_change_a_character(folder, person, monkeypatch, clipboard, language):
    file = folder / "note.txt"
    original = "note\nرسالة"
    file.write_bytes(original.encode())
    person.app.theme_manager = Mock(language=language)
    await person.open(folder, file.name)
    area = person.app.screen.query_one(TextArea)
    area.focus()
    area.select_all()
    await person.settle()

    async def paste(value):
        if clipboard:
            monkeypatch.setattr(App, "clipboard", property(lambda self: value))
            await person.press("ctrl+v")
        else:
            person.app.post_message(Paste(value))
            await person.settle()

    for mark in "\v\f\x1c\x1d\x1e\x85\u2028\u2029":
        await paste("a" + mark + "b")
        assert person.text == area.selected_text == original
        assert ("لم يُلصق" if language == "ar" else "Not pasted") in person.said
    assert file.read_bytes() == original.encode()

    await paste("hello\nأهلاً")
    assert person.text == "hello\nأهلاً"
    await person.press("ctrl+s")
    assert file.read_bytes() == person.text.encode()


async def test_the_refusal_of_an_old_encoding_is_in_the_terminals_language(folder, person) -> None:
    (folder / "old.txt").write_bytes("قديم".encode("cp1256"))
    person.app.theme_manager = Mock(language="ar")
    await person.open(folder, "old.txt")
    await person.press("ctrl+s")
    assert "الملف old.txt ليس نصًا بترميز UTF-8" in person.said, person.said


async def test_a_card_over_the_editor_ends_the_question_under_it(folder, person) -> None:
    (folder / "note.txt").write_bytes(b"old")
    await person.open(folder, "note.txt")
    await person.press("a", "escape")
    await person.app.push_screen(PromptScreen("Allow?"))
    await person.app.pop_screen()
    await person.press("escape")
    assert person.editing and "Unsaved changes" in person.said


async def test_text_typed_while_a_save_waits_for_the_owner_is_not_called_saved(folder, person, answer) -> None:
    """The later save comes after the earlier one, whichever the owner answers first."""
    file = folder / "note.txt"
    file.write_bytes(b"old")
    yes, asked = asyncio.Event(), []

    async def slow(*_args, **_kwargs) -> bool:
        asked.append(1)
        if len(asked) == 1:
            await yes.wait()
        return True

    answer.side_effect = slow
    await person.open(folder, file.name)
    await person.pilot.press("a", "ctrl+s")
    while not asked:
        await person.pilot.pause(0.02)
    await person.pilot.press("b")
    yes.set()
    await person.settle()
    assert file.read_bytes() == b"aold" and person.text == "abold"
    await person.press("escape")
    assert person.editing and "Unsaved changes" in person.said, "the b is in no file"

    asked.clear()
    yes.clear()
    await person.pilot.press("ctrl+s")
    while not asked:
        await person.pilot.pause(0.02)
    await person.pilot.press("c", "ctrl+s")
    await person.pilot.pause(0.2)
    yes.set()
    await person.settle()
    assert file.read_bytes() == b"abcold" and "Saved" in person.said, person.said


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"], ids=ascii)
async def test_a_second_save_asks_nothing_and_keeps_every_line_end(folder, person, end) -> None:
    file = folder / "same.txt"
    file.write_bytes(f"a{end}b{end}c{end}".encode())
    await person.open(folder, file.name)
    await person.press("x", "ctrl+s")
    await person.press("y", "ctrl+s")
    assert "Saved" in person.said and file.read_bytes() == f"xya{end}b{end}c{end}".encode(), person.said


@pytest.mark.parametrize(("width", "height"), [(120, 40), (80, 24), (160, 40)])
async def test_editor_toolbar_fits_and_close_can_be_clicked(folder, person, width, height):
    (folder / "note.txt").write_text("unchanged", encoding="utf-8")
    await person.open(folder, "note.txt")
    await person.pilot.resize_terminal(width, height)
    await person.settle()
    screen = person.app.screen
    toolbar = screen.query_one(".editor-toolbar")
    buttons = list(toolbar.query(Button))
    assert len(buttons) == 9
    for button in buttons:
        assert toolbar.content_region.contains_region(button.region), (button.id, button.region, toolbar.content_region)
        assert button.content_region.width >= len(str(button.label)) + 2 * button.styles.line_pad, button.id
    assert screen.query_one(TextArea).content_region.height >= 1
    assert await person.pilot.click("#btn-close")
    await person.settle()
    assert not person.editing


async def test_a_file_only_looked_at_closes_with_no_question(folder, person) -> None:
    file = folder / "mixed.txt"
    file.write_bytes(b"a\r\nb\nc\n")
    await person.open(folder, file.name)
    await person.press("escape")
    assert not person.editing


async def test_a_utf8_file_that_holds_the_replacement_letter_can_be_saved(folder, person) -> None:
    file = folder / "about-unicode.txt"
    file.write_bytes("the letter \ufffd\n".encode())
    await person.open(folder, file.name)
    await person.press("a", "ctrl+s")
    assert file.read_bytes() == "athe letter \ufffd\n".encode() and "Saved" in person.said


async def test_the_refusal_is_a_sentence_and_the_name_is_shown_whole(folder, person) -> None:
    file = folder / "[red]old.txt"
    file.write_bytes("قديم".encode("cp1256"))
    await person.open(folder, file.name)
    # render(): what is on the screen; .content is only what was handed over, square brackets and all.
    assert "[red]old.txt" in str(person.app.screen.query_one(".editor-header", Static).render())
    await person.press("ctrl+s")
    shown = str(person.app.screen.query_one("#editor-status", Static).render())
    assert "[red]old.txt is not UTF-8 text" in shown, shown


async def test_a_save_that_breaks_leaves_the_text_unsaved(folder, person, monkeypatch) -> None:
    (folder / "note.txt").write_bytes(b"old")
    await person.open(folder, "note.txt")
    monkeypatch.setattr(ide_service.IdeService, "write_file", AsyncMock(side_effect=OSError("[disk] gone")))
    await person.press("a", "ctrl+s")
    assert "[disk] gone" in person.said, person.said
    await person.press("escape")
    assert person.editing


async def test_the_preview_of_an_old_encoding_opens(folder) -> None:
    (folder / "old.txt").write_bytes("قديم one".encode("cp1256"))
    assert FilesPanel._read_preview_text(folder / "old.txt", 100)[0].endswith(" one")
