"""The mail Kazma writes itself, and how a send that failed ended.

One copy for every backend that writes a whole mail, and one answer to "did
it go?" for the ``email_send`` tool and the invitation's mail. Each backend
had its own, and each forwarded an empty mail, called sent, when the original
could not be read (2026-12).
"""

from __future__ import annotations

import logging
import smtplib
import socket
import ssl
from collections.abc import Awaitable, Callable
from email.message import EmailMessage as WrittenMail

from kazma_skills.native.email_manager.models import (
    EmailMessage,
    NotSent,
    ProviderRefused,
    SendRequest,
    SignInLost,
)

logger = logging.getLogger(__name__)

__all__ = ["compose", "outcome_of"]

#: What smtplib raises for what the server refused to take.
_SMTP_REFUSED = (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError,
                 smtplib.SMTPHeloError, smtplib.SMTPNotSupportedError)
#: No connection was made, so nothing left.
_NO_CONNECTION = (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError, smtplib.SMTPConnectError)


def outcome_of(exc: BaseException) -> tuple[str, str]:
    """What *exc* from a send says of the mail: ``(state, reason)``. Only
    what is sure is ``not_sent``; anything else is ``unknown``: it may have
    arrived, so nothing sends it again by itself (section 30 G)."""
    import httpx
    from kazma_core.security.ssrf import SSRFError
    from kazma_skills.native.email_manager.router import EmailNotConnectedError

    if isinstance(exc, EmailNotConnectedError):
        return "not_sent", "not_connected"
    if isinstance(exc, (SignInLost, smtplib.SMTPAuthenticationError)):
        return "not_sent", "sign_in_lost"
    if isinstance(exc, (ProviderRefused, *_SMTP_REFUSED)):
        return "not_sent", "refused"
    if isinstance(exc, (*_NO_CONNECTION, SSRFError, httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return "not_sent", "no_connection"
    return "unknown", ""


async def compose(req: SendRequest, sender: str,
                  read: Callable[[str], Awaitable[EmailMessage]]) -> WrittenMail:
    """*req* as a whole mail from *sender*; *read* fetches the mail it
    answers or forwards. Raises :class:`NotSent` for one that cannot be
    written, before anything leaves."""
    if not req.to and req.action != "draft":
        raise NotSent("`to` is required: this mailbox sends only to the addresses named.")
    subject, body = req.subject, req.body
    if req.action in ("reply", "forward") and req.message_id:
        mark = "Re" if req.action == "reply" else "Fwd"
        try:
            original = await read(req.message_id)
        except Exception as exc:  # noqa: BLE001 -- whatever stopped it, there is nothing to forward
            if req.action == "forward":
                raise NotSent(f"The mail to forward could not be read, so nothing was sent ({exc}).") from exc
            logger.info("[email] the mail a reply answers could not be read; it keeps the subject given")
        else:
            if not subject.lower().startswith(f"{mark.lower()}:"):
                subject = f"{mark}: {original.subject}"
            if req.action == "forward":
                body = f"{req.body}\n\n---------- Forwarded message ----------\n{original.body}"
    mail = WrittenMail()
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
