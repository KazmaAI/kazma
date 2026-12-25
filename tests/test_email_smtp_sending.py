"""A mail that goes by a mail server (an IMAP or a POP account) is told as it
ended there.

A mail server answers person by person and breaks off when it likes: a mail
one of two people never got was called sent to both, a mail it had taken was
called an error (and sent again), and a slow server stopped all of Kazma.

``email_send`` runs whole against a real SMTP conversation with a mail server
on this machine (``_smtp_server``), over TLS whose certificate is checked.
"""

from __future__ import annotations

import asyncio
import email

import pytest

from kazma_skills.native.email_manager import tools
from tests._local_certificate import local_certificate
from tests._sent_mail import (
    MAIL,
    ME,
    NAMED,
    WHOLE,
    is_never_sent_again,
    nothing_connected,
    read_mail,
    refused_and_correctable,
    send_from_chat,
)
from tests._smtp_server import SmtpServer


@pytest.fixture(params=["imap", "pop"])
def smtp(request, tmp_path, monkeypatch):
    """The mail server of an IMAP account (STARTTLS) and of a POP account (TLS
    from the first byte): the two backends and both ways in."""
    nothing_connected(monkeypatch)
    tls, trusted = local_certificate(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", trusted)
    with SmtpServer(tls, (ME, "app-password"), tls_first=request.param == "pop") as server:
        server.provider = request.param
        for key, value in {"ADDRESS": ME, "PASSWORD": "app-password", f"{request.param.upper()}_HOST": "127.0.0.1",
                           "SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(server.port),
                           "SMTP_SSL": "1" if server.tls_first else ""}.items():
            monkeypatch.setenv(f"EMAIL_{key}", value)
        yield server


async def test_an_arabic_mail_leaves_whole_to_the_people_named(smtp) -> None:
    said = await tools.email_send(**NAMED, provider=smtp.provider)
    [(envelope, raw)] = smtp.taken
    assert sorted(envelope) == sorted(p.removeprefix("Cc ") for p in WHOLE.people) and read_mail(raw) == WHOLE
    assert "Sent successfully" in said and "omar@example.com" in said
    assert email.message_from_bytes(raw)["Message-ID"] in said, "the mail cannot be found again"


@pytest.mark.parametrize("answers", [{"AUTH": "535 wrong password"}, {"RCPT": "550 no such person"},
                                     {"MAIL TAKEN": "554 refused as spam"}, {"MAIL TAKEN": "451 not now"},
                                     {"MAIL TAKEN": "554 spam", "QUIT": "421 bye"}, {"EHLO": ""}, {"AUTH": ""}],
                         ids=["login", "person", "mail", "later", "a bad goodbye too", "gone at hello", "gone at login"])
async def test_a_mail_the_server_did_not_take_is_not_called_sent(smtp, answers) -> None:
    smtp.answers.update(answers)
    result = await send_from_chat({**MAIL, "provider": smtp.provider})
    refused_and_correctable(result)
    assert next(iter(answers.values()))[:3] in result["content"], "why the server refused it is lost"
    assert not smtp.taken


async def test_a_mail_no_server_was_reached_for_is_not_sent(smtp, monkeypatch) -> None:
    """Said "may have been sent", the owner looks for a mail that never left."""
    waits = []

    def no_answer(address, timeout, *rest):
        waits.append(timeout)
        raise TimeoutError("timed out")

    with monkeypatch.context() as slow:
        slow.setattr("kazma_core.security.ssrf_mail.socket.create_connection", no_answer)
        refused_and_correctable(await send_from_chat({**MAIL, "provider": smtp.provider}))
    assert waits == [30], "a server that never answers held the mail for ever"
    monkeypatch.setenv("EMAIL_SMTP_PORT", "no number")
    refused_and_correctable(await send_from_chat({**MAIL, "provider": smtp.provider}, "call-2"))


async def test_a_server_that_is_not_who_it_says_gets_no_password(smtp, monkeypatch) -> None:
    """The password goes only to a server whose certificate is trusted."""
    monkeypatch.delenv("SSL_CERT_FILE")
    refused_and_correctable(await send_from_chat({**MAIL, "provider": smtp.provider}))
    assert not smtp.logins and not smtp.taken


async def test_a_server_that_offers_no_tls_gets_no_password(smtp) -> None:
    smtp.answers["EHLO"] = "250-here\r\n250 AUTH PLAIN"
    await send_from_chat({**MAIL, "provider": smtp.provider})
    assert smtp.logins == (1 if smtp.tls_first else 0), "the password went in the clear"


async def test_a_draft_no_mailbox_kept_is_not_called_saved(smtp, monkeypatch) -> None:
    """POP has no drafts, and this IMAP server cannot be reached."""
    def closed(*args, **kwargs):
        raise ConnectionRefusedError("closed")

    monkeypatch.setattr("kazma_skills.native.email_manager.backends.imap_smtp.CheckedIMAP4_SSL", closed)
    refused_and_correctable(await send_from_chat({**MAIL, "action": "draft", "provider": smtp.provider}))
    assert not smtp.arrived


async def test_a_person_the_server_refused_is_named(smtp) -> None:
    """One of the three did not get it, and Kazma said all did."""
    smtp.unknown = {"omar@example.com"}
    said = (await send_from_chat({**NAMED, "provider": smtp.provider}))["content"]
    [(envelope, _)] = smtp.taken
    assert envelope == ["mona@example.com", "boss@example.com"]
    assert "successfully" not in said and "NOT sent to: omar@example.com" in said
    assert said.count("omar@example.com") == 1, "the one refused is also named as sent to"


async def test_a_mail_taken_before_a_broken_goodbye_is_sent(smtp) -> None:
    """The server took the mail and then answered QUIT badly: called an error,
    the mail would be sent a second time."""
    smtp.answers["QUIT"] = "421 closing now"
    result = await send_from_chat({**MAIL, "provider": smtp.provider})
    assert "Sent successfully" in result["content"] and not result.get("is_error")
    assert len(smtp.taken) == 1


@pytest.mark.parametrize("said", ["", "queued, thanks", "251 passed on"], ids=["cut", "unreadable", "another yes"])
async def test_a_mail_the_server_took_without_a_clear_no_is_never_sent_again(smtp, said) -> None:
    smtp.answers["MAIL TAKEN"] = said  # after the whole mail arrived; "" drops the connection
    await is_never_sent_again({**MAIL, "provider": smtp.provider}, lambda: smtp.arrived)


async def test_a_slow_mail_server_does_not_stop_kazma(smtp) -> None:
    """The server only goes on when the event loop, free meanwhile, tells it to."""
    smtp.go_on.clear()
    sending = asyncio.create_task(tools.email_send(**MAIL, provider=smtp.provider))
    while not smtp.reached.is_set() and not sending.done():
        await asyncio.sleep(0.01)
    smtp.go_on.set()
    assert "Sent successfully" in await sending
    assert smtp.told_to_go_on, "the event loop stood still while the mail server was slow"
