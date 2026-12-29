"""An Arabic subject and name leave whole. Python before 3.13 folds a long header between two words and drops the space
there ("القادم مع" left as "القادممع"). The mails of every backend are read here as the mail standard says (RFC 2047),
not with Python's own reader, which has faults of its own."""

from __future__ import annotations

import base64
import json
import quopri
import re
from datetime import UTC, datetime
from email import message_from_string
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from unittest.mock import MagicMock, patch

import httpx
import pytest

from kazma_skills.native.email_manager.backends.gmail_api import GmailApiBackend
from kazma_skills.native.email_manager.backends.imap_smtp import ImapSmtpBackend
from kazma_skills.native.email_manager.backends.pop_smtp import PopSmtpBackend
from kazma_skills.native.email_manager.models import SendRequest

WORDS = "موعد الاجتماع القادم مع فريق المشروع في مدينة الكويت يوم الأحد الساعة العاشرة صباحًا (Q4) report".split()
#: Where a line breaks depends on every word before it, so each word comes first once.
TURNED = [" ".join(WORDS[i:] + WORDS[:i]) for i in range(len(WORDS))]


def _read(raw: str, name: str) -> str:
    """One header as any mail program reads it: unfold, join neighbouring encoded words, decode each by itself."""
    text = re.search(rf"(?ms)^{name}:(.*?)\r?\n(?![ \t])", raw)[1]
    text = re.sub(r"(\?=)\s+(?==\?)", r"\1", re.sub(r"\r?\n(?=[ \t])", "", text))

    def told(word: re.Match[str]) -> str:
        how, said = word[1].lower(), word[2]
        return (base64.b64decode(said) if how == "b" else quopri.decodestring(said.replace("_", " "))).decode()

    return re.sub(r"(?i)=\?utf-8\?([bq])\?([^?]*)\?=", told, text).strip()


def _headers(raw: bytes) -> str:
    return re.split(rb"(?<=\n)\r?\n", raw)[0].decode("ascii")


async def _by_gmail(mail: SendRequest) -> str:
    sent: list[bytes] = []

    async def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["raw"])
        return httpx.Response(200, json={"id": "new"})

    real = httpx.AsyncClient
    with patch.object(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer))):
        await GmailApiBackend(access_token="demo-access", email_address="me@example.com").send(mail)
    return _headers(base64.urlsafe_b64decode(sent[0] + "=="))


def _by_smtp(module: str, backend) -> object:
    async def send(mail: SendRequest) -> str:
        with patch(f"kazma_skills.native.email_manager.backends.{module}.CheckedSMTP") as smtp:
            server = smtp.return_value.__enter__.return_value = MagicMock()
            await backend.send(mail)
        written: EmailMessage = server.send_message.call_args.args[0]
        return _headers(written.as_bytes(policy=written.policy.clone(linesep="\r\n")))  # as smtplib hands it over
    return send


WHO = {"address": "me@example.com", "password": "demo", "smtp_host": "smtp.example.com"}


@pytest.mark.parametrize("send", [_by_gmail,
                                  _by_smtp("imap_smtp", ImapSmtpBackend(name="imap", imap_host="i.example.com", **WHO)),
                                  _by_smtp("pop_smtp", PopSmtpBackend(name="pop", pop_host="p.example.com", **WHO))],
                         ids=["gmail", "imap", "pop"])
async def test_a_long_arabic_subject_and_names_leave_whole(send) -> None:
    for subject in TURNED:
        names = [" ".join(subject.split()[:5]), 'Omar "OA" Ali, M', "عمر, omar@evil.example " + subject[:40].strip()]
        to = [f'"{name.replace(chr(34), chr(92) + chr(34))}" <p{i}@example.com>' for i, name in enumerate(names)]
        raw = await send(SendRequest(action="send", to=to, cc=[to[0]], subject=subject, body="مرحبًا"))
        assert _read(raw, "Subject") == subject
        named = re.split(r"<p\d@example\.com>,?", _read(raw, "To") + _read(raw, "Cc"))
        assert [re.sub(r'^"|"$', "", one.strip()).replace("\\", "") for one in named] == [*names, names[0], ""]
        assert re.findall(r"<(p\d@[^>]*)>", raw) == [f"p{i}@example.com" for i in (0, 1, 2, 0)]
        assert max(map(len, raw.splitlines())) <= 78


@pytest.mark.parametrize("send", [
    _by_smtp("imap_smtp", ImapSmtpBackend(name="imap", imap_host="i.example.com", **WHO)),
    _by_smtp("pop_smtp", PopSmtpBackend(name="pop", pop_host="p.example.com", **WHO)),
], ids=["imap", "pop"])
@pytest.mark.parametrize("subject", ["Meeting", "موعد الاجتماع"])
async def test_smtp_mail_has_one_date(send, subject: str) -> None:
    when = datetime(2026, 12, 29, 6, 10, 30, tzinfo=UTC)
    with patch("kazma_skills.native.email_manager.outgoing.datetime", create=True) as clock:
        clock.now.side_effect = when.astimezone
        raw = await send(SendRequest(action="send", to=["p@example.com"], subject=subject, body="x"))

    dates = message_from_string(raw).get_all("Date", [])
    assert len(dates) == 1
    assert parsedate_to_datetime(dates[0]) == when
    assert _read(raw, "Subject") == subject


async def test_smtp_preserves_an_existing_date() -> None:
    written = EmailMessage()
    written["Date"] = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    send = _by_smtp("imap_smtp", ImapSmtpBackend(name="imap", imap_host="i.example.com", **WHO))
    with patch("kazma_skills.native.email_manager.outgoing.new_mail", return_value=written):
        raw = await send(SendRequest(action="send", to=["p@example.com"], subject="Meeting", body="x"))
    assert message_from_string(raw).get_all("Date") == ["Fri, 02 Jan 2026 03:04:05 +0000"]


async def test_a_header_in_english_is_written_as_before() -> None:
    raw = await _by_gmail(SendRequest(action="send", to=["Mona <p0@example.com>"], subject="Meeting", body="x"))
    assert "Subject: Meeting\n" in raw and "To: Mona <p0@example.com>\n" in raw
