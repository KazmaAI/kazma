"""The mail Kazma writes itself, and how a send that failed ended: one copy for
every backend, for ``email_send`` and for the invitation's mail. Each backend
forwarded an empty mail, called sent, when it could not read the original (2026-12)."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import socket
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.message import EmailMessage as WrittenMail
from email.utils import parseaddr
from typing import Any

from kazma_skills.native.email_manager.models import (
    EmailMessage,
    NotSent,
    ProviderRefused,
    SendRequest,
    SendResult,
    SignInLost,
)
from kazma_skills.native.email_manager.written_mail import new_mail

logger = logging.getLogger(__name__)

__all__ = ["compose", "outcome_of", "send_by_smtp"]

#: What smtplib raises for what the server refused to take.
_SMTP_REFUSED = (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError,
                 smtplib.SMTPHeloError, smtplib.SMTPNotSupportedError)
#: No connection was made, so nothing left.
_NO_CONNECTION = (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError, smtplib.SMTPConnectError)


def outcome_of(exc: BaseException) -> tuple[str, str]:
    """What *exc* from a send says of the mail: ``(state, reason)``. Only what is sure is
    ``not_sent``; else ``unknown``: it may have arrived, so nothing repeats it (section 30 G)."""
    import httpx
    from kazma_core.security.ssrf import SSRFError
    from kazma_skills.native.email_manager.router import EmailNotConnectedError

    if isinstance(exc, EmailNotConnectedError):
        return "not_sent", "not_connected"
    if isinstance(exc, (SignInLost, smtplib.SMTPAuthenticationError)):
        return "not_sent", "sign_in_lost"
    if isinstance(exc, smtplib.SMTPDataError) and not 400 <= exc.smtp_code < 600:
        return "unknown", ""  # the whole mail arrived, and the answer was no clear no
    if isinstance(exc, (ProviderRefused, *_SMTP_REFUSED)):
        return "not_sent", "refused"
    if isinstance(exc, (*_NO_CONNECTION, SSRFError, httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return "not_sent", "no_connection"
    return "unknown", ""


async def compose(req: SendRequest, sender: str,
                  read: Callable[[str], Awaitable[EmailMessage]]) -> WrittenMail:
    """*req* as a whole mail from *sender*; *read* fetches the mail it answers or forwards.
    Raises :class:`NotSent` for one that cannot be written, before anything leaves."""
    if not req.to and req.action != "draft":
        raise NotSent("`to` is required: this mailbox sends only to the addresses named.")
    subject, body = req.subject, req.body
    if req.action in ("reply", "forward") and req.message_id:
        mark = "Re" if req.action == "reply" else "Fwd"
        try:
            original = await read(req.message_id)
        except NotSent:
            raise  # The backend requires a verified original even for a reply.
        except Exception as exc:  # noqa: BLE001 -- whatever stopped it, there is nothing to forward
            if req.action == "forward":
                raise NotSent(f"The mail to forward could not be read, so nothing was sent ({exc}).") from exc
            logger.info("[email] the mail a reply answers could not be read; it keeps the subject given")
        else:
            if not subject.lower().startswith(f"{mark.lower()}:"):
                subject = f"{mark}: {original.subject}"
            if req.action == "forward":
                body = f"{req.body}\n\n---------- Forwarded message ----------\n{original.body}"
    mail = new_mail()
    try:
        if sender:
            mail["From"] = sender
        mail["To"] = ", ".join(req.to)
        if req.cc:
            mail["Cc"] = ", ".join(req.cc)
        # A long subject arrives folded over lines; a header holds one.
        mail["Subject"] = " ".join(line.strip() for line in subject.splitlines())
        mail.set_content(body, subtype="html" if req.body_format == "html" else "plain")
    except ValueError as exc:
        raise NotSent(f"The mail could not be written: {exc}") from exc
    return mail


async def send_by_smtp(account: Any, mail: WrittenMail, to: list[str], *, plain: Any, secure: Any) -> SendResult:
    """Hand *mail* to *account*'s mail server, off the event loop; *plain* and
    *secure* are the checked clients (``ssrf_mail``)."""
    return await asyncio.to_thread(_hand_over, account, mail, to, plain, secure)


def _hand_over(account: Any, mail: WrittenMail, to: list[str], plain: Any, secure: Any) -> SendResult:
    """The server's answer to the mail decides. A goodbye that fails after it
    took the mail does not unsend it (told as an error, the mail was sent
    again), and whom it refused while it took it for the others is named."""
    if "Date" not in mail:
        mail["Date"] = datetime.now(UTC)
    context = ssl.create_default_context()
    host, port = account.smtp_host, int(account.smtp_port)
    refused: list[str] | None = None
    failed: Exception | None = None
    handing_over = False
    try:
        with (plain(host, port, timeout=30) if account.smtp_starttls
              else secure(host, port, context=context, timeout=30)) as server:
            try:
                if account.smtp_starttls:
                    server.ehlo()
                    server.starttls(context=context)
                server.login(account.address, account.password)
                handing_over = True
                refused = list(server.send_message(mail))
            except Exception as exc:  # noqa: BLE001 -- raised below, past what the goodbye says
                failed = exc
    except Exception as exc:  # noqa: BLE001 -- raised below
        failed = failed or exc
    if refused is None:
        if not handing_over and outcome_of(failed)[0] == "unknown":
            raise smtplib.SMTPConnectError(-1, f"no mail was handed over: {type(failed).__name__}") from failed
        raise failed
    if failed:
        logger.info("[email] the mail server took the mail and then broke off")
    taken = [person for person in to if parseaddr(person)[1] not in refused]
    return SendResult(ok=True, message_id=str(mail["Message-ID"] or ""), not_sent_to=refused,
                      detail=f"Sent via SMTP to {', '.join(taken)}")
