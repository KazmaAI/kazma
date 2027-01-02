"""Start read-only from the settings' local copy (resilience plan A4).

With the database away at boot, Kazma waited and served nothing: the chat
apps were silent for the whole outage. When the database is still away
:data:`READ_ONLY_AFTER_S` into a boot and a copy of the settings exists
(``kazma_core.settings_snapshot``), the boot gives up waiting
(:class:`ReadOnlyStart`) and ``create_app`` serves this instead:

* the chat apps, built from the copy, answer each chat's first message of
  the outage once -- "Kazma's database is away. Your message is kept and
  will be answered when it is back." -- in the sender's language, and every
  message is kept in the chat inbox (``chat_inbox.db``); a Help request is
  kept as the command alone, and its sender is told each time that what
  they asked was not kept and to ask again (:func:`_notice`);
* ``/health/ready`` answers not ready, database away, with the server's own
  watch of it (``database_availability``), so the guard holds a restart;
* the web pages show one page saying how long the database has been away;
  every write (any ``/api`` request but a read of health) is refused with
  the stable code ``database_away_read_only``;
* every 10 s it signs in to the database once; when it answers, Kazma asks
  its guard for a reload (or exits for its supervisor to start it): the
  normal start then answers the kept messages, in order
  (:func:`drain_inbox`).

The copy is only read, never written back. ``KAZMA_READ_ONLY_START=0``
turns the mode off (the boot waits, as before).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from typing import TYPE_CHECKING, Any

# Module level: FastAPI resolves the routes' string annotations here.
from fastapi import Request

from kazma_core.db import availability
from kazma_core.settings_snapshot import SettingsReadOnly

if TYPE_CHECKING:
    from kazma_core.settings_snapshot import SnapshotSettings

logger = logging.getLogger(__name__)

__all__ = ["READ_ONLY_AFTER_S", "ReadOnlyStart", "create_read_only_app", "drain_inbox", "read_only_after"]

#: How long a boot waits for its database before starting read-only.
READ_ONLY_AFTER_S = 60.0
#: How often the read-only server asks the database whether it is back.
PROBE_EVERY_S = 10.0
CODE = SettingsReadOnly.code


class ReadOnlyStart(Exception):
    """The boot gave up waiting: start read-only from the settings' copy."""

    def __init__(self, since: float) -> None:
        super().__init__("database away: starting read-only from the settings' copy")
        self.since = since


def _enabled() -> bool:
    return (os.environ.get("KAZMA_READ_ONLY_START") or "1").strip().lower() not in ("0", "off", "false", "no")


def read_only_after(elapsed_s: float, *, since: float) -> None:
    """``wait_for_settings_store``'s hook: past :data:`READ_ONLY_AFTER_S`
    with a copy to start from, stop waiting (raise :class:`ReadOnlyStart`)."""
    from kazma_core.settings_snapshot import has_snapshot

    if availability.cached_reason() == availability.WRONG:
        raise ReadOnlyStart(since)
    if elapsed_s >= READ_ONLY_AFTER_S and _enabled() and has_snapshot():
        logger.warning("[read-only] the database has been away %.0f s at boot: starting read-only "
                       "from the settings' copy", elapsed_s)
        raise ReadOnlyStart(since)


# -- the inbox -------------------------------------------------------------------


def _inbox_path():
    from kazma_core.paths import data_dir

    return os.path.join(str(data_dir()), "chat_inbox.db")


def _inbox():
    from kazma_core.db.sqlite_columns import add_missing_columns

    conn = sqlite3.connect(_inbox_path(), timeout=10, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA secure_delete=ON")
    conn.execute("CREATE TABLE IF NOT EXISTS inbox (id INTEGER PRIMARY KEY AUTOINCREMENT, platform TEXT, "
                 "sender_id TEXT, text TEXT, context TEXT, received REAL, outage REAL, told INTEGER, "
                 "state TEXT DEFAULT 'kept')")
    add_missing_columns(conn, "inbox", [("delivery", "TEXT"), ("place", "TEXT")])
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS inbox_delivery ON inbox(delivery)")
    return conn


def _place(msg: Any) -> str:
    meta = msg.context_metadata or {}
    return json.dumps([msg.sender_id, meta.get("chat_id") or meta.get("channel_id"), meta.get("thread_hint")])


def _delivery_key(msg: Any) -> str | None:
    meta = msg.context_metadata or {}
    key = meta.get("message_id") or meta.get("message_ts") or meta.get("receive_key")
    return f"{_place(msg)}:{key}" if key else None


def _references(msg: Any) -> list[dict]:
    from kazma_gateway.guide_command import is_help

    if msg.platform not in ("telegram", "slack", "whatsapp") or is_help(msg.text):
        return []
    key = "whatsapp_media_id" if msg.platform == "whatsapp" else "file_id"
    return [dict(kind=a.kind, mime=a.mime, filename=a.filename, meta={key: a.meta[key]})
            for a in getattr(msg, "attachments", ()) if a.meta.get(key)]


async def _download(adapter: Any, ref: dict) -> bytes | None:
    from kazma_gateway.adapters.downloads import public_attachment_download, slack_owned_url
    from kazma_gateway.adapters.whatsapp import _META_FAILURES

    try:
        if adapter and adapter.name == "telegram":
            return await adapter._download_media_file(ref["file_id"])
        if adapter and adapter.name == "whatsapp":
            return (await adapter._client.download_media(ref["whatsapp_media_id"]))[0]
        if adapter and adapter.name == "slack" and adapter._http:
            info = (await adapter._http.get("https://slack.com/api/files.info", params={"file": ref["file_id"]},
                    headers={"Authorization": f"Bearer {adapter._bot_token}"}, timeout=10)).json()
            file = info.get("file") or {}
            url = file.get("url_private_download") or file.get("url_private")
            if info.get("ok") and url and slack_owned_url(url):
                return await public_attachment_download(url, slack_token=adapter._bot_token)
    except (*_META_FAILURES, RuntimeError, LookupError):
        logger.warning("[read-only] attachment download failed")
    return None


def keep(msg: Any, outage: float) -> bool | None:
    """Keep *msg*; None when it is here already (the app delivered it again),
    True when its chat is to be told now that its messages
    are kept: the first in this outage. A Help request is kept as the
    command alone: its question is never stored (``guide_command.kept_text``),
    and the command is answered when the database is back. One whose words
    were dropped is no such telling (it gets its own notice, :func:`_notice`):
    the chat's next ordinary message is told."""
    from kazma_gateway.guide_command import drops_words, kept_text

    context = dict(msg.context_metadata or {})
    context["_kept_files"] = refs = _references(msg)
    kind = 2 if len(refs) < len(getattr(msg, "attachments", ())) else 1
    conn = _inbox()
    committed = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        told = (not drops_words(msg.text)
                and conn.execute("SELECT 1 FROM inbox WHERE place = ? AND outage = ? AND abs(told) >= ?",
                                 (_place(msg), outage, kind)).fetchone() is None)
        added = conn.execute(
            "INSERT INTO inbox (platform, sender_id, text, context, received, outage, told, delivery, place) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(delivery) DO NOTHING",
            (msg.platform, msg.sender_id, kept_text(msg.text), json.dumps(context, default=str),
             float(getattr(msg, "timestamp", None) or time.time()), outage, -kind if told else 0, _delivery_key(msg), _place(msg)))
        conn.execute("COMMIT")
        committed = True
        return told if added.rowcount else None
    finally:
        if not committed and conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()


async def drain_inbox(gateway: Any) -> int:
    """Queue untouched messages in order. Only turn_resume may resume interrupted work."""
    from kazma_core.errors import redact_secrets
    from kazma_gateway.gateway import Attachment, IncomingMessage, OutboundMessage, send_once

    def rows() -> list[tuple]:
        if not os.path.exists(_inbox_path()):
            return []
        conn = _inbox()
        try:
            conn.execute("DELETE FROM inbox WHERE received <= ?", (time.time() - 7 * 86400,))
            return conn.execute("SELECT id, platform, sender_id, text, context, received, delivery, state "
                                "FROM inbox ORDER BY id").fetchall()
        finally:
            conn.close()

    def update(sql: str, row_id: int) -> int:
        with closing(_inbox()) as conn:
            return conn.execute(sql, (row_id,)).rowcount

    handed = "UPDATE inbox SET state = 'handed', text = '', context = '{}' WHERE id = ?"
    batch = await asyncio.to_thread(rows)
    known = {key for *_, key, state in batch if key}
    pending: dict[str, int] = {}

    async def dispatch(incoming: Any) -> None:
        row = pending.pop(incoming.correlation_id, None)
        if row is None:
            return None if known and _delivery_key(incoming) in known else await gateway.registered_handler(incoming)
        if not await asyncio.to_thread(update, "UPDATE inbox SET state='begun' WHERE id=? AND state='kept'", row):
            return
        finish = handed  # also after an error: the gateway told the person of it
        try:
            if await gateway.registered_handler(incoming) is False:
                finish = "UPDATE inbox SET state='kept' WHERE id=?"
        except asyncio.CancelledError:
            finish = None
            raise
        finally:
            if finish:
                await asyncio.to_thread(update, finish, row)

    if batch and hasattr(gateway, "registered_handler"):
        gateway.inbox_dispatch = dispatch
        asyncio.get_running_loop().call_later(7 * 86400, setattr, gateway, "inbox_dispatch", None)
    count = 0
    for row_id, platform, sender, text, context, received, key, state in batch:
        if state == "handed":
            continue
        meta = json.loads(context or "{}")
        refs = meta.pop("_kept_files", [])
        if state == "begun":
            # Reserve before sending. Only a definite refusal permits a second attempt.
            preview = os.path.commonprefix([redact_secrets(text), redact_secrets(text[:60])])[:60]
            notice = _notice(text, "chat_links.outage_cut").format(message=preview)
            if await asyncio.to_thread(update, "UPDATE inbox SET told=3 WHERE id=? AND told IS NOT 3", row_id):
                result = await send_once(gateway, OutboundMessage(sender, notice, context_metadata=meta))
                if result.outcome != "sent":
                    logger.warning("[read-only] interruption notice delivery %s", result.outcome)
                if result.outcome == "not_sent":
                    await asyncio.to_thread(update, "UPDATE inbox SET told=0 WHERE id=?", row_id)
                    continue
            await asyncio.to_thread(update, handed, row_id)
            continue
        msg = IncomingMessage(platform, sender, text, context_metadata=meta, timestamp=received)
        for ref in refs:
            data = await _download(gateway.adapter_named(platform), ref["meta"])
            if data:
                msg.attachments.append(Attachment(**ref, data=data))
        if len(msg.attachments) < len(refs):
            notice = OutboundMessage(sender, _notice(text, "chat_links.file_expired"), context_metadata=meta)
            if not await gateway.send(notice):
                logger.warning("[read-only] file resend request unconfirmed")
        pending[msg.correlation_id] = row_id
        await gateway.queue.put(msg)
        count += 1
    if count:
        logger.info("[read-only] %d message(s) kept while the database was away were handed on", count)
    return count


# -- the app ---------------------------------------------------------------------


def _notice(text: str, key: str = "") -> str:
    """What a chat is told of *text*, kept while the database is away: that
    it is kept and will be answered; a Help request kept as the command
    alone (``guide_command.drops_words``), that its words were not kept and
    to ask again -- it was promised an answer to a question discarded (the
    Guide re-review 3, F2)."""
    from kazma_core.language_lock import in_their_language
    from kazma_gateway.guide_command import drops_words

    if key or drops_words(text):
        from kazma_ui.i18n import t

        key = key or "guide.chat.outage_not_kept"
        return in_their_language(text, t(key, "en"), t(key, "ar"))
    return in_their_language(
        text,
        "Kazma's database is away. Your message is kept and will be answered when it is back.",
        "قاعدة بيانات Kazma غير متاحة الآن. رسالتك محفوظة وسيُرد عليها عندما تعود.",
    )


def _page(since: float, lang: str) -> str:
    # Since when, not for how long: a time needs no plural in either language.
    at = time.strftime("%H:%M", time.localtime(since))
    if lang == "ar":
        title, body, dir_ = "قاعدة البيانات غير متاحة", (
            f"قاعدة بيانات Kazma غير متاحة منذ الساعة {at}. يعمل Kazma للقراءة فقط: "
            "الرسائل محفوظة وسيُرد عليها عندما تعود."), "rtl"
    else:
        title, body, dir_ = "Database away", (
            f"Kazma's database has been away since {at}. Kazma runs read-only: "
            "messages are kept and answered when it is back."), "ltr"
    if wrong := availability._state.wrong.get(lang):
        title, body = ("للقراءة فقط" if lang == "ar" else "Read-only"), wrong
    return (f'<!doctype html><html lang="{lang}" dir="{dir_}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title><meta http-equiv="refresh" content="30"></head>'
            '<body style="font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 16px">'
            f'<h1>{title}</h1><p role="status">{body}</p></body></html>')


def create_read_only_app(start: ReadOnlyStart, *, probe: Any = None, on_back: Any = None) -> Any:
    """The read-only server (see the module docstring). *probe* says whether
    the database answers; *on_back* runs when it does (both injectable)."""
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, JSONResponse

    from kazma_core.settings_snapshot import load_snapshot

    app = FastAPI(title="Kazma (read-only)")
    state: dict[str, Any] = {"since": start.since, "probed_at": time.time(), "gateway": None, "task": None,
                             "lang": "en"}
    def _database_answers() -> bool:
        return not availability.is_away() and availability._sign_in()[0] is True

    async def _watch() -> None:
        from kazma_core.shutdown import sleep_or_shutdown

        check = probe or _database_answers
        while True:
            if await sleep_or_shutdown(PROBE_EVERY_S):
                return
            answers = await asyncio.to_thread(check)
            state["probed_at"] = time.time()
            # The guard keeps the start open while the boot says what it waits for.
            from kazma_core.config_availability import write_boot_status

            await asyncio.to_thread(write_boot_status, None if answers else "database", since=state["since"])
            if answers:
                logger.warning("[read-only] the database answers again: restarting normally")
                await _stop_gateway()
                await asyncio.to_thread(on_back or _restart_normally)
                return

    async def _stop_gateway() -> None:
        gateway = state.pop("gateway", None)
        if gateway is not None:
            await gateway.stop()

    @app.on_event("startup")
    async def _startup() -> None:
        from kazma_core.config_store import set_config_store
        from kazma_core.spaces import identity

        snapshot = await asyncio.to_thread(load_snapshot)
        if snapshot is not None:
            set_config_store(snapshot)  # every settings read in this process reads the copy
            await asyncio.to_thread(identity.watch_enforcement)
            language = await asyncio.to_thread(snapshot.get, "agent.language")
            if language in ("ar", "en"):
                state["lang"] = language
            try:
                state["gateway"] = await _start_gateway(snapshot, state)
            except (OSError, RuntimeError, ValueError, ImportError, sqlite3.Error):
                # The page and health still serve; the chat apps stay silent.
                logger.exception("[read-only] the chat apps could not start from the settings' copy")
        await asyncio.to_thread(availability.wrong_notice)
        from kazma_core.background import spawn_background

        state["task"] = spawn_background(_watch(), name="read-only-watch")

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        task = state.get("task")
        if task is not None:
            task.cancel()
        await _stop_gateway()

    def _availability() -> dict[str, Any]:
        return {"state": "away", "confirmed": True, "since": state["since"],
                "probe_age_s": round(time.time() - state["probed_at"], 1),
                "probe_stale_after_s": 6 * PROBE_EVERY_S, "read_only": True}

    @app.middleware("http")
    async def _language(request: Request, call_next: Any) -> Any:
        # The main app's one answer: the reader's choice, else the install's
        # (``agent.language`` in the settings' copy).
        from kazma_ui.app import cookie_language
        from kazma_ui.i18n import set_request_language

        set_request_language(cookie_language(request, state["lang"]))
        return await call_next(request)

    @app.get("/health/live")
    def _live() -> JSONResponse:
        from kazma_core.diagnostic_scope import read_only_diagnostic

        with read_only_diagnostic("read-only health"):
            return JSONResponse({"status": "read_only", "read_only": True})

    @app.get("/health/ready")
    def _ready() -> JSONResponse:
        from kazma_core.diagnostic_scope import read_only_diagnostic

        with read_only_diagnostic("read-only readiness"):
            return JSONResponse({"status": "not_ready", "ready": False, "read_only": True,
                                 **({"waits_for": {"database": "database"}} if (wrong := availability._state.wrong) else {}),
                                 "checks": {"database": {"status": "failed", "error": wrong["en"]} if wrong else "away"},
                                 "database_availability": _availability()},
                                status_code=503)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def _everything(path: str, request: Request):
        if request.method != "GET" or path.startswith("api/"):
            return JSONResponse({"ok": False, "code": CODE, "error": availability._state.wrong.get("en") or "Kazma's database is away: Kazma "
                                 "runs read-only until it is back."}, status_code=503)
        from kazma_ui.i18n import current_language

        return HTMLResponse(_page(state["since"], current_language()), status_code=503)

    return app


async def _start_gateway(snapshot: SnapshotSettings, state: dict[str, Any]) -> Any:
    from kazma_gateway.chat_adapters import ChatAdapters
    from kazma_gateway.gateway import GatewayManager, OutboundMessage, send_once

    gateway = GatewayManager()

    def settle(place: str, kind: int, outcome: str) -> None:
        with closing(_inbox()) as conn:
            conn.execute("UPDATE inbox SET told = ? WHERE place = ? AND outage = ? AND told = ?",
                         (kind if outcome == "sent" else 0, place, state["since"], -kind))

    async def _keep(msg: Any) -> None:
        from kazma_gateway.guide_command import drops_words

        tell = await asyncio.to_thread(keep, msg, state["since"])
        if tell is None:
            return
        missing = len(_references(msg)) < len(msg.attachments)
        if tell or drops_words(msg.text):
            key = ""
            if msg.attachments and not drops_words(msg.text):
                key = "chat_links.outage_text" if missing else "chat_links.outage_reference"
            notice = OutboundMessage(msg.reply_target(), _notice(msg.text, key), context_metadata=dict(msg.context_metadata or {}))
            outcome = (await send_once(gateway, notice)).outcome
            if tell and outcome in ("sent", "not_sent"):  # negative reserves an in-flight or uncertain send
                await asyncio.to_thread(settle, _place(msg), 2 if missing else 1, outcome)
            if outcome != "sent":
                logger.warning("[read-only] notice delivery %s", outcome)

    # Finish switching the new inbox to WAL before two first arrivals can race.
    await asyncio.to_thread(lambda: _inbox().close())
    gateway.on_message(_keep)
    await asyncio.to_thread(ChatAdapters(gateway, snapshot).build)
    await gateway.start()
    return gateway


def _restart_normally() -> None:
    """Ask the guard for a reload; with no guard, end the process so its
    supervisor starts it again."""
    from kazma_core.observability.supervisor_watch import request_guard_reload

    if not request_guard_reload("the database changed, recheck before starting") and not availability._state.wrong:
        logger.warning("[read-only] no guard to reload this server: exiting for a normal start")
        os._exit(0)
