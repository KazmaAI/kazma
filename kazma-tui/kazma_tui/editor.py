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
from textual.containers import Horizontal, Vertical
from textual.content import Content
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
    EditorScreen .editor-toolbar { height: auto; padding: 0 1; }
    EditorScreen .editor-toolbar Button { margin: 0 1 0 0; }
    EditorScreen .editor-status {
        height: auto;
        padding: 0 1;
        background: $boost;
        color: $text;
    }
    EditorScreen RichLog#editor-output {
        height: 12;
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
        #: What the file held when it was opened, saved, or last said to have
        #: changed: a save over anything else asks first.
        self._on_disk: str = ""
        self._saving = asyncio.Lock()

    def compose(self) -> ComposeResult:
        abs_path = (self.workspace_root / self.rel_path).as_posix()
        yield Static(Content.assemble(("Editing:", "bold"), f" {self.rel_path or '(workspace root)'}  ", (abs_path, "dim")),
                     classes="editor-header")
        # Locked until the file is in it: a file that could not be read left
        # an empty box here, and Save emptied the file.
        yield TextArea(id="editor-text", read_only=True)
        with Horizontal(classes="editor-toolbar"):
            yield Button("Save (^S)", id="btn-save", variant="primary")
            yield Button("Run (^R)", id="btn-run")
            yield Button("Cmd", id="btn-cmd")
            yield Button("Diff (^G)", id="btn-diff")
            yield Button("Git diff (^D)", id="btn-gitdiff")
            yield Button("Status (^T)", id="btn-status")
            yield Button("Grep (^F)", id="btn-grep")
            yield Button("Swarm (^W)", id="btn-swarm", variant="success")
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
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"Failed to read file: {exc}", _BAD)
            return

        if not result.get("ok"):
            self._set_status(result.get("error", "read failed"), _BAD)
            self._write_output(result.get("error", "read failed"), _BAD)
            return

        self._on_disk = result.get("content", "")
        text_area = self.query_one("#editor-text", TextArea)
        text_area.load_text(self._on_disk)
        self._original = text_area.text
        text_area.read_only = False

        lang = result.get("lang", "plaintext")
        if lang in text_area.available_languages:
            text_area.language = lang
        self._set_status(f"Loaded {count_noun(result.get('lines') or 0, 'line')} · lang={lang}")

    # ── Actions ──────────────────────────────────────────────────────────

    def action_save(self) -> None:
        self.run_worker(self._save_in_turn(), exclusive=False)

    async def _save_in_turn(self) -> None:
        async with self._saving:  # a second ^S found the first one's text and called it a change on disk
            await self._save()

    async def _save(self) -> None:
        from kazma_core.ide.service import get_ide_service

        text_area = self.query_one("#editor-text", TextArea)
        if text_area.read_only:
            self._set_status(word("editor.not_open"))
            return
        text = text_area.text
        self._set_status("Saving…")
        service = get_ide_service()
        try:
            found = (await service.read_file(self.rel_path)).get("content", "")
            if found != self._on_disk:  # gone or unreadable now counts too
                self._on_disk = found
                self._set_status(word("editor.changed"), _WARN)
                return
            result = await service.write_file(self.rel_path, text)
            if result.get("ok"):
                self._on_disk = (await service.read_file(self.rel_path)).get("content", text)
        except Exception as exc:
            logger.exception("IDE write_file failed")
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"Save failed: {exc}", _BAD)
            return
        if result.get("ok"):
            self._original = text  # not before: a refused save asks at Close
            self._set_status(f"Saved · {result.get('output', '')}", _GOOD)
            self._write_output(f"Saved {self.rel_path}", _GOOD)
        else:
            self._set_status(result.get("error", "save failed"), _BAD)
            self._write_output(result.get("error", "save failed"), _BAD)

    def action_run_file(self) -> None:
        self.run_worker(self._run_file(), exclusive=False)

    async def _run_file(self) -> None:
        from kazma_core.ide.service import get_ide_service

        self._set_status("Running file…")
        try:
            result = await get_ide_service().run_file(self.rel_path)
        except Exception as exc:
            logger.exception("IDE run_file failed")
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"Run failed: {exc}", _BAD)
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
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"Diff failed: {exc}", _BAD)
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
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"git {subcommand} failed: {exc}", _BAD)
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
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"grep failed: {exc}", _BAD)
            return
        if not result.get("ok"):
            self._set_status(result.get("error", "grep failed"), _BAD)
            self._write_output(str(result.get("error")), _BAD)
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
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"Swarm dispatch failed: {exc}", _BAD)
            return
        if result.get("ok"):
            task_id = result.get("task_id")
            self._set_status(f"Swarm task {task_id}", _GOOD)
            self._write_output(f"Dispatched swarm task {task_id}", _GOOD)
        else:
            self._set_status(result.get("error", "swarm failed"), _BAD)
            self._write_output(str(result.get("error")), _BAD)

    def action_close(self) -> None:
        if not self.asks_before_leaving("editor.close"):
            self.dismiss()

    def asks_before_leaving(self, question: str) -> bool:
        """Unsaved text, and the person was not told yet: says *question*
        (a word key) and answers True; the second time it answers False."""
        text = self.query_one("#editor-text", TextArea).text
        if text == self._original or getattr(self, "_confirm_close", False):
            return False
        self._confirm_close = True  # type: ignore[attr-defined]
        self._set_status(word(question), _WARN)
        return True

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        # New edits invalidate the "press Esc again" ack — without this, the
        # sequence (dirty → Esc warns → edit more → Esc) closes immediately
        # because _confirm_close is still True, discarding the NEW edits
        # without a second confirmation (audit finding).
        if getattr(self, "_confirm_close", False):
            self._confirm_close = False
            self._set_status("Ready")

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
            self._set_status(f"Error: {exc}", _BAD)
            self._write_output(f"Run failed: {exc}", _BAD)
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

    # Both show *message* as it is written: a line of code, a command or an
    # error may hold square brackets, which were read as markup and vanished.
    def _set_status(self, message: str, style: str = "") -> None:
        try:
            self.query_one("#editor-status", Static).update(Content.styled(message, style))
        except Exception:
            logger.debug("status widget missing")

    def _write_output(self, message: str, style: str = "") -> None:
        try:
            self.query_one("#editor-output", RichLog).write(Text(message, style) if style else message)
        except Exception:
            logger.debug("output log missing")

    def _show_run_result(self, result: dict, title: str = "output") -> None:
        ok = result.get("ok")
        output = result.get("output", "")
        error = result.get("error")
        if ok:
            self._set_status(f"{title}: ok", _GOOD)
            self._write_output(title, _TITLE)
            self._write_output(output or "(no output)")
        else:
            self._set_status(f"{title}: {error}", _BAD)
            self._write_output(f"{title} failed", _BAD)
            self._write_output(error or output or "(no output)")
