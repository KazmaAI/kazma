"""POP3 + SMTP backend (Gmail / Microsoft / generic).

POP is inbox-oriented: no real folders, limited flag support. Send uses SMTP.
"""

from __future__ import annotations

import asyncio
import logging
import poplib
import socket
import ssl
import threading
import uuid
import weakref
from collections import Counter
from contextlib import suppress

from kazma_core.errors import described_error
from kazma_core.security.ssrf import MailHostRefused
from kazma_core.security.ssrf_mail import CheckedPOP3_SSL, CheckedSMTP, CheckedSMTP_SSL

from kazma_skills.native.email_manager.incoming import parse_mail
from kazma_skills.native.email_manager.models import (
    CategorizeRequest,
    EmailMessage,
    ListQuery,
    NotSent,
    ProviderRefused,
    SendRequest,
    SendResult,
)
from kazma_skills.native.email_manager.outgoing import compose, send_by_smtp

logger = logging.getLogger(__name__)


_CHANGED = "POP connection interrupted or mailbox changed. Please list again."
_DUPLICATE = "More than one mail has the same POP unique id. Cannot safely choose one."
_locks = weakref.WeakValueDictionary()
_guard = threading.Lock()


def _refused(exc: BaseException) -> bool:
    return isinstance(exc, poplib.error_proto) and isinstance(exc.args[0], bytes) and exc.args[0].startswith(b"-ERR")


class _LoginRefused(poplib.error_proto):
    """A safe authentication failure for the account page and chat."""


def _ids(server: poplib.POP3_SSL) -> dict[int, str] | None:
    """Encode UIDLs for tables, cards and URLs."""
    try:
        _, rows, _ = server.uidl()
    except poplib.error_proto as exc:
        if _refused(exc):
            return None
        raise
    ids = {}
    for row in rows:
        number, _, uid = row.partition(b" ")
        if not number.isdigit():
            continue
        n = int(number)
        if n in ids or not uid or not all(33 <= c <= 126 for c in uid):
            ids[n] = f"preview-{n}"
        else:
            ids[n] = f"pop-{len(uid)}-{uid.hex()}"
    return ids


def _number(server: poplib.POP3_SSL, message_id: str) -> int:
    mid = str(message_id).strip()
    if mid.startswith("duplicate-"):
        raise KeyError(_DUPLICATE)
    if mid.startswith("preview-"):
        raise KeyError("This mail has no usable UIDL. Only a preview is available.")
    if not mid.startswith("pop-"):
        raise KeyError("Old or invalid POP id. Please list again.")
    ids = _ids(server)
    if ids is None:
        raise KeyError("The POP server refused UIDL. Only previews are available.")
    matches = [n for n, key in ids.items() if key == mid]
    if not matches:
        raise KeyError("This mail is no longer in the mailbox. Please list again.")
    if len(matches) > 1:
        raise KeyError(_DUPLICATE)
    return matches[0]


class PopSmtpBackend:
    """POP3 list/get/delete + SMTP send."""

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
        with _guard:
            self._lock = _locks.setdefault((pop_host.lower(), int(pop_port), address), threading.Lock())
        self.smtp_host = smtp_host or pop_host.replace("pop", "smtp")
        self.smtp_port = smtp_port
        self.smtp_starttls = smtp_starttls

    def _pop(self) -> poplib.POP3_SSL:
        # The checked address of the host (2026-12), as the IMAP backend.
        M = None
        try:
            M = CheckedPOP3_SSL(self.pop_host, int(self.pop_port), timeout=45)
            M.user(self.address)
            M.pass_(self.password)
            return M
        except (poplib.error_proto, OSError, ValueError) as exc:
            if M is not None:
                M.close()
            logger.warning("POP sign-in: %s", type(exc).__name__)
            if M is not None and _refused(exc):
                raise _LoginRefused(described_error("POP sign-in failed: invalid credentials", OSError())) from None
            if isinstance(exc, poplib.error_proto):
                raise KeyError(_CHANGED) from None
            if isinstance(exc, OSError):
                hints = {socket.gaierror: "Server name not found", TimeoutError: "Connection timed out",
                         ssl.SSLError: "TLS failed", ssl.SSLCertVerificationError: "Certificate verification failed",
                         ConnectionRefusedError: "Connection refused. Check the port"}
                raise type(exc)(hints.get(type(exc), "POP connection interrupted")) from None
            if isinstance(exc, MailHostRefused):
                raise
            raise KeyError("Invalid POP sign-in details") from None

    def _locked(self, operation, arg, stopped=None):
        if not self._lock.acquire(timeout=30):  # Reads of one mailbox take turns.
            raise KeyError("The mailbox is busy. Please try again.")
        try:
            if not stopped or not stopped.is_set():
                return operation(arg)
        finally:
            self._lock.release()

    def _parse_msg(self, lines: list[bytes], mid: str) -> EmailMessage:
        return parse_mail(b"\r\n".join(lines), mid, "INBOX", self.name)

    async def list_messages(self, query: ListQuery) -> list[EmailMessage]:
        return await asyncio.to_thread(self._locked, self._list, query)

    def _list(self, query: ListQuery) -> list[EmailMessage]:
        # POP has no folders — always INBOX semantics
        limit = max(1, min(50, int(query.limit or 20)))
        offset = max(0, int(query.offset or 0))
        retries = 0
        M = self._pop()
        try:
            _count, _size = M.stat()
            ids = _ids(M) or {}
            duplicates = {key for key, count in Counter(ids.values()).items() if count > 1}
            # POP message numbers 1..n (oldest first typically)
            nums = list(range(1, int(_count) + 1))
            nums = list(reversed(nums))  # newest first
            page = nums[offset : offset + limit]
            out: list[EmailMessage] = []
            q = (query.query or "").strip().lower()
            for n in page:
                if M is None:
                    out.append(EmailMessage(f"preview-{n}", "Preview unreadable", ""))
                    continue
                try:
                    # TOP: headers + few body lines for snippet
                    _resp, lines, _octets = M.top(n, 20)
                    mid = ids.get(n, f"preview-{n}")
                    if mid in duplicates:
                        mid = f"duplicate-{n}"
                    m = self._parse_msg(lines, mid)
                    if q:
                        hay = f"{m.subject} {m.from_addr} {m.snippet}".lower()
                        if q not in hay:
                            continue
                    out.append(m)
                except Exception as exc:
                    out.append(EmailMessage(f"preview-{n}", "Preview unreadable", ""))
                    if isinstance(exc, (poplib.error_proto, OSError)) and not _refused(exc):
                        M.close()
                        M = None
                        if str(exc) != "line too long":
                            raise KeyError(_CHANGED) from None
                        if retries < 3 and n != page[-1]:
                            retries += 1
                            M = self._pop()
                            if (_ids(M) or {}) != ids:
                                raise KeyError(_CHANGED)
            if M and M.stat() != (_count, _size):
                raise KeyError(_CHANGED)
            return out
        except (poplib.error_proto, OSError, ValueError, IndexError):
            if M is None:
                raise
            M.close()
            M = None
            raise KeyError(_CHANGED) from None
        finally:
            if M:
                with suppress(poplib.error_proto, OSError):
                    M.quit()

    async def get_message(self, message_id: str) -> EmailMessage:
        return await asyncio.to_thread(self._locked, self._get, message_id)

    def _get(self, message_id: str) -> EmailMessage:
        M = self._pop()
        complete = False
        try:
            n = _number(M, message_id)
            _resp, lines, _octets = M.retr(n)
            complete = True
            return self._parse_msg(lines, message_id)
        except (poplib.error_proto, OSError, ValueError) as exc:
            reason = "POP line too long to read" if str(exc) == "line too long" else "Could not read POP mail"
            raise KeyError(described_error(reason, OSError())) from None
        finally:
            with suppress(poplib.error_proto, OSError):
                M.quit() if complete else M.close()

    async def _original(self, mid: str) -> EmailMessage:
        try:
            return await self.get_message(mid)
        except (KeyError, _LoginRefused, OSError, ValueError) as exc:
            raise NotSent(str(exc)) from None

    async def send(self, req: SendRequest) -> SendResult:
        msg = await compose(req, self.address, self._original)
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
        stopped = threading.Event()
        try:
            await asyncio.to_thread(self._locked, self._delete, message_id, stopped)
        finally:
            stopped.set()

    def _delete(self, message_id: str) -> None:
        M = None
        try:
            M = self._pop()
            M.dele(_number(M, message_id))
        except Exception as exc:
            if M is not None:
                with suppress(OSError):
                    M.close()  # Never commit a DELE whose answer was lost.
            if isinstance(exc, KeyError) or (M is None and isinstance(exc, (_LoginRefused, OSError, ValueError))):
                raise ProviderRefused(str(exc)) from None
            raise ProviderRefused(described_error("POP deletion refused", OSError())) from None
        try:
            M.quit()
        except (poplib.error_proto, OSError):
            with suppress(OSError):
                M.close()
            raise OSError("POP deletion unconfirmed") from None

    async def categorize(self, req: CategorizeRequest) -> None:
        raise ProviderRefused("POP has no read marks, stars, labels or folders")
