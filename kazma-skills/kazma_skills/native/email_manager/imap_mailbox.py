"""The IMAP mailbox as the tools use it: which mails there are, one mail, and
what is changed, moved to Trash or erased.

A UID means a mail only within its folder, so a mail outside the Inbox is
named ``folder/uid``. With the bare number, number 5 of Sent opened number 5
of the Inbox, and a search the server refused was "no messages" (2026-12).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import imaplib
import re
from collections.abc import Callable, Iterator
from typing import Any

from kazma_skills.native.email_manager.models import (
    CategorizeRequest,
    EmailMessage,
    ListQuery,
    ProviderRefused,
)

SignIn = Callable[[], imaplib.IMAP4_SSL]
Parse = Callable[[bytes, str, str], EmailMessage]  # the raw mail, its id, its folder


class MailboxRefused(ProviderRefused):
    """The mail server refused a mailbox step after the login (a folder it
    would not select). The message is Kazma's sentence naming the step, so
    the page that adds an account may show it (``email_api._login_refusal``)."""


@contextlib.contextmanager
def signed_in(sign_in: SignIn) -> Iterator[imaplib.IMAP4_SSL]:
    box = sign_in()
    try:
        yield box
    finally:
        with contextlib.suppress(Exception):
            box.logout()


def quoted(name: str) -> str:
    """*name* as IMAP takes a folder or a label: in quotes, and what is not
    plain ASCII in IMAP's own UTF-7 (RFC 3501, 5.1.3). Arabic folders need it,
    and a line break, coded too, cannot begin a command of its own."""
    def coded(found: re.Match[str]) -> str:
        letters = base64.b64encode(found[0].encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
        return "&-" if found[0] == "&" else f"&{letters}-"

    name = re.sub(r"&|[^\x20-\x7e]+", coded, name)
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


#: What servers call the folder of deleted mail, when they do not say its use.
_TRASH = tuple(quoted(name).strip('"').lower() for name in (
    "Trash", "Deleted Items", "Deleted Messages", "المهملات", "سلة المهملات", "العناصر المحذوفة"))


def select(box: imaplib.IMAP4_SSL, folder: str, *, readonly: bool = True) -> None:
    if box.select(quoted(folder), readonly=readonly)[0] != "OK":
        raise MailboxRefused(f"Cannot select folder {folder}")


def search(box: imaplib.IMAP4_SSL, *criteria: str, text: str = "") -> set[int]:
    """The UIDs the server finds. *text* goes as a literal: any language, and
    no quoting to break out of."""
    if text:
        box.literal = text.encode("utf-8")
        criteria = criteria if text.isascii() else ("CHARSET", "UTF-8", *criteria)
    typ, found = box.uid("search", *criteria)
    if typ != "OK":
        raise MailboxRefused("The mail server would not search the folder")
    return {int(uid) for uid in b" ".join(f for f in found if f).split()}


def open_mail(box: imaplib.IMAP4_SSL, mail_id: str, *, readonly: bool = True) -> tuple[str, str]:
    """Select the folder of the mail *mail_id* names: ``(folder, uid)``. One
    number, never a set: ``1:*`` is every mail in the folder."""
    folder, _, uid = str(mail_id).strip().rpartition("/")
    folder = folder or "INBOX"
    if uid.isascii() and uid.isdigit():
        select(box, folder, readonly=readonly)
        if search(box, "UID", uid) == {int(uid)}:
            return folder, uid
    raise KeyError(f"Message not found: {mail_id}")


def _fetch(box: imaplib.IMAP4_SSL, uid: str, what: str) -> tuple[bytes | None, str]:
    """The mail (None: gone since) and the server's words around it, which
    hold its flags, before the mail or after it."""
    typ, answer = box.uid("fetch", uid, what)
    if typ != "OK":
        raise MailboxRefused("The mail server would not show the mail")
    said = b" ".join(part[0] if isinstance(part, tuple) else part for part in answer or () if part)
    raw = next((bytes(part[1]) for part in answer or () if isinstance(part, tuple)), None)
    return raw, said.decode("ascii", "replace").lower()


async def list_mails(sign_in: SignIn, query: ListQuery, parse: Parse) -> list[EmailMessage]:
    return await asyncio.to_thread(_list, sign_in, query, parse)


def _list(sign_in: SignIn, query: ListQuery, parse: Parse) -> list[EmailMessage]:
    folder = (query.folder or "INBOX").strip()
    folder = "INBOX" if folder.lower() == "inbox" else folder
    limit, offset = max(1, min(50, int(query.limit or 20))), max(0, int(query.offset or 0))
    text = (query.query or "").strip()
    unread = ("UNSEEN",) if query.unread_only else ()
    out: list[EmailMessage] = []
    with signed_in(sign_in) as box:
        select(box, folder)
        found = (search(box, *unread, "SUBJECT", text=text) | search(box, *unread, "FROM", text=text)
                 if text else search(box, *(unread or ("ALL",))))
        for uid in sorted(found, reverse=True)[offset : offset + limit]:
            raw, said = _fetch(box, str(uid), "(FLAGS RFC822.HEADER)")
            if raw is None:
                continue
            mail = parse(raw, str(uid) if folder == "INBOX" else f"{folder}/{uid}", folder)
            mail.snippet = mail.snippet or mail.subject[:80]
            mail.unread, mail.starred = "\\seen" not in said, "\\flagged" in said
            out.append(mail)
    return out


async def read_mail(sign_in: SignIn, mail_id: str, parse: Parse) -> EmailMessage:
    return await asyncio.to_thread(_read, sign_in, mail_id, parse)


def _read(sign_in: SignIn, mail_id: str, parse: Parse) -> EmailMessage:
    with signed_in(sign_in) as box:
        folder, uid = open_mail(box, mail_id)
        if (raw := _fetch(box, uid, "(RFC822)")[0]) is None:
            raise KeyError(f"Message not found: {mail_id}")
        return parse(raw, mail_id, folder)


def _trash(box: imaplib.IMAP4_SSL, but: str) -> str:
    """The folder the server uses as Trash (RFC 6154), else one named so, as
    the server writes it. *but* is the mail's own folder: already in Trash, it
    is not moved there again."""
    folders = [re.match(r'\((.*?)\) (?:"[^"]*"|NIL) "?(.*?)"?$', row.decode("ascii", "replace"))
               for row in box.list()[1] or () if isinstance(row, bytes)]
    named = {found[2]: found[1].lower().split() for found in folders if found and found[2] != quoted(but)[1:-1]}
    by_use = [name for name, uses in named.items() if "\\trash" in uses]
    by_name = [name for name in named if re.split(r"[./]", name.lower())[-1] in _TRASH]
    if not by_use + by_name:
        raise MailboxRefused("This mailbox has no other folder for deleted mail: the mail can only be deleted for good")
    return f'"{(by_use + by_name)[0]}"'


def _took(answer: tuple[str, Any], step: str) -> None:
    if answer[0] != "OK":  # imaplib raises for a BAD, never for a NO
        raise MailboxRefused(f"The mail server would not {step}")


def _delete(sign_in: SignIn, mail_id: str, permanent: bool) -> None:
    """This mail and no other. Erasing (``EXPUNGE``) takes every mail marked
    as deleted, whoever marked it, unless the server can be told which one.
    What fails before the first change is a refusal; after it, nobody knows."""
    begun = False
    try:
        with signed_in(sign_in) as box:
            folder, uid = open_mail(box, mail_id, readonly=False)
            able = b" ".join(said for said in box.capability()[1] if said).upper().split()
            trash = "" if permanent else _trash(box, folder)
            alone = b"UIDPLUS" in able
            moves = bool(trash) and b"MOVE" in able
            if not moves and not alone and search(box, "DELETED") - {int(uid)}:
                raise MailboxRefused("Other mails in this folder are marked as deleted, and this mail server can "
                                     "only erase them all together")
            begun = True
            if moves:
                return _took(box.uid("MOVE", uid, trash), "move the mail to Trash")
            if trash:
                _took(box.uid("COPY", uid, trash), "copy the mail to Trash")
            _took(box.uid("STORE", uid, "+FLAGS", "(\\Deleted)"), "delete the mail")
            if (box.uid("EXPUNGE", uid) if alone else box.expunge())[0] != "OK":
                raise RuntimeError("the mail is marked as deleted, and the server did not erase it")
    except (imaplib.IMAP4.error, OSError) as exc:
        if begun:
            raise
        raise MailboxRefused(f"The mailbox could not be opened: {exc}") from exc


async def delete_mail(sign_in: SignIn, mail_id: str, *, permanent: bool) -> None:
    await asyncio.to_thread(_delete, sign_in, mail_id, permanent)


def _change(sign_in: SignIn, req: CategorizeRequest) -> None:
    if req.move_to_folder:
        raise MailboxRefused("Kazma cannot move a mail to another folder over IMAP; nothing was changed")
    changes = [(sign, "FLAGS", flag) for sign, flag, wanted in (
        ("+", "\\Seen", req.mark_read is True), ("-", "\\Seen", req.mark_read is False),
        ("+", "\\Flagged", req.star is True), ("-", "\\Flagged", req.star is False)) if wanted]
    changes += [(sign, "X-GM-LABELS", quoted(label))  # labels are Gmail's own
                for sign, labels in (("+", req.add_labels), ("-", req.remove_labels)) for label in labels or []]
    with signed_in(sign_in) as box:
        _, uid = open_mail(box, req.message_id, readonly=False)
        for made, (sign, what, value) in enumerate(changes):
            if box.uid("STORE", uid, sign + what, f"({value})")[0] != "OK":
                raise (RuntimeError if made else MailboxRefused)("The mail server would not make every change")


async def change_mail(sign_in: SignIn, req: CategorizeRequest) -> None:
    await asyncio.to_thread(_change, sign_in, req)


def _keep_draft(sign_in: SignIn, mail: bytes) -> str:
    with signed_in(sign_in) as box:
        for folder in ("[Gmail]/Drafts", "Drafts", "INBOX"):
            with contextlib.suppress(imaplib.IMAP4.error):
                if box.append(quoted(folder), "\\Draft", None, mail)[0] == "OK":
                    return folder
    return ""


async def keep_draft(sign_in: SignIn, mail: bytes) -> str:
    """The folder that took the draft, or nothing when none did."""
    return await asyncio.to_thread(_keep_draft, sign_in, mail)
