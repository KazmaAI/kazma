"""A mail that arrived, read for people: its headers in words, and its text.

One copy for the IMAP and the POP mailbox. Each took a header as it travels,
so an Arabic subject or sender was listed as ``=?utf-8?B?...`` and a reply to
a long one failed on its folded lines (2026-12).
"""

from __future__ import annotations

import contextlib
import email
import email.parser
import email.policy
from email.message import Message

from kazma_skills.native.email_manager.models import EmailMessage

__all__ = ["parse_mail"]


def _whole(text: str) -> str:
    """*text* without half characters: a mail can hold them, and one in what
    the model reads fails the whole request."""
    return text.encode("utf-8", "replace").decode()


def _header(mail: Message, name: str) -> str:
    text = next((str(value) for key, value in mail.raw_items() if key.lower() == name.lower()), "")
    with contextlib.suppress(Exception):  # a sender of one quote mark crashes the parser: shown as it came
        text = str(email.policy.default.header_fetch_parse(name, text))
    return _whole(" ".join(line.strip() for line in text.splitlines()))


def _text(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return _whole(str(part.get_payload()))
    try:
        return _whole(payload.decode(part.get_content_charset() or "utf-8", errors="replace"))
    except (LookupError, ValueError):  # a charset nobody knows, or one that is no charset
        return payload.decode("utf-8", errors="replace")


def parse_mail(raw: bytes, mail_id: str, folder: str, provider: str) -> EmailMessage:
    """*raw* (a whole mail, or its headers alone) as the tools show it. The
    text is its plain part, else its HTML one; an attached file is neither.

    The mail is taken apart by Python's older reader: the newer one, which
    puts headers in words, crashes on a ``Content-Type`` its sender chose, and
    that one mail hid the whole mailbox. The older one can crash on a boundary:
    then only the headers are read."""
    try:
        mail = email.message_from_bytes(raw)
    except Exception:  # noqa: BLE001 -- whatever the sender wrote, the mail is listed
        mail = email.parser.BytesHeaderParser().parsebytes(raw)
    parts = [p for p in mail.walk() if not p.is_multipart() and p.get_content_disposition() != "attachment"]
    texts = (_text(p) for kind in ("text/plain", "text/html") for p in parts if p.get_content_type() == kind)
    body = next((text for text in texts if text.strip()), "").replace("\r\n", "\n")
    subject = _header(mail, "Subject")
    return EmailMessage(
        id=mail_id,
        subject=subject,
        from_addr=_header(mail, "From"),
        to_addrs=[a.strip() for a in _header(mail, "To").split(",") if a.strip()],
        cc_addrs=[a.strip() for a in _header(mail, "Cc").split(",") if a.strip()],
        date=_header(mail, "Date"),
        body=body,
        snippet=(body or subject)[:120].replace("\n", " "),
        unread=True,
        labels=[folder],
        folder=folder,
        provider=provider,
    )
