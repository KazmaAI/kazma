"""Gmail / generic IMAP+SMTP backend."""

from __future__ import annotations

import imaplib
import logging
import ssl
import uuid
from email.message import EmailMessage as StdEmailMessage

from kazma_core.security.ssrf_mail import CheckedIMAP4_SSL, CheckedSMTP, CheckedSMTP_SSL

from kazma_skills.native.email_manager.imap_mailbox import (
    MailboxRefused,
    change_mail,
    delete_mail,
    keep_draft,
    list_mails,
    read_mail,
)
from kazma_skills.native.email_manager.incoming import parse_mail
from kazma_skills.native.email_manager.models import (
    CategorizeRequest,
    EmailMessage,
    ListQuery,
    SendRequest,
    SendResult,
)

__all__ = ["ImapSmtpBackend", "MailboxRefused"]

logger = logging.getLogger(__name__)


class ImapSmtpBackend:
    """IMAP list/get/delete/flags + SMTP send.

    Used for Gmail (app password) and generic IMAP/SMTP hosts.
    """

    def __init__(
        self,
        *,
        name: str,
        address: str,
        password: str,
        imap_host: str,
        imap_port: int = 993,
        smtp_host: str = "",
        smtp_port: int = 587,
        smtp_starttls: bool = True,
    ) -> None:
        self.name = name
        self.address = address
        self.password = password
        self.imap_host = imap_host
        self.imap_port = imap_port
        self.smtp_host = smtp_host or imap_host.replace("imap", "smtp")
        self.smtp_port = smtp_port
        self.smtp_starttls = smtp_starttls

    def _imap(self) -> imaplib.IMAP4_SSL:
        if not (self.address + self.password).isprintable():  # a line break would begin a command of its own
            raise MailboxRefused("The mail address or its password holds a character neither can have")
        # A bounded wait, like the POP and SMTP connections: a server that
        # never answers must not hold a worker thread for the OS's default.
        # The checked address of the host (2026-12): a member's account
        # reaches public mail servers on mail ports only.
        M = CheckedIMAP4_SSL(self.imap_host, int(self.imap_port), timeout=45)
        M.login(self.address, self.password)
        return M

    def _parse_msg(self, raw: bytes, uid: str, folder: str) -> EmailMessage:
        return parse_mail(raw, uid, folder, self.name)

    async def list_messages(self, query: ListQuery) -> list[EmailMessage]:
        return await list_mails(self._imap, query, self._parse_msg)

    async def get_message(self, message_id: str) -> EmailMessage:
        return await read_mail(self._imap, message_id, self._parse_msg)

    async def send(self, req: SendRequest) -> SendResult:
        to_list = req.to if isinstance(req.to, list) else [str(req.to)]
        msg = StdEmailMessage()
        msg["From"] = self.address
        msg["To"] = ", ".join(to_list)
        if req.cc:
            msg["Cc"] = ", ".join(req.cc if isinstance(req.cc, list) else [req.cc])
        subject = req.subject
        body = req.body
        if req.action == "reply" and req.message_id:
            try:
                orig = await self.get_message(req.message_id)
                if not subject.lower().startswith("re:"):
                    subject = f"Re: {orig.subject}"
            except Exception:
                pass
        if req.action == "forward" and req.message_id:
            try:
                orig = await self.get_message(req.message_id)
                if not subject.lower().startswith("fwd:"):
                    subject = f"Fwd: {orig.subject}"
                body = f"{req.body}\n\n---------- Forwarded message ----------\n{orig.body}"
            except Exception:
                pass
        msg["Subject"] = subject
        msg["Message-ID"] = f"<{uuid.uuid4().hex}@{self.address.split('@')[-1]}>"
        if req.body_format == "html":
            msg.set_content(body, subtype="html")
        else:
            msg.set_content(body)

        if req.action == "draft":
            folder = await keep_draft(self._imap, msg.as_bytes())
            return SendResult(ok=bool(folder), message_id=msg["Message-ID"] or "", draft=True,
                              detail=f"Draft appended to {folder}" if folder else "The server would not keep the draft")

        context = ssl.create_default_context()
        if self.smtp_starttls:
            with CheckedSMTP(self.smtp_host, int(self.smtp_port), timeout=30) as s:
                s.ehlo()
                s.starttls(context=context)
                s.login(self.address, self.password)
                s.send_message(msg)
        else:
            with CheckedSMTP_SSL(self.smtp_host, int(self.smtp_port), context=context, timeout=30) as s:
                s.login(self.address, self.password)
                s.send_message(msg)
        return SendResult(
            ok=True,
            message_id=str(msg["Message-ID"] or ""),
            detail=f"Sent via SMTP to {', '.join(to_list)}",
            draft=False,
        )

    async def delete(self, message_id: str, permanent: bool = False) -> None:
        await delete_mail(self._imap, message_id, permanent=permanent)

    async def categorize(self, req: CategorizeRequest) -> None:
        await change_mail(self._imap, req)
