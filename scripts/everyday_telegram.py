"""Telegram, played by this machine, for ``scripts/everyday_test.py``.

Kazma's real Telegram part runs unchanged; its requests for
``https://api.telegram.org`` come here (``bench_spend_proxy.SpendProxy.child_env``).

It answers the calls Kazma makes and refuses what Telegram refuses, in its words:
a wrong token, an unknown chat, a text that is empty or too long, broken HTML or
Markdown (MarkdownV2 is taken unchecked), a button over 64 bytes, a file too large,
an edit that changes nothing, a second collector, a call it does not know (``unknown``).
"""

from __future__ import annotations

import contextlib
import email.parser
import email.policy
import html
import http.server
import io
import itertools
import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from PIL import Image

ORIGIN = "https://api.telegram.org"
TOKEN = "700700:everyday-stand-in"  # noqa: S105 - this stand-in's own name, no key
#: Telegram's own limits: characters of a text and of a file's caption, a
#: button's bytes, a file's bytes by the field Kazma sends it in, a download's.
TEXT_MAX, CAPTION_MAX, BUTTON_MAX = 4096, 1024, 64
FILE_MAX = {"photo": 10 << 20, "document": 50 << 20, "video": 50 << 20, "audio": 50 << 20, "voice": 50 << 20}
DOWNLOAD_MAX = 20 << 20
_FILE_CALLS = {f"send{field.title()}": field for field in FILE_MAX}
_ALWAYS = {"deleteWebhook": True,
           "getMe": {"id": 700700, "is_bot": True, "first_name": "Kazma", "username": "everyday_stand_in_bot"}}
_HTML = re.compile(r"<(b|i|u|s|a|code|pre|strong|em|ins|del|tg-spoiler|blockquote)(?: [^<>]*)?>([^<]*)</\1>")
_MARKDOWN = re.compile(r"\\([_*`\[])|```(.*?)```|`([^`]*)`|\*([^*]*)\*|_([^_]*)_|\[([^\]]*)\](?:\([^)]*\))?|([_*`\[])", re.S)


class Refused(Exception):
    """An answer of ``ok: false``: its status and Telegram's words."""

    def __init__(self, words: str, status: int = 400) -> None:
        super().__init__(words)
        self.status, self.words = status, f"Bad Request: {words}" if status == 400 else words


def _read(value: Any) -> dict[str, Any]:
    """A JSON argument, sent as an object or as its text."""
    return json.loads(value) if isinstance(value, str) and value else value or {}


def _plain(found: re.Match[str]) -> str:
    if found[7]:
        raise Refused(f"can't parse entities: Can't find end of the entity starting at offset {found.start()}")
    return found[found.lastindex or 0]


def shown_text(text: Any, parse_mode: Any, limit: int) -> str:
    """*text* as the person sees it, or Telegram's refusal of it."""
    text, mode = str(text or ""), str(parse_mode or "").lower()
    if mode == "html":
        while (inner := _HTML.sub(r"\2", text)) != text:
            text = inner
        if "<" in text:
            raise Refused(f"can't parse entities: Unsupported or unclosed tag at offset {text.index('<')}")
        text = html.unescape(text)
    elif mode == "markdown":
        text = _MARKDOWN.sub(_plain, text)
    elif mode == "markdownv2":
        text = re.sub(r"\\(.)", r"\1", text)
    elif mode:
        raise Refused("unsupported parse_mode")
    if len(text.encode("utf-16-le", "surrogatepass")) // 2 > limit:
        raise Refused("message is too long" if limit == TEXT_MAX else "message caption is too long")
    if limit == TEXT_MAX and not text.strip():
        raise Refused("message text is empty")
    return text


def _buttons(markup: Any) -> list[dict[str, str]]:
    out = [button for row in _read(markup).get("inline_keyboard") or [] for button in row]
    if any("url" not in b and not 1 <= len(str(b.get("callback_data") or "").encode()) <= BUTTON_MAX for b in out):
        raise Refused("BUTTON_DATA_INVALID")
    return out


def _check_file(field: str, data: bytes) -> None:
    if len(data) > FILE_MAX[field]:
        raise Refused("Request Entity Too Large", 413)
    if not data:
        raise Refused("file must be non-empty")
    if field != "photo":
        return
    try:
        wide, high = Image.open(io.BytesIO(data)).size
    except OSError as exc:
        raise Refused("IMAGE_PROCESS_FAILED") from exc
    if wide + high > 10_000 or not 1 / 20 <= wide / high <= 20:
        raise Refused("PHOTO_INVALID_DIMENSIONS")


def _place(chat: int, number: int, key: str = "result", **more: Any) -> dict[str, Any]:
    """Message *number* of *chat* under *key*, and the person who writes there."""
    person = {"id": chat, "is_bot": False, "first_name": "Test"}
    return {"from": person, key: {"message_id": number, "chat": {"id": chat, "type": "private"}, "from": person, **more}}


class Telegram:
    """The stand-in, on a free port of this machine while open."""

    def __init__(self, chats: set[int]) -> None:
        self.chats = set(chats)
        #: What Kazma did: ``kind`` is text, a file's field, edit, typing, reaction or answer (to a press).
        self.events: list[dict[str, Any]] = []
        self.messages: dict[int, dict[str, Any]] = {}  # each as it stands now
        self.unknown: list[str] = []
        self._updates: list[dict[str, Any]] = []
        self._files: dict[str, tuple[str, bytes]] = {}
        self._menus: dict[tuple[str, str], Any] = {}
        self._presses: set[str] = set()
        self._collecting, self._numbers, self._changed = False, itertools.count(101), threading.Condition()
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802 - the base's name
                stand_in._answer(self)

            do_POST = do_GET  # noqa: N815

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.address = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Telegram:
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _arrives(self, update: dict[str, Any]) -> None:
        self._updates.append({"update_id": 500_000_000 + next(self._numbers), **update})
        self._changed.notify_all()

    def say(self, chat: int, text: str, file: tuple[str, str, bytes] | None = None) -> int:
        """The person in *chat* writes, with a file (name, type, bytes; a JPEG as a photo): the message's number."""
        with self._changed:
            number = next(self._numbers)
            message = {"date": int(time.time()), "caption" if file else "text": text}
            if file:
                name, mime, data = file
                held = {"file_id": f"file-{number}", "file_unique_id": f"u{number}", "file_size": len(data)}
                self._files[held["file_id"]] = (name, data)
                message.update({"photo": [{**held, "width": 1280, "height": 960}]} if mime == "image/jpeg" else
                               {"document": {**held, "file_name": name, "mime_type": mime}})
            self.messages[number] = {"chat": chat, "mine": False, "text": text, "buttons": []}
            self._arrives(_place(chat, number, "message", **message))
            return number

    def press(self, number: int, data: str) -> None:
        """The person presses the button that carries *data* under message *number*."""
        with self._changed:
            chat, buttons = self.messages[number]["chat"], self.messages[number]["buttons"]
            if data not in [b.get("callback_data") for b in buttons]:
                raise ValueError("no such button under this message")
            self._presses.add(press := f"press-{next(self._numbers)}")
            self._arrives({"callback_query": {"id": press, "data": data, **_place(chat, number, "message")}})

    def wait(self, check: Callable[[], Any], timeout: float) -> Any:
        """What *check* gives once it holds, asked whenever something happens here, or at *timeout*."""
        with self._changed:
            self._changed.wait_for(check, timeout)
            return check()

    def _answer(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        raw = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        url, status = urlsplit(handler.path), 200
        try:
            found = re.fullmatch(r"/(file/)?bot([^/]+)/(.+)", unquote(url.path))
            if not found or found[2] != TOKEN:
                raise Refused("Unauthorized", 401)
            if found[1]:
                body = self._files.get(found[3].split("/", 1)[0], ("", b""))[1]
            else:
                args, files = _arguments(url.query, handler.headers.get("Content-Type") or "", raw)
                body = json.dumps({"ok": True, "result": self.call(found[3], args, files)}).encode()
        except Refused as exc:
            status = exc.status
            body = json.dumps({"ok": False, "error_code": status, "description": exc.words}).encode()
        with contextlib.suppress(OSError):  # Kazma was stopped
            handler.send_response(status)
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

    def call(self, method: str, args: dict[str, Any], files: dict[str, tuple[str, bytes]]) -> Any:
        """One call of Kazma's; its result, or :class:`Refused`."""
        with self._changed:
            if method == "getUpdates":
                return self._collect(int(args.get("offset") or 0), float(args.get("timeout") or 0))
            if method in _ALWAYS:
                return _ALWAYS[method]
            if method in ("setMyCommands", "getMyCommands"):
                place = (json.dumps(_read(args.get("scope"))), args.get("language_code") or "")
                self._menus[place] = args.get("commands", self._menus.get(place, []))
                return True if method == "setMyCommands" else self._menus[place]
            if method == "getFile":
                name, data = self._files.get(str(args.get("file_id")), ("", b""))
                if not name or len(data) > DOWNLOAD_MAX:
                    raise Refused("file is too big" if name else "invalid file_id")
                return {"file_id": args["file_id"], "file_size": len(data), "file_path": f"{args['file_id']}/{name}"}
            if method == "answerCallbackQuery":
                if args.get("callback_query_id") not in self._presses:
                    raise Refused("query is too old and response timeout expired or query ID is invalid")
                self._presses.discard(args["callback_query_id"])
                return self._happened("answer", 0, text=str(args.get("text") or ""))
            if method == "sendChatAction":
                return self._happened("typing", self._chat(args))
            if method == "sendMessage":
                return self._sent(args, "text", shown_text(args.get("text"), args.get("parse_mode"), TEXT_MAX))
            if method in _FILE_CALLS:
                name, data = files.get(_FILE_CALLS[method], ("", b""))
                _check_file(_FILE_CALLS[method], data)
                text = shown_text(args.get("caption"), args.get("parse_mode"), CAPTION_MAX)
                return self._sent(args, _FILE_CALLS[method], text, name=name, data=data)
            if method in ("setMessageReaction", "editMessageText", "editMessageReplyMarkup"):
                return self._change(method, args)
            self.unknown.append(method)
            raise Refused("Not Found", 404)

    def _happened(self, kind: str, chat: int, **what: Any) -> bool:
        self.events.append({"at": time.time(), "kind": kind, "chat": chat, **what})
        self._changed.notify_all()
        return True

    def _chat(self, args: dict[str, Any]) -> int:
        if str(args.get("chat_id")) not in map(str, self.chats):
            raise Refused("chat not found")
        return int(args["chat_id"])

    def _sent(self, args: dict[str, Any], kind: str, text: str, **what: Any) -> dict[str, Any]:
        chat, buttons, number = self._chat(args), _buttons(args.get("reply_markup")), next(self._numbers)
        self.messages[number] = {"chat": chat, "mine": True, "text": text, "buttons": buttons}
        self._happened(kind, chat, message_id=number, text=text, buttons=buttons, **what)
        return _place(chat, number)["result"]

    def _change(self, method: str, args: dict[str, Any]) -> Any:
        """A reaction to a message, or an edit of one of the bot's own."""
        chat, number, reaction = self._chat(args), int(args.get("message_id") or 0), args.get("reaction")
        message = self.messages.get(number, {"chat": 0, "mine": False})
        if message["chat"] != chat or not (message["mine"] or method == "setMessageReaction"):
            raise Refused("message to edit not found")
        if method == "setMessageReaction":
            return self._happened("reaction", chat, message_id=number,
                                  text="".join(r["emoji"] for r in reaction or []))
        buttons, text = _buttons(args.get("reply_markup")), message["text"]
        if method == "editMessageText":
            text = shown_text(args.get("text"), args.get("parse_mode"), TEXT_MAX)
        if (text, buttons) == (message["text"], message["buttons"]):
            raise Refused("message is not modified")
        message.update(text=text, buttons=buttons)
        self._happened("edit", chat, message_id=number, text=text, buttons=buttons)
        return {"message_id": number}

    def _collect(self, offset: int, timeout: float) -> list[dict[str, Any]]:
        """What the person did since *offset*, again until Kazma confirms it."""
        if self._collecting:
            raise Refused("Conflict: terminated by other getUpdates request", 409)
        self._updates, self._collecting = [u for u in self._updates if u["update_id"] >= offset], True
        self._changed.wait_for(lambda: self._updates, min(timeout, 50))
        self._collecting = False
        return self._updates[:100]


def _arguments(query: str, kind: str, raw: bytes) -> tuple[dict[str, Any], dict[str, tuple[str, bytes]]]:
    """A call's arguments and the files it carries, however it was sent."""
    args, files = dict(parse_qsl(query)), {}
    if kind.startswith("application/json"):
        args.update(json.loads(raw or b"{}"))
    elif kind.startswith("multipart/form-data"):
        head = f"Content-Type: {kind}\r\n\r\n".encode()
        for part in email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + raw).iter_parts():
            field, data = str(part.get_param("name", header="content-disposition")), part.get_payload(decode=True)
            if part.get_filename() is None:
                args[field] = data.decode()
            else:
                files[field] = (str(part.get_filename()), data)
    return args, files
