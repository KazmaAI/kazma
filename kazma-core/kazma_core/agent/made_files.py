"""The files a turn's tools made for the person, and their way into the chat.

The tool notes the file, the tool worker keeps the note in the call's result, and the turn's last step
puts the files the answer names, and the turn's one finished document or picture, into its chat. No card
is asked: only the turn's own files go, unchanged, to the person who asked, in their own private chat.
A project's files stay in its folder. Elsewhere, and for any other file, ``send_file`` asks.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import re
from collections import deque
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx

from kazma_core import language_lock
from kazma_core.agent.turn_input import is_tool_allowed_under_constraints
from kazma_core.chat_files import load_shared, share_file
from kazma_core.db.pg_helpers import store_errors
from kazma_core.spaces import chat_apps, identity
from kazma_core.spaces.scope import OWNER_SPACE_ID, bound_asker, space_of_state, spaces_enforced
from kazma_core.store_registry import holds_a_secret, is_kazma_store

logger = logging.getLogger(__name__)

_MOST_WRITTEN = 3  # A turn that writes more files writes a project: none of them goes into the chat.
_notes: ContextVar[list[dict[str, str]] | None] = ContextVar("made_files_of_this_call", default=None)
_direct: deque[str] = deque(maxlen=10_000)  # Chats a direct message came from: Discord's address does not say it.


def start_notes() -> list[dict[str, str]]:
    """The list that takes the notes of the tool call starting now."""
    _notes.set(notes := [])
    return notes


def _may_leave(path: Path) -> bool:
    return (path.resolve() == path and path.is_file() and not is_kazma_store(path, write=True)
            and not holds_a_secret(path.name))


def note_made(path: Any, how: str = "written") -> None:
    """The running call made *path*: ``finished`` (a document or picture for the
    person), ``written`` (another new file), ``edited`` or ``sent``. Blocking."""
    try:
        if (notes := _notes.get()) is not None and path and _may_leave(real := Path(path).resolve()):
            with real.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            notes.append({"path": str(real), "sha256": digest, "how": how})
    except OSError as exc:
        logger.warning("[made-files] a made file could not be noted (%s)", type(exc).__name__)


def note_chat(target: str, platform: str, meta: dict[str, Any]) -> None:
    """Remember *target* when its message's *meta* says it is a direct chat."""
    if target not in _direct and chat_apps.is_direct_chat(platform, meta):
        _direct.append(target)


def _chat(state: Any) -> tuple[str, str] | None:
    """Platform and address of the turn's chat if it is the asker's own, private one. Blocking."""
    if not is_tool_allowed_under_constraints("send_file", state.get("hard_constraints")):
        return None
    gateway, thread = state.get("_gateway") or {}, str(state.get("thread_id") or "")
    platform, target = str(gateway.get("platform") or ""), str(gateway.get("delivery_target") or "")
    space = space_of_state(state) if spaces_enforced() else OWNER_SPACE_ID
    try:
        if platform == "web":
            own = space == OWNER_SPACE_ID or (identity.read_registry()["spaces"].get(space) or {}).get("personal_of")
            return (platform, thread) if thread and own else None
        name, _, chat = target.partition(":")
        meta = {"chat_type": "private" if chat.isdigit() else "group", "channel_id": chat,
                "guild_id": "" if target in _direct else "unknown"}
        if (name == platform and platform in ("telegram", "discord", "slack", "whatsapp")
                and chat_apps.is_direct_chat(platform, meta)
                and (not spaces_enforced() or chat_apps.chat_is_the_askers(
                    space, bound_asker() or "", platform, target, thread))):
            return platform, target
    except (*store_errors(), LookupError) as exc:
        logger.warning("[made-files] whose chat this is cannot be read (%s); its files stay", type(exc).__name__)
    return None


def written(state: Any) -> int:
    """How many files the turn's finished steps wrote: ``tool_results`` holds the latest calls only."""
    held = state.get("turn_wrote") or {}
    return held["files"] if held and held["turn"] == state.get("turn_uid") else 0


def result_line(state: Any, notes: list[dict[str, str]], content: str, step: int) -> str:
    """Tells the model that its new file needs no ``send_file`` card (*step*: files this step wrote). Blocking."""
    how, few = notes[-1]["how"], written(state) + step <= _MOST_WRITTEN
    if not (how == "finished" or (how == "written" and few)) or "/api/chat/files/" in content or not _chat(state):
        return ""
    return "\nThis file goes into the chat with your answer when the answer names it: no send_file needed."


def _made_this_turn(state: Any) -> dict[str, dict[str, Any]]:
    """The files this turn's tools made, by path, as last written."""
    uid, files = str(state.get("turn_uid") or ""), {}
    for call, result in (state.get("tool_results") or {}).items():
        for note in result.get("made_files") or [] if isinstance(result, dict) and uid else []:
            known = files.get(note["path"]) or {}
            if note.get("turn") == uid and (known or note["how"] in ("finished", "written")):
                files[note["path"]] = {**note, "call": call,
                                       "finished": note["how"] == "finished" or known.get("finished")}
    return files


def _named(said: str, path: str, only_one: bool) -> bool:
    """By its path from any folder above it, or its name alone if *only_one* has it."""
    parts = path.replace("\\", "/").casefold().split("/")
    ways = [re.escape("/".join(parts[at:])) for at in range(len(parts) - (not only_one))]
    return any(re.search(rf"(?<![a-z0-9_./-])(?:\./)?{way}(?![a-z0-9_-]|\.\w)", text.replace("\\", "/").casefold())
               for text in (said, re.sub(r"\\([_.*~-])", r"\1", said)) for way in ways)  # Or Markdown's ny\_2027.png.


def _wanted(said: str, files: dict[str, dict[str, Any]], few: bool) -> list[dict[str, Any]]:
    """The files the answer names (written ones if *few*) and the turn's one finished one, once each. Blocking."""
    names = [Path(path).name.casefold() for path in files]
    named = [f for path, f in files.items() if _named(said, path, names.count(Path(path).name.casefold()) == 1)]
    finished = [f for f in files.values() if f["finished"]]
    if len(finished) == 1 and finished[0] not in named:
        named += finished
    links = [load_shared(link) for link in re.findall(r"/api/chat/files/(\w+)", said)]
    try:
        there = {hashlib.sha256(link[1].read_bytes()).hexdigest() for link in links if link}
    except OSError:
        return []  # The chat is being removed.
    return [f for f in named if (f["finished"] or few) and f["how"] != "sent" and f["sha256"] not in there
            and Path(f["path"]).exists()]


async def _put(platform: str, target: str, file: dict[str, Any]) -> str:
    """Put one unchanged file into the chat: its Markdown, or the send's outcome."""
    from kazma_core.tools.send_message import send_message

    path, limit, sending = Path(file["path"]), (10 if platform == "discord" else 50) << 20, False

    def as_made() -> bytes | None:
        data = path.read_bytes() if _may_leave(path) and path.stat().st_size <= limit else b""
        return data if data and hashlib.sha256(data).hexdigest() == file["sha256"] else None

    try:
        if (data := await asyncio.to_thread(as_made)) is None:
            return "not_sent"
        if platform == "web":
            return (await asyncio.to_thread(share_file, path, thread_id=target)).markdown()
        shown = data.startswith((b"\x89PNG", b"\xff\xd8\xff")) and len(data) <= 5 << 20
        sending = True
        return (await send_message(target, f"📎 {path.name}", backend=platform, attachments=[{
            "kind": "image" if shown else "file", "filename": path.name, "data": data,
            "mime": mimetypes.guess_type(path.name)[0] or "application/octet-stream"}])).outcome
    except (*store_errors(), LookupError, httpx.HTTPError) as exc:
        logger.warning("[made-files] a made file was not put into the %s chat (%s)", platform, type(exc).__name__)
        return "unknown" if sending else "not_sent"


async def add_made_files(messages: list[dict[str, Any]], state: Any, said: str) -> tuple[list[dict[str, Any]], dict]:
    """Put the turn's files into its chat with the answer (*said*: the model's words): messages, state's change."""
    wanted = await asyncio.to_thread(_wanted, said, _made_this_turn(state), written(state) <= _MOST_WRITTEN)
    chat = await asyncio.to_thread(_chat, state) if wanted else None
    text = str(messages[-1].get("content") or "")
    bare = state.get("turn_failed") or text.strip()[:1] + text.strip()[-1:] in ("{}", "[]")
    if not chat or (bare and chat[0] == "web"):  # No link is added to an error or a JSON answer.
        return messages, {}
    results, lines = dict(state["tool_results"]), []
    for count, file in enumerate(wanted):
        outcome, name = await _put(*chat, file) if count < 10 else "not_sent", f"`{Path(file['path']).name}`"
        if outcome == "not_sent":
            lines.append(language_lock.in_their_language(text, f"⚠️ Not sent to this chat: {name}.",
                                           f"⚠️ لم يُرسل إلى هذه المحادثة: {name}."))
        elif chat[0] == "web":
            lines.append(outcome)
        else:  # Sent, or perhaps sent: never a second time.
            made, note = results[file["call"]], {key: file[key] for key in ("path", "sha256", "turn")}
            results[file["call"]] = {**made, "made_files": [*made["made_files"], {**note, "how": "sent"}]}
        if outcome in ("partial", "unknown"):
            lines.append(language_lock.in_their_language(
                text, f"⚠️ I could not confirm that this arrived: {name}. Check the chat before asking again.",
                f"⚠️ لم أتمكن من تأكيد الوصول: {name}. تحقّق من المحادثة قبل أن تطلب مرة أخرى."))
    final = {**messages[-1], "content": "\n\n".join([text.rstrip(), *lines])} if lines else messages[-1]
    return [*messages[:-1], final], {"tool_results": results}
