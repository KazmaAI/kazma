"""Gmail / generic IMAP+SMTP backend."""

from __future__ import annotations

import email
import email.utils
import imaplib
import logging
import uuid

from kazma_core.security.ssrf_mail import CheckedIMAP4_SSL, CheckedSMTP, CheckedSMTP_SSL

from kazma_skills.native.email_manager.imap_mailbox import MailboxRefused, list_mails, read_mail
from kazma_skills.native.email_manager.models import (
    CategorizeRequest,
    EmailMessage,
    ListQuery,
    SendRequest,
    SendResult,
)
from kazma_skills.native.email_manager.outgoing import compose, send_by_smtp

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
        # A bounded wait, like the POP and SMTP connections: a server that
        # never answers must not hold a worker thread for the OS's default.
        # The checked address of the host (2026-12): a member's account
        # reaches public mail servers on mail ports only.
        M = CheckedIMAP4_SSL(self.imap_host, int(self.imap_port), timeout=45)
        M.login(self.address, self.password)
        return M

    def _parse_msg(self, raw: bytes, uid: str, folder: str) -> EmailMessage:
        msg = email.message_from_bytes(raw)
        subject = str(msg.get("Subject", ""))
        from_addr = str(msg.get("From", ""))
        to_raw = str(msg.get("To", ""))
        cc_raw = str(msg.get("Cc", ""))
        date = str(msg.get("Date", ""))
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                if ctype == "text/plain":
                    try:
                        body = part.get_payload(decode=True).decode(
                            part.get_content_charset() or "utf-8", errors="replace"
                        )
                    except Exception:
                        body = str(part.get_payload())
                    break
            if not body:
                for part in msg.walk():
                    if part.get_content_type() == "text/html":
                        try:
                            body = part.get_payload(decode=True).decode(
                                part.get_content_charset() or "utf-8", errors="replace"
                            )
                        except Exception:
                            pass
                        break
        else:
            try:
                payload = msg.get_payload(decode=True)
                if isinstance(payload, bytes):
                    body = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
                else:
                    body = str(msg.get_payload())
            except Exception:
                body = str(msg.get_payload())
        to_addrs = [a.strip() for a in to_raw.split(",") if a.strip()]
        cc_addrs = [a.strip() for a in cc_raw.split(",") if a.strip()]
        return EmailMessage(
            id=uid,
            subject=subject,
            from_addr=from_addr,
            to_addrs=to_addrs,
            cc_addrs=cc_addrs,
            date=date,
            body=body,
            snippet=(body or "")[:120].replace("\n", " "),
            unread=True,
            starred=False,
            labels=[folder],
            folder=folder,
            provider=self.name,
        )

    async def list_messages(self, query: ListQuery) -> list[EmailMessage]:
        return await list_mails(self._imap, query, self._parse_msg)

    async def get_message(self, message_id: str) -> EmailMessage:
        return await read_mail(self._imap, message_id, self._parse_msg)

    async def send(self, req: SendRequest) -> SendResult:
        msg = await compose(req, self.address, self.get_message)
        msg["Message-ID"] = f"<{uuid.uuid4().hex}@{self.address.split('@')[-1]}>"

        if req.action == "draft":
            # Best-effort APPEND to Drafts
            M = self._imap()
            try:
                for draft_folder in ("[Gmail]/Drafts", "Drafts", "INBOX"):
                    try:
                        M.append(
                            draft_folder,
                            "\\Draft",
                            None,
                            msg.as_bytes(),
                        )
                        return SendResult(
                            ok=True,
                            message_id=msg["Message-ID"] or "",
                            detail=f"Draft appended to {draft_folder}",
                            draft=True,
                        )
                    except Exception:
                        continue
                return SendResult(ok=False, detail="Could not save draft folder")
            finally:
                try:
                    M.logout()
                except Exception:
                    pass

        return await send_by_smtp(self, msg, req.to, plain=CheckedSMTP, secure=CheckedSMTP_SSL)

    async def delete(self, message_id: str, permanent: bool = False) -> None:
        M = self._imap()
        try:
            M.select("INBOX")
            if permanent:
                M.uid("store", message_id, "+FLAGS", "(\\Deleted)")
                M.expunge()
            else:
                # Gmail: move to trash via label if possible
                try:
                    M.uid("store", message_id, "+X-GM-LABELS", "(\\Trash)")
                    M.uid("store", message_id, "+FLAGS", "(\\Deleted)")
                except Exception:
                    M.uid("store", message_id, "+FLAGS", "(\\Deleted)")
                    M.expunge()
        finally:
            try:
                M.logout()
            except Exception:
                pass

    async def categorize(self, req: CategorizeRequest) -> None:
        M = self._imap()
        try:
            M.select("INBOX")
            mid = req.message_id
            if req.mark_read is True:
                M.uid("store", mid, "+FLAGS", "(\\Seen)")
            elif req.mark_read is False:
                M.uid("store", mid, "-FLAGS", "(\\Seen)")
            if req.star is True:
                M.uid("store", mid, "+FLAGS", "(\\Flagged)")
            elif req.star is False:
                M.uid("store", mid, "-FLAGS", "(\\Flagged)")
            # Gmail labels best-effort
            for lab in req.add_labels or []:
                try:
                    M.uid("store", mid, "+X-GM-LABELS", f"({lab})")
                except Exception:
                    logger.debug("label add failed: %s", lab)
            for lab in req.remove_labels or []:
                try:
                    M.uid("store", mid, "-X-GM-LABELS", f"({lab})")
                except Exception:
                    pass
        finally:
            try:
                M.logout()
            except Exception:
                pass
