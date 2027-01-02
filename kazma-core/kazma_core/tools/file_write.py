"""File write tool — Write content to files within the agent workspace.

Safety: writes are restricted to the agent workspace by default.
Parent directories are created automatically. Overwrites existing files.

Usage:
    from kazma_core.tools.file_write import file_write
    result = await file_write("/path/to/file.py", "content here")
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

from kazma_core.workspace.binding import (
    allow_absolute_paths as _allow_absolute_paths,
    configure_workspace,
    resolve_active_root,
)
from kazma_core.tools.text_newlines import (
    encoding_refusal, existing_newline, in_newline_style, save_refusal, text_codec, write_new_text,
)
from kazma_core.workspace.path_policy import check_path_access, denied_message, resolve_and_check
from kazma_core.agent.made_files import note_before, note_made
from kazma_core.agent.tool_refusal import RefusedBeforeEffect, effect_unknown

__all__ = ["configure_workspace", "file_write", "still_wanted"]

#: Asked in the instant before the file is written, so after any wait for an
#: approval: False leaves it as it is (``IdeService.write_file``).
still_wanted: ContextVar[Callable[[], bool] | None] = ContextVar("kazma_file_write_still_wanted", default=None)


_MAX_BYTES = 8 * 1024 * 1024
approved_write: ContextVar[tuple[str, str] | None] = ContextVar("approved_write", default=None)
editor_receipt: ContextVar[dict[str, str] | None] = ContextVar("editor_receipt", default=None)
new_document: ContextVar[str | None] = ContextVar("new_document", default=None)
NAME_TAKEN = "Error: Document name already in use."


def file_mark(path: str) -> str | None:
    """Only ordinary, readable workspace files and absent destinations."""
    from kazma_core.workspace.binding import resolve_tool_path

    if not isinstance(path, str) or not path.strip():
        return None
    try:
        root = resolve_active_root()
        target = resolve_tool_path(path, root=root)
        if not target.is_relative_to(root) or not check_path_access(target, "read").allowed:
            return None
        try:
            info = target.stat()
        except FileNotFoundError:
            return "gone"
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            return None
        with target.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        return hashlib.sha256(raw).hexdigest() if len(raw) <= _MAX_BYTES else None
    except (OSError, ValueError, RuntimeError, RefusedBeforeEffect):
        return None


def _get_workspace() -> Path:
    """Get the configured workspace root (delegates to workspace binding SoT).

    Precedence — see ``kazma_core.workspace.binding.resolve_active_root``:

      1. Per-task ``workspace_scope``
      2. Active WorkspaceStore row
      3. Process pin (``configure_workspace``)
      4. ``KAZMA_WORKSPACE`` env
      5. Default sandbox under project ``data_dir()/workspace``
    """
    return resolve_active_root()


class _AllowAbsoluteProxy:
    """Bool-like proxy so ``if not _ALLOW_ABSOLUTE`` stays correct after pin changes.

    Prefer :func:`kazma_core.workspace.binding.allow_absolute_paths` for new code.
    """

    def __bool__(self) -> bool:
        return _allow_absolute_paths()

    def __eq__(self, other: object) -> bool:
        return bool(self) == other

    def __repr__(self) -> str:
        return f"_ALLOW_ABSOLUTE({bool(self)!r})"


_ALLOW_ABSOLUTE = _AllowAbsoluteProxy()


def _is_within_workspace(target: Path, workspace: Path) -> bool:
    """Check if target path is within the workspace directory."""
    try:
        target.resolve().relative_to(workspace)
        return True
    except ValueError:
        return False


def _friendly_error(exc: Exception, path: str) -> str:
    """Map filesystem exceptions to user-friendly messages."""
    if isinstance(exc, PermissionError):
        return f"Error: Permission denied: {path}"
    if isinstance(exc, IsADirectoryError):
        return f"Error: Path is a directory: {path}"
    if isinstance(exc, OSError):
        return f"Error: Could not write to {path} — {exc}"
    return f"Error: Write failed for {path} — {exc}"


async def file_write(path: str, content: str, *, encoding: str = "utf-8") -> str:
    """Write content to a file.

    Args:
        path:    Destination file path.
        content: Text content to write.

    Returns:
        Success message with line/byte counts, or a friendly error.
    """
    if not path or not path.strip():
        raise RefusedBeforeEffect("Error: No path provided.")
    if not isinstance(content, str):
        raise RefusedBeforeEffect("Error: content must be text; nothing was written.")

    # ── Safety check (workspace + path grants + allow_absolute) ───
    # Store reads: resolved and checked in a worker thread.
    p, access = await resolve_and_check(path, "write")
    if not access.allowed:
        # The refusal names the grants: settings reads (audit 2026-10-26 AUD-111).
        raise RefusedBeforeEffect(await asyncio.to_thread(denied_message, path, "write", result=access))

    if why := encoding_refusal(encoding, content):
        raise RefusedBeforeEffect(why)
    encoding = text_codec(encoding)
    encoded_bytes = content.encode(encoding)
    byte_count = len(encoded_bytes)
    if byte_count > _MAX_BYTES:
        raise RefusedBeforeEffect(f"Error: Content exceeds maximum write limit of 8 MB (received {byte_count} bytes).")
    from kazma_core.tools.turn_writes import earlier_copy, note_written

    # The same content again under another name in one turn (plan D4).
    earlier = earlier_copy("file", encoded_bytes, str(p))
    if earlier:
        raise RefusedBeforeEffect(
            f"Error: this exact content was already written in this turn, to {earlier}; "
            f"{path} was not written. Use {earlier}, or write the content that differs.")

    def _write_sync() -> None:
        if (approved := approved_write.get()) and file_mark(str(p)) != approved[0]:
            from kazma_core.safety.card_notes import NOTE_TEXT

            words = NOTE_TEXT["file_write_changed"]
            raise RefusedBeforeEffect(words.get(approved[1], words["ar"] + "\n" + words["en"]))
        if (wanted := still_wanted.get()) and not wanted():
            raise RefusedBeforeEffect(f"Error: {path} changed while this waited, so it was not written.")
        p.parent.mkdir(parents=True, exist_ok=True)
        if new_document.get() == path:
            try:
                p.open("x").close()  # the name is ours from here on
            except FileExistsError as exc:
                raise RefusedBeforeEffect(NAME_TAKEN) from exc
            try:
                write_new_text(p, content, encoding)
            except OSError:
                p.unlink(missing_ok=True)
                raise
            note_made(p, "written")
            return
        # TOCTOU guard part 1 (audit L-33): ``p`` was already ``resolve()``d
        # above, so any symlink present NOW was swapped in after the access
        # check — writing would follow it outside the vetted target.
        if p.is_symlink():
            raise PermissionError(
                "destination became a symlink after the access check — refusing to write"
            )
        if "\ufffd" in content and (reason := save_refusal(p, path)):
            raise RefusedBeforeEffect(reason)
        # Overwriting keeps the file's own line endings (text mode turned an
        # LF file into CRLF on Windows); a new file takes the platform's.
        how = note_before(p)
        nl = existing_newline(p, encoding)
        if nl is None:
            write_new_text(p, content, encoding)
        else:
            rendered = in_newline_style(content, nl)
            p.write_text(rendered, encoding=encoding, newline="")
        if (receipt := editor_receipt.get()) is not None:
            if nl is None:  # write_new_text translates bare LF only for text without CRLF
                rendered = content if "\r\n" in content else content.replace("\n", os.linesep)
            receipt["mark"] = hashlib.sha256(rendered.encode(encoding)).hexdigest()
        note_made(p, how)

    try:
        await asyncio.to_thread(_write_sync)
        # TOCTOU guard part 2: re-run the access policy against the resolved
        # destination; if it escaped (race won between lstat and open),
        # remove the written file and fail loudly.
        try:
            post = await asyncio.to_thread(lambda: check_path_access(p.resolve(), "write"))
        except Exception:
            post = None
        if post is not None and not post.allowed:
            try:
                await asyncio.to_thread(p.unlink)
            except Exception:
                pass
            return effect_unknown("Error: destination changed between access check and write "
                f"(symlink swap?) — {path}")
    except PermissionError:
        return _friendly_error(PermissionError(), path)
    except IsADirectoryError:
        return _friendly_error(IsADirectoryError(), path)
    except OSError as exc:
        return _friendly_error(exc, path)

    note_written("file", encoded_bytes, str(p))
    line_count = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    try:
        from kazma_core.code_index.indexer import notify_file_changed

        # Re-indexes the file (settings, the workspace, SQLite): off the loop.
        await asyncio.to_thread(notify_file_changed, p)
    except Exception:
        pass
    return f"Wrote {line_count} lines, {byte_count} bytes to {path}"
