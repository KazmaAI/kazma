from __future__ import annotations

import logging
from unittest.mock import AsyncMock

import pytest
from textual.app import App
from textual.widgets import Button, TextArea

from kazma_tui.editor import EditorScreen
from kazma_tui.files import FilesPanel

logger = logging.getLogger(__name__)


@pytest.mark.asyncio
async def test_open_button_uses_the_editor_action(monkeypatch, tmp_path):
    monkeypatch.setattr(EditorScreen, "_load", AsyncMock())
    monkeypatch.setattr(FilesPanel, "_editor_target", staticmethod(lambda path: (path.name, tmp_path)))
    monkeypatch.chdir(tmp_path)

    class Host(App):
        def compose(self):
            yield FilesPanel()

    async with Host().run_test(size=(120, 40)) as p:
        panel = p.app.query_one(FilesPanel)
        await p.click("#open-editor")
        assert not isinstance(p.app.screen, EditorScreen)
        await p.pause(.35)
        panel._selected_path = tmp_path / "sample.txt"
        await p.click("#open-editor")
        await p.pause()
        assert isinstance(p.app.screen, EditorScreen)
        assert p.app.screen.rel_path == "sample.txt"


@pytest.mark.asyncio
async def test_two_edit_presses_open_one_screen(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(EditorScreen, "_load", AsyncMock())
    monkeypatch.setattr(FilesPanel, "_editor_target", staticmethod(lambda path: (path.name, tmp_path)))

    class Host(App):
        def compose(self):
            yield FilesPanel()

    async with Host().run_test(size=(120, 40)) as pilot:
        files = pilot.app.screen
        panel = files.query_one(FilesPanel)
        panel._selected_path = tmp_path / "sample.txt"
        button = panel.query_one("#open-editor", Button)

        # Both events reach the panel before the first editor mounts.
        button.press()
        button.press()
        await pilot.pause()
        editor = pilot.app.screen
        assert isinstance(editor, EditorScreen)
        assert editor.rel_path == "sample.txt"
        assert sum(isinstance(s, EditorScreen) for s in pilot.app.screen_stack) == 1

        area = editor.query_one(TextArea)
        area.load_text("draft مسودة")
        await panel.action_open_editor()
        assert pilot.app.screen is editor
        assert area.text == "draft مسودة"

        await pilot.app.pop_screen()
        await panel.action_open_editor()
        await pilot.pause()
        assert isinstance(pilot.app.screen, EditorScreen)
        assert pilot.app.screen is not editor
