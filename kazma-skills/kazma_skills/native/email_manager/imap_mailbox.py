"""The IMAP mailbox as the tools read it: which mails there are, and one mail.

A UID means a mail only within its folder, so a mail outside the Inbox is
named ``folder/uid``. With the bare number, number 5 of Sent opened number 5
of the Inbox, and a search the server refused was "no messages" (2026-12).
"""

from __future__ import annotations

import asyncio
import contextlib
import imaplib
from collections.abc import Callable, Iterator

from kazma_skills.native.email_manager.models import EmailMessage, ListQuery

SignIn = Callable[[], imaplib.IMAP4_SSL]
Parse = Callable[[bytes, str, str], EmailMessage]  # the raw mail, its id, its folder


class MailboxRefused(RuntimeError):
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


def select(box: imaplib.IMAP4_SSL, folder: str, *, readonly: bool = True) -> None:
    if not folder.isprintable():  # a line break would begin a command of its own
        raise MailboxRefused("That is not a folder's name")
    quoted = folder.replace("\\", "\\\\").replace('"', '\\"')
    if box.select(f'"{quoted}"', readonly=readonly)[0] != "OK":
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
