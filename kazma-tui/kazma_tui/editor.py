"""Editor screen — in-TUI code editor backed by the transport-agnostic IDE service.

The editor is fully additive: it opens as a pushed Screen on top of the Files
tab and never touches the supervisor graph, swarm engine, or safety/HITL code.
All mutating/executing operations go through ``get_ide_service()`` so the same
HITL danger-tool gate the agent/swarm use is enforced here too.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ItemGrid, Vertical
from textual.content import Content
from textual.events import Key, Paste
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Input, RichLog, Static, TextArea

from kazma_core.english_count import count_noun
from kazma_tui.i18n import word

__all__ = ["EditorScreen", "PromptScreen"]

logger = logging.getLogger(__name__)

_BAD, _GOOD, _WARN, _TITLE = "#ef4444", "#22c55e", "#f59e0b", "bold"

# A file's language is set only when this Textual build can highlight it
# (``TextArea.available_languages``); plain text is no language at all. With
# tree-sitter installed (the code index's extra), Textual raises for any name
# it does not have -- "plaintext" included -- and the editor screen did not
# open (2026-11-13). Without tree-sitter it ignored the name, which hid it.


class PromptScreen(ModalScreen[str]):
    """Generic single-line prompt modal (used for Grep pattern / run command)."""

    def __init__(self, title: str, placeholder: str = "", initial: str = "") -> None:
        super().__init__()
        self._title = title
        self._placeholder = placeholder
        self._initial = initial

    def compose(self) -> ComposeResult:
        yield Vertical(
            Static(self._title, classes="prompt-title"),
            Input(placeholder=self._placeholder, value=self._initial, id="prompt-input"),
            Horizontal(
                Button("OK", variant="primary", id="prompt-ok"),
                Button("Cancel", id="prompt-cancel"),
                classes="prompt-buttons",
            ),
            classes="prompt-box",
        )

    def on_mount(self) -> None:
        self.query_one("#prompt-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "prompt-ok":
            value = self.query_one("#prompt-input", Input).value.strip()
            self.dismiss(value)
        else:
            self.dismiss("")


class _EditorText(TextArea):
    def _refuse_paste(self, text: str) -> bool:
        # Textual splits on these characters too, then joins with ordinary line ends.
        if self.read_only or not any(mark in text for mark in "\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
            return False
        self.screen._set_status(word("editor.paste_marks"), _WARN)
        return True

    def on_paste(self, event: Paste) -> None:
        if self._refuse_paste(event.text):
            event.prevent_default()
            event.stop()

    def action_paste(self) -> None:
        if not self._refuse_paste(self.app.clipboard):
            super().action_paste()


class EditorScreen(Screen[None]):
    """Full-screen code editor for a single workspace file.

    Args:
        rel_path: Path relative to the IDE workspace root (as understood by
            ``get_ide_service()`` — ``""`` means the workspace root itself).
        workspace_root: Absolute workspace root, used to render an absolute
            path in the title. The backend is the source of truth for scoping;
            this is display-only.
    """

    DEFAULT_CSS = """
    EditorScreen { background: $surface; }
    EditorScreen .editor-header {
        height: auto;
        padding: 0 1;
        background: $boost;
        color: $text;
    }
    EditorScreen TextArea { height: 1fr; border: solid $border; }
    EditorScreen .editor-toolbar Button { width: 1fr; min-width: 0; margin: 0 1 0 0; }
    EditorScreen .editor-status {
        height: auto;
        padding: 0 1;
        background: $boost;
        color: $text;
    }
    EditorScreen RichLog#editor-output {
        height: 12;
        max-height: 40%;
        border: solid $border;
        background: $panel;
    }
    EditorScreen .prompt-box {
        width: 60%;
        height: auto;
        border: solid $border;
        background: $surface;
        padding: 1 2;
    }
    EditorScreen .prompt-title { margin-bottom: 1; }
    EditorScreen .prompt-buttons { height: auto; margin-top: 1; }
    """

    BINDINGS = [
        Binding("ctrl+s", "save", "Save"),
        Binding("ctrl+r", "run_file", "Run File"),
        Binding("ctrl+t", "git_status", "Git Status"),
        # priority: in the text ^D deleted a letter where the button says "Git diff".
        # Not ^W: in the text it deletes a word, and a swarm costs money.
        Binding("ctrl+d", "git_diff", "Git Diff", priority=True),
        Binding("ctrl+g", "show_diff", "Diff vs Saved"),
        Binding("ctrl+f", "grep", "Grep"),
        Binding("ctrl+w", "send_swarm", "Swarm"),
        Binding("escape", "close", "Close", priority=True),
    ]

    def __init__(self, rel_path: str, workspace_root: Path) -> None:
        super().__init__()
        self.rel_path = rel_path
        self.workspace_root = workspace_root
        self._original: str = ""
        self._bom = ""
        self._on_disk: str | None = None  # read_file's ``mark`` of what this text was made from
        #: The question on the screen now (a word key, or a changed file's mark) and the text it is about.
        self._asked: tuple[str, ...] = ()
        self._locked = "editor.not_open"  # why the box takes no text (a word key)
        self._saving = asyncio.Lock()

    def compose(self) -> ComposeResult:
        abs_path = (self.workspace_root / self.rel_path).as_posix()
        yield Static(Content.assemble(("Editing:", "bold"), f" {self.rel_path or '(workspace root)'}  ", (abs_path, "dim")),
                     classes="editor-header")
        # Locked until the file is in it: one that could not be read was an empty box, and Save emptied it.
        yield _EditorText(id="editor-text", read_only=True)
        with ItemGrid(classes="editor-toolbar", min_column_width=16):
            yield Button("Save (^S)", id="btn-save", variant="primary")
            yield Button("Run (^R)", id="btn-run")
            yield Button("Cmd", id="btn-cmd")
            yield Button("Diff (^G)", id="btn-diff")
            yield Button("Git diff (^D)", id="btn-gitdiff")
            yield Button("Status (^T)", id="btn-status")
            yield Button("Grep (^F)", id="btn-grep")
            yield Button(word("ui.swarm"), id="btn-swarm", variant="success")
            yield Button("Close", id="btn-close")
        yield Static("Ready", id="editor-status", classes="editor-status")
        yield RichLog(id="editor-output", markup=False, highlight=True, max_lines=2000)

    async def on_mount(self) -> None:
        self.run_worker(self._load(), exclusive=True)

    # ── Loading ──────────────────────────────────────────────────────────

    async def _load(self) -> None:
        # Import lazily to avoid import cycles with kazma_core / the TUI app.
        from kazma_core.ide.service import get_ide_service

        self._set_status(f"Loading {self.rel_path or '(root)'}…")
        try:
            result = await get_ide_service().read_file(self.rel_path)
        except Exception as exc:  # backend raised unexpectedly
            logger.exception("IDE read_file failed")
            self._failed(f"Error: {exc}", f"Failed to read file: {exc}")
            return

        if not result.get("ok"):
            self._failed(result.get("error", "read failed"), result.get("error", "read failed"))
            return

        self._on_disk = result.get("mark")
        text_area = self.query_one("#editor-text", TextArea)
        # The UTF-8 mark belongs before the first cursor position.
        content = result.get("content", "")
        self._bom = "\ufeff" if content.startswith("\ufeff") else ""
        body = content.removeprefix(self._bom)
        text_area.load_text(body)
        self._original = text_area.text
        # Textual gives every line end back as one kind, and ends a line at \f or U+2028 too.
        text_area.read_only = text_area.text != body

        lang = result.get("lang", "plaintext")
        if lang in text_area.available_languages:
            text_area.language = lang
        self._set_status(f"Loaded {count_noun(result.get('lines') or 0, 'line')} · lang={lang}")
        if text_area.read_only:
            self._locked = "editor.line_marks"
            self._set_status(word(self._locked), _WARN)

    # ── Actions ──────────────────────────────────────────────────────────

    def action_save(self) -> None:
        self.run_worker(self._save_in_turn(self._asked), exclusive=False)

    async def _save_in_turn(self, asked: tuple[str, ...]) -> None:
        async with self._saving:  # a second ^S found the first one's text and called it a change on disk
            await self._save(asked)

    async def _save(self, asked: tuple[str, ...]) -> None:
        from kazma_core.ide.service import get_ide_service

        text_area = self.query_one("#editor-text", TextArea)
        if text_area.read_only:
            self._set_status(word(self._locked), _WARN)
            return
        text = text_area.text
        self._set_status("Saving…")
        service = get_ide_service()
        try:
            if (over := await self._may_replace(service, text, asked)) is None:
                return
            result = await service.write_file(self.rel_path, self._bom + text, over=over)
            if not result.get("ok"):
                error = result.get("error", "save failed")
                if key := result.get("error_key"):  # the service does not know the terminal's language
                    error = word(key, path=self.rel_path)
                self._failed(error, error)
                await self._may_replace(service, text, asked)  # it may have changed while the owner was asked
                return
            self._on_disk = (await service.read_file(self.rel_path)).get("mark")
        except Exception as exc:
            logger.exception("IDE write_file failed")
            self._failed(f"Error: {exc}", f"Save failed: {exc}")
            return
        self._original = text  # not before: a refused save asks at Close
        self._set_status(f"Saved · {result.get('output', '')}", _GOOD)
        self._write_output(f"Saved {self.rel_path}", _GOOD)

    async def _may_replace(self, service, text: str, asked: tuple[str, ...]) -> str | None:
        """The file's mark, if *text* was made from it or *asked* was about it; else None, and why is said."""
        found = await service.read_file(self.rel_path)
        if (mark := found.get("mark")) is None:  # another program holds it: nobody knows if it changed
            self._set_status(found.get("error", "read failed"), _BAD)
        elif mark == self._on_disk or asked == (mark, text):
            return mark
        else:
            self._set_status(word("editor.changed"), _WARN)
            self._asked = (mark, text)
        return None

    def action_run_file(self) -> None:
        self.run_worker(self._run_file(), exclusive=False)

    async def _run_file(self) -> None:
        from kazma_core.ide.service import get_ide_service

        self._set_status("Running file…")
        try:
            result = await get_ide_service().run_file(self.rel_path)
        except Exception as exc:
            logger.exception("IDE run_file failed")
            self._failed(f"Error: {exc}", f"Run failed: {exc}")
            return
        self._show_run_result(result)

    def action_git_status(self) -> None:
        self.run_worker(self._git("status --short"), exclusive=False)

    def action_git_diff(self) -> None:
        self.run_worker(self._git("diff"), exclusive=False)

    def action_show_diff(self) -> None:
        """Show a unified diff of the editor vs the last-saved content.

        Uses ``IdeService.diff`` (pure, no tool/HITL call). This is distinct
        from ``action_git_diff`` (``Ctrl+D``), which runs ``git diff``.
        """
        self.run_worker(self._show_diff(), exclusive=False)

    async def _show_diff(self) -> None:
        from kazma_core.ide.service import get_ide_service

        current = self.query_one("#editor-text", TextArea).text
        self._set_status("Diffing…")
        try:
            result = await get_ide_service().diff(self.rel_path, self._original, current)
        except Exception as exc:
            logger.exception("IDE diff failed")
            self._failed(f"Error: {exc}", f"Diff failed: {exc}")
            return
        # Adapt the diff() result shape ({diff, changed}) to the output
        # shape _show_run_result expects ({output}).
        adapted = {
            "ok": bool(result.get("ok")),
            "output": result.get("diff") or ("(no changes)" if not result.get("changed") else ""),
            "error": result.get("error"),
        }
        self._show_run_result(adapted, title=f"diff: {self.rel_path}")

    async def _git(self, subcommand: str) -> None:
        from kazma_core.ide.service import get_ide_service

        self._set_status(f"git {subcommand}…")
        try:
            result = await get_ide_service().git(subcommand)
        except Exception as exc:
            logger.exception("IDE git failed")
            self._failed(f"Error: {exc}", f"git {subcommand} failed: {exc}")
            return
        self._show_run_result(result, title=f"git {subcommand}")

    def action_grep(self) -> None:
        async def _on_pattern(pattern: str) -> None:
            if not pattern:
                return
            await self._grep(pattern)

        self.app.push_screen(
            PromptScreen("Grep pattern (regex):", placeholder="e.g. def .*\\("),
            lambda pattern: self.run_worker(_on_pattern(pattern), exclusive=False),
        )

    async def _grep(self, pattern: str) -> None:
        from kazma_core.ide.service import get_ide_service

        self._set_status(f"grep {pattern}…")
        try:
            result = await get_ide_service().search(pattern, glob="*", limit=100)
        except Exception as exc:
            logger.exception("IDE search failed")
            self._failed(f"Error: {exc}", f"grep failed: {exc}")
            return
        if not result.get("ok"):
            self._failed(result.get("error", "grep failed"), str(result.get("error")))
            return
        matches = result.get("matches", [])
        self._set_status(f"{len(matches)} match(es)", _GOOD)
        self._write_output(f"grep: {pattern}", _TITLE)
        if matches:
            for line in matches[:100]:
                self._write_output(line)
        else:
            self._write_output("no matches")

    def action_send_swarm(self) -> None:
        self.run_worker(self._send_swarm(), exclusive=False)

    async def _send_swarm(self) -> None:
        from kazma_core.ide.service import get_ide_service

        instruction = f"Edit and improve {self.rel_path or 'the workspace'}"
        self._set_status("Dispatching to swarm…")
        try:
            result = await get_ide_service().send_to_swarm(instruction, pattern="auto")
        except Exception as exc:
            logger.exception("IDE send_to_swarm failed")
            self._failed(f"Error: {exc}", f"Swarm dispatch failed: {exc}")
            return
        if result.get("ok"):
            task_id = result.get("task_id")
            self._set_status(f"Swarm task {task_id}", _GOOD)
            self._write_output(f"Dispatched swarm task {task_id}", _GOOD)
        else:
            self._failed(result.get("error", "swarm failed"), str(result.get("error")))

    def action_close(self) -> None:
        if not self.asks_before_leaving("editor.close"):
            self.dismiss()

    def asks_before_leaving(self, question: str) -> bool:
        """Unsaved text, and *question* (a word key) about it is not on the screen: puts it there, answers True."""
        text_area = self.query_one("#editor-text", TextArea)
        text = text_area.text  # without the letters that still wait in its queue
        if not text_area.message_queue_size and (text == self._original or self._asked == (question, text)):
            return False
        self._set_status(word(question), _WARN)
        self._asked = (question, text)
        return True

    def _take_the_question_back(self, event) -> None:
        """Anything done after the question needs a new one: the answer was about what was there before."""
        if self._asked and getattr(event, "key", "") != "ctrl+s":  # ^S answers "changed on disk"
            self._set_status("Ready")

    on_text_area_changed = on_text_area_selection_changed = on_screen_suspend = _take_the_question_back

    def on_key(self, event: Key) -> None:
        self._take_the_question_back(event)
        if event.is_printable and isinstance(self.focused, TextArea):
            event.stop()  # only a locked box passes a letter on: `m` changed the tab behind the editor

    def action_run_cmd(self) -> None:
        async def _on_cmd(cmd: str) -> None:
            if not cmd:
                return
            await self._run(cmd)

        self.app.push_screen(
            PromptScreen("Run command:", placeholder="e.g. pytest -q"),
            lambda cmd: self.run_worker(_on_cmd(cmd), exclusive=False),
        )

    async def _run(self, command: str) -> None:
        from kazma_core.ide.service import get_ide_service

        self._set_status(f"running: {command}…")
        try:
            result = await get_ide_service().run(command)
        except Exception as exc:
            logger.exception("IDE run failed")
            self._failed(f"Error: {exc}", f"Run failed: {exc}")
            return
        self._show_run_result(result, title=command)

    # ── Button wiring ────────────────────────────────────────────────────

    def on_button_pressed(self, event: Button.Pressed) -> None:
        mapping = {
            "btn-save": self.action_save,
            "btn-run": self.action_run_file,
            "btn-cmd": self.action_run_cmd,
            "btn-diff": self.action_show_diff,
            "btn-gitdiff": self.action_git_diff,
            "btn-status": self.action_git_status,
            "btn-grep": self.action_grep,
            "btn-swarm": self.action_send_swarm,
            "btn-close": self.action_close,
        }
        handler = mapping.get(event.button.id)
        if handler:
            handler()

    # ── Helpers ──────────────────────────────────────────────────────────

    # Both show *message* as it is written: square brackets in it were read as markup and vanished.
    def _set_status(self, message: str, style: str = "") -> None:
        self._asked = ()  # whatever is said here replaces the question
        try:
            self.query_one("#editor-status", Static).update(Content.styled(message, style))
        except Exception:
            logger.debug("status widget missing")

    def _write_output(self, message: str, style: str = "") -> None:
        try:
            self.query_one("#editor-output", RichLog).write(Text(message, style) if style else message)
        except Exception:
            logger.debug("output log missing")

    def _failed(self, status: str, line: str) -> None:
        self._set_status(status, _BAD)
        self._write_output(line, _BAD)

    def _show_run_result(self, result: dict, title: str = "output") -> None:
        ok = result.get("ok")
        output = result.get("output", "")
        error = result.get("error")
        if ok:
            self._set_status(f"{title}: ok", _GOOD)
            self._write_output(title, _TITLE)
            self._write_output(output or "(no output)")
        else:
            self._failed(f"{title}: {error}", f"{title} failed")
            self._write_output(error or output or "(no output)")
