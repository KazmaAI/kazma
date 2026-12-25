"""A mail that arrived, read for people: its headers in words, and its text.

One copy for the IMAP and the POP mailbox. Each took a header as it travels,
so an Arabic subject or sender was listed as ``=?utf-8?B?...`` and a reply to
a long one failed on its folded lines (2026-12).
"""

from __future__ import annotations

import email
import email.policy
from email.message import Message

from kazma_skills.native.email_manager.models import EmailMessage

__all__ = ["parse_mail"]


def _header(mail: Message, name: str) -> str:
    try:
        text = str(mail.get(name, ""))
    except Exception:  # noqa: BLE001 -- a sender of one quote mark crashes the parser: shown as it came
        text = next((str(value) for key, value in mail.raw_items() if key.lower() == name.lower()), "")
    return " ".join(line.strip() for line in text.splitlines())


def _text(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return str(part.get_payload())
    try:
        return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    except LookupError:  # a charset nobody knows
        return payload.decode("utf-8", errors="replace")


def parse_mail(raw: bytes, mail_id: str, folder: str, provider: str) -> EmailMessage:
    """*raw* (a whole mail, or its headers alone) as the tools show it. The
    text is its plain part, else its HTML one; an attached file is neither."""
    mail = email.message_from_bytes(raw, policy=email.policy.default)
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
