"""POP3 + SMTP backend (Gmail / Microsoft / generic).

POP is inbox-oriented: no real folders, limited flag support. Send uses SMTP.
"""

from __future__ import annotations

import email
import logging
import poplib
import uuid

from kazma_core.security.ssrf_mail import CheckedPOP3_SSL, CheckedSMTP, CheckedSMTP_SSL

from kazma_skills.native.email_manager.models import (
    CategorizeRequest,
    EmailMessage,
    ListQuery,
    ProviderRefused,
    SendRequest,
    SendResult,
)
from kazma_skills.native.email_manager.outgoing import compose, send_by_smtp

logger = logging.getLogger(__name__)


class PopSmtpBackend:
    """POP3 list/get/delete + SMTP send.

    Message ids are POP message numbers as strings (session-relative; re-list
    after deletes). Prefer IMAP when the provider supports it.
    """

    def __init__(
        self,
        *,
        name: str,
        address: str,
        password: str,
        pop_host: str,
        pop_port: int = 995,
        smtp_host: str = "",
        smtp_port: int = 587,
        smtp_starttls: bool = True,
    ) -> None:
        self.name = name
        self.address = address
        self.password = password
        self.pop_host = pop_host
        self.pop_port = pop_port
        self.smtp_host = smtp_host or pop_host.replace("pop", "smtp")
        self.smtp_port = smtp_port
        self.smtp_starttls = smtp_starttls

    def _pop(self) -> poplib.POP3_SSL:
        # The checked address of the host (2026-12), as the IMAP backend.
        M = CheckedPOP3_SSL(self.pop_host, int(self.pop_port), timeout=45)
        M.user(self.address)
        M.pass_(self.password)
        return M

    def _parse_msg(self, lines: list[bytes], mid: str) -> EmailMessage:
        raw = b"\r\n".join(lines)
        msg = email.message_from_bytes(raw)
        subject = str(msg.get("Subject", ""))
        from_addr = str(msg.get("From", ""))
        to_raw = str(msg.get("To", ""))
        cc_raw = str(msg.get("Cc", ""))
        date = str(msg.get("Date", ""))
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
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
                    body = payload.decode(
                        msg.get_content_charset() or "utf-8", errors="replace"
                    )
                else:
                    body = str(msg.get_payload())
            except Exception:
                body = str(msg.get_payload())
        to_addrs = [a.strip() for a in to_raw.split(",") if a.strip()]
        cc_addrs = [a.strip() for a in cc_raw.split(",") if a.strip()]
        return EmailMessage(
            id=mid,
            subject=subject,
            from_addr=from_addr,
            to_addrs=to_addrs,
            cc_addrs=cc_addrs,
            date=date,
            body=body,
            snippet=(body or subject or "")[:120].replace("\n", " "),
            unread=True,
            starred=False,
            labels=["INBOX"],
            folder="INBOX",
            provider=self.name,
        )

    async def list_messages(self, query: ListQuery) -> list[EmailMessage]:
        # POP has no folders — always INBOX semantics
        limit = max(1, min(50, int(query.limit or 20)))
        offset = max(0, int(query.offset or 0))
        M = self._pop()
        try:
            _count, _size = M.stat()
            # POP message numbers 1..n (oldest first typically)
            nums = list(range(1, int(_count) + 1))
            nums = list(reversed(nums))  # newest first
            page = nums[offset : offset + limit]
            out: list[EmailMessage] = []
            q = (query.query or "").strip().lower()
            for n in page:
                try:
                    # TOP: headers + few body lines for snippet
                    _resp, lines, _octets = M.top(n, 20)
                    m = self._parse_msg(lines, str(n))
                    if q:
                        hay = f"{m.subject} {m.from_addr} {m.snippet}".lower()
                        if q not in hay:
                            continue
                    out.append(m)
                except Exception as exc:
                    logger.debug("[email.pop] list msg %s: %s", n, exc)
            return out
        finally:
            try:
                M.quit()
            except Exception:
                pass

    async def get_message(self, message_id: str) -> EmailMessage:
        try:
            n = int(str(message_id).strip())
        except ValueError as exc:
            raise KeyError(f"Invalid POP message id: {message_id}") from exc
        M = self._pop()
        try:
            _resp, lines, _octets = M.retr(n)
            return self._parse_msg(lines, str(n))
        except Exception as exc:
            raise KeyError(f"Message not found: {message_id}") from exc
        finally:
            try:
                M.quit()
            except Exception:
                pass

    async def send(self, req: SendRequest) -> SendResult:
        msg = await compose(req, self.address, self.get_message)
        msg["Message-ID"] = f"<{uuid.uuid4().hex}@{self.address.split('@')[-1]}>"

        if req.action == "draft":
            return SendResult(
                ok=False,
                detail="POP does not support drafts; use IMAP or OAuth for drafts",
                draft=True,
            )

        return await send_by_smtp(self, msg, req.to, plain=CheckedSMTP, secure=CheckedSMTP_SSL)

    async def delete(self, message_id: str, permanent: bool = False) -> None:
        """A mailbox read by POP has no Trash. The server erases at the QUIT,
        so what fails before it changed nothing, and what fails there may have."""
        if not permanent:
            raise ProviderRefused("POP has no Trash: the mail can only be deleted for good")
        try:
            n = int(str(message_id).strip())
        except ValueError as exc:
            raise KeyError(f"Invalid POP message id: {message_id}") from exc
        try:
            M = self._pop()
            M.dele(n)
        except Exception as exc:
            raise ProviderRefused(f"The mail server did not take the deletion: {exc}") from exc
        M.quit()

    async def categorize(self, req: CategorizeRequest) -> None:
        raise ProviderRefused("POP has no read marks, stars, labels or folders")
