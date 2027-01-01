"""Ephemeral authority for documents received by a transport in this turn.

A checkpoint has only a nonce. Replaying it cannot reconstruct an approval.
A tool receives a private copy of the verified bytes, never a folder grant.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.spaces.scope import bound_asker, space_of_state, spaces_enforced

# Explicit capability boundaries. A new tool argument must be reviewed
# before it can inherit a file approval, even if its schema accepts it.
_INPUTS = {
    "read_document": {"path", "page", "page_start", "page_end", "block", "offset", "max_chars"},
    "ocr_document": {"path", "lang", "pages", "language"},
    "pdf_info": {"file_path"},
    "pdf_optimize": {"file_path", "dpi", "margin_mm", "output_name"},
    "pdf_split": {"file_path", "start_page", "end_page", "output_name"},
    "pdf_fill_form": {"file_path", "fields", "output_name"},
    "pdf_redact": {"file_path", "terms", "output_name"},
    "convert_document": {"file_path", "target_format", "output_name", "keep_source_style"},
}
DOCUMENTS = frozenset(_INPUTS)
_GENERATORS = frozenset({"generate_pdf", "generate_docx", "generate_xlsx", "generate_pptx", "generate_markdown_doc"})
_LOCK = threading.RLock()


@dataclass
class Source:
    name: str
    digest: str
    approved: bool = False
    plain: bool = False


@dataclass
class Task:
    nonce: str
    person: str
    space: str
    platform: str
    target: str
    goal: str
    files: dict[str, Source]
    expires: float
    uid: str = ""
    outputs: dict[str, Source] = field(default_factory=dict)
    approvers: frozenset[str] | None = None


@dataclass
class Step:
    thread: str
    task: Task
    source: Source
    path: str
    send: bool

    def note(self) -> dict[str, str]:
        return {"code": "file_task", "file": self.source.name, "goal": self.task.goal}


_tasks: dict[str, Task] = {}
_current: ContextVar[tuple[Step, Path] | None] = ContextVar("document_step", default=None)


def receive(state: dict, received: list, goal: str, sender: str) -> None:
    """Transport only. The caller has just saved these bytes itself."""
    from kazma_core.agent.attached_text import file_label
    from kazma_core.security.approval_args import redact_text

    thread = state.get("thread_id")
    gw = state.get("_gateway") or {}
    person = bound_asker() or ""
    if not thread or not received or not gw or not sender or (spaces_enforced() and not person):
        return
    nonce = hashlib.sha256(secrets.token_bytes(32) + sender.encode("utf-8")).hexdigest()
    files = {
        i[0]: Source(redact_text(file_label(i[1])), i[2], plain=bool(i[3]) if len(i) > 3 else False)
        for i in received
    }
    task = Task(nonce, person, space_of_state(state), gw.get("platform"), gw.get("delivery_target"),
                redact_text(file_label(goal[:240])) if goal else "", files, time.monotonic() + 600)
    with _LOCK:
        for key in list(_tasks):
            if _tasks[key].expires <= time.monotonic():
                del _tasks[key]
        if len(_tasks) >= 512:
            del _tasks[next(iter(_tasks))]
        _tasks[thread] = task
        gw["file_task"] = nonce


def opened(thread: str, state: dict) -> None:
    with _LOCK:
        task = _tasks.get(thread)
        if task is None:
            return
        if task.uid or task.nonce != (state.get("_gateway") or {}).get("file_task"):
            del _tasks[thread]
        else:
            task.uid = state.get("turn_uid") or ""


def bind_driver(thread: str, nonce: str) -> None:
    """The single-user driver can first bind its account inside the turn budget."""
    if not nonce or spaces_enforced():
        return
    with _LOCK:
        task = _tasks.get(thread)
        if task and task.nonce == nonce and not task.person:
            task.person = bound_asker() or ""


def finish(thread: str, nonce: str) -> None:
    with _LOCK:
        task = _tasks.get(thread)
        if task and task.nonce == nonce:
            del _tasks[thread]


def revoke(thread: str) -> None:
    """A new instruction or stop ends the current file decision immediately."""
    with _LOCK:
        _tasks.pop(thread, None)


def active(thread: str) -> str:
    with _LOCK:
        task = _tasks.get(thread)
        return task.nonce if task else ""


def _live(task: Task, thread: str) -> bool:
    from kazma_core.safety.hitl import get_current_thread_id
    from kazma_core.tools.send_message import get_current_delivery_target, get_current_platform

    return (_tasks.get(thread) is task and time.monotonic() < task.expires
            and thread == get_current_thread_id() and task.person == (bound_asker() or "")
            and task.platform == get_current_platform()
            and (task.platform == "web" or bool(task.target and task.target == get_current_delivery_target())))


def received_here(raw: str) -> bool:
    """Preflight only. Never authorizes execution or reads through the path."""
    from kazma_core.safety.hitl import get_current_thread_id

    thread = get_current_thread_id() or ""
    with _LOCK:
        task = _tasks.get(thread)
        return bool(task and raw in task.files and _live(task, thread))


def _plain_turn(state: dict | None = None) -> Task | None:
    from kazma_core.safety.hitl import get_current_thread_id

    thread = (state.get("thread_id") if state else None) or get_current_thread_id() or ""
    if not thread:
        return None
    with _LOCK:
        task = _tasks.get(thread)
        if task is None or not task.files or not all(s.plain for s in task.files.values()):
            return None
        if state is not None:
            if (state.get("_gateway") or {}).get("file_task") != task.nonce:
                return None
            if not task.uid or state.get("turn_uid") != task.uid or space_of_state(state) != task.space:
                return None
        return task if _live(task, thread) else None


def _is_task_plain(att: Any, files: dict[str, Source], names: set[str]) -> bool:
    if not isinstance(att, dict) or att.get("kind") == "image":
        return False
    path = str(att.get("path") or "")
    name = str(att.get("filename") or att.get("name") or "")
    if path in files:
        return True
    return bool(name and name in names and path in ("", name))


def rebuilds(state: dict, *, user_text: str = "") -> bool:
    """True when a generated document could replace a non-plain attachment."""
    from kazma_core.agent.turn_input import extract_active_attachments

    gw = state.get("_gateway") or {}
    found = list(state.get("active_attachments") or ())
    found.extend(extract_active_attachments(state.get("messages"), user_text=user_text))
    if not gw.get("file_task") and not found:
        return False
    task = _plain_turn(state) if gw.get("file_task") else None
    if task is None:
        return True
    names = {s.name for s in task.files.values()}
    return any(not _is_task_plain(att, task.files, names) for att in found)


def outside(name: str, state: dict | None = None) -> bool:
    """A received-file task never authorizes unrelated reads or effects."""
    from kazma_core.safety.outside_text_fetch import FETCH_URL_FIELDS
    from kazma_core.safety.side_effects import is_plain_read, writes_only_working_state

    if name in _GENERATORS and _plain_turn(state) is not None:
        return False
    return (name in DOCUMENTS or name in FETCH_URL_FIELDS
            or name.startswith(("file_", "mcp__", "browser_", "document_", "pdf_", "web_"))
            or name in {"ocr_document", "parse_document", "vision_analyze"}
            or not (is_plain_read(name) or writes_only_working_state(name)))


def _in_scope(name: str, args: dict) -> bool:
    from pathlib import PureWindowsPath

    if set(args) - _INPUTS[name]:
        return False
    output = args.get("output_name", "")
    return isinstance(output, str) and (not output or (
        output == PureWindowsPath(output).name and ":" not in output and output.strip(" .") != ""
    ))


def match(state: dict, pending: list) -> dict[int, Step]:
    """Key by object identity. Duplicate model call ids cannot share authority."""
    from kazma_core.spaces.approvals import approvers_now

    thread = state.get("thread_id")
    with _LOCK:
        task = _tasks.get(thread)
    if task is None or (state.get("_gateway") or {}).get("file_task") != task.nonce:
        return {}
    if not task.uid or state.get("turn_uid") != task.uid or space_of_state(state) != task.space:
        return {}
    approvers = approvers_now()
    with _LOCK:
        if not _live(task, thread) or approvers == frozenset():
            return {}
        if task.approvers != approvers:
            for source in task.files.values():
                source.approved = False
            task.outputs.clear()
            task.approvers = approvers
        found = {}
        for tc in pending:
            name = tc["name"]
            args = tc.get("arguments") or {}
            if not isinstance(args, dict):
                continue
            send = name == "send_file"
            if send:
                if args.get("caption") or set(args) - {"file_path", "caption"}:
                    continue
            elif name not in DOCUMENTS or not _in_scope(name, args):
                continue
            path = args.get("path" if name in {"read_document", "ocr_document"} else "file_path")
            source = (task.outputs if send else task.files).get(path) if isinstance(path, str) else None
            if source:
                found[id(tc)] = Step(thread, task, source, path, send)
        return found


def _verify(step: Step, folder: str, approved: bool) -> Path:
    from kazma_core.store_registry import is_kazma_store

    path = Path(step.path)
    if not path.is_absolute() or path.resolve() != path or is_kazma_store(path):
        raise RefusedBeforeEffect("Document location changed. Ask for a new attachment.")
    with path.open("rb") as stream:
        data = stream.read(50 * 1024 * 1024 + 1)
    if len(data) > 50 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != step.source.digest:
        raise RefusedBeforeEffect("Document changed. Ask for a new attachment.")
    copy = Path(folder) / path.name
    copy.write_bytes(data)
    with _LOCK:
        if not _live(step.task, step.thread) or not (step.source.approved or approved):
            raise RefusedBeforeEffect("Document approval expired. Ask for a new attachment.")
        step.source.approved = True
    return copy


@asynccontextmanager
async def scope(step: Step | None, approved: bool):
    if step is None:
        yield
        return
    folder = await asyncio.to_thread(tempfile.TemporaryDirectory)
    try:
        try:
            copy = await asyncio.to_thread(_verify, step, folder.name, approved)
        except OSError as exc:
            raise RefusedBeforeEffect("Document unavailable. Ask for a new attachment.") from exc
        token = _current.set((step, copy))
        try:
            yield
        finally:
            _current.reset(token)
    finally:
        await asyncio.to_thread(folder.cleanup)


def input_path(path: str, *, send: bool = False) -> Path | None:
    current = _current.get()
    if current is None:
        return None
    step, copy = current
    with _LOCK:
        if path != step.path or send != step.send or not _live(step.task, step.thread):
            raise RefusedBeforeEffect("This file is outside the approved task.")
    return copy


async def produced(artifact: Any, directory: Path) -> None:
    if _current.get():
        await asyncio.to_thread(_record, artifact, directory)


def _record(artifact: Any, directory: Path) -> None:
    current = _current.get()
    if not current or not artifact or not artifact.export_path:
        return
    step, _ = current
    path = Path(artifact.export_path)
    if step.send or path.resolve() != path or path.parent != directory.resolve():
        return
    with _LOCK:
        if _live(step.task, step.thread):
            step.task.outputs[str(path)] = Source(path.name, artifact.manifest.output_sha256, approved=True)
