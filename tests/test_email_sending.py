"""A mail Kazma sends by Gmail or Outlook reaches the people named, once, and
Kazma says what happened: outside Kazma nothing can be undone. A cut in the
connection is the hard case: the mail may have left, so it is not sent again.

``email_send`` runs whole, inside the tool registry and the effect journal where
they matter; only Google's and Microsoft's HTTP answers are stand-ins, and every
request that would leave is read."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from kazma_skills.native.email_manager import tools
from tests._sent_mail import (BODY, MAIL, ME, NAMED, SUBJECT, WHOLE, Left, is_never_sent_again, nothing_connected,
                              read_mail, refused_and_correctable, send_from_chat)
from tests._tool_answer import answer


@dataclass
class Web:
    """Gmail and Outlook: every request kept, and answered by the first of
    ``answers`` whose words are in its line, else as the service does."""

    asked: list[httpx.Request] = field(default_factory=list)
    answers: dict[str, httpx.Response | Exception] = field(default_factory=dict)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        assert request.headers["Authorization"] == "Bearer demo-access"
        for words, said in self.answers.items():
            if words in f"{request.method} {request.url.path}":
                if isinstance(said, Exception):
                    raise said
                return said
        return httpx.Response(200, json={"id": "new-1"}) if "gmail" in request.url.host else httpx.Response(202)

    def posts(self) -> list[tuple[str, Any]]:
        return [(f"{r.url.host}{r.url.path}", json.loads(r.content)) for r in self.asked if r.method == "POST"]


@pytest.fixture
def web(monkeypatch) -> Web:
    nothing_connected(monkeypatch)
    service, real = Web(), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(service), timeout=5))
    monkeypatch.setenv("EMAIL_GMAIL_ACCESS_TOKEN", "demo-access")
    monkeypatch.setenv("EMAIL_GMAIL_ADDRESS", ME)
    monkeypatch.setenv("EMAIL_MS_ACCESS_TOKEN", "demo-access")
    return service


def _people(message: dict[str, Any]) -> dict[str, str]:
    both = message.get("toRecipients", []) + message.get("ccRecipients", [])
    return {p["emailAddress"]["address"]: p["emailAddress"].get("name", "") for p in both}


def _by_gmail(web: Web) -> list[Left]:
    return [read_mail(base64.urlsafe_b64decode(sent["raw"] + "==")) for path, sent in web.posts()
            if path == "gmail.googleapis.com/gmail/v1/users/me/messages/send"]


def _by_outlook(web: Web) -> list[Left]:
    return [Left(_people(sent["message"]), sent["message"]["subject"], sent["message"]["body"]["content"])
            for path, sent in web.posts() if path == "graph.microsoft.com/v1.0/me/sendMail"]


SENDS = pytest.mark.parametrize(("provider", "send"), [("gmail", "messages/send"), ("microsoft", "sendMail")])
LEAVES = pytest.mark.parametrize(("provider", "left"), [("gmail", _by_gmail), ("microsoft", _by_outlook)])


@LEAVES
async def test_an_arabic_mail_leaves_whole_to_the_people_named(web, provider, left) -> None:
    said = await tools.email_send(**NAMED, provider=provider)
    assert left(web) == [WHOLE]
    assert "Sent successfully" in said and "omar@example.com" in said


@pytest.mark.parametrize("to", ['"Ali, Mona" <mona@example.com>, omar@example.com', "mona@example.com; omar@example.com",
                                ["mona@example.com <mona@example.com>, omar@example.com"]])
@LEAVES
async def test_everyone_named_gets_it_however_written(web, provider, left, to) -> None:
    """A name parted at its comma, or a list parted by ``;``, reached some of them."""
    await tools.email_send(**{**MAIL, "to": to}, provider=provider)
    assert list(left(web)[0].people) == ["mona@example.com", "omar@example.com"]


@pytest.mark.parametrize("person", ["Ali, Mona <mona@example.com>", "mona@example.com omar@example.com",
                                    "mona@example.com\nBcc: omar@example.com"], ids=["parted", "two", "line break"])
@pytest.mark.parametrize(("provider", "field"), [("gmail", "to"), ("microsoft", "to"), ("microsoft", "cc")])
async def test_a_person_without_one_address_stops_the_mail(web, provider, field, person) -> None:
    refused_and_correctable(await send_from_chat({**MAIL, field: person, "provider": provider}))
    assert not web.asked


@pytest.mark.parametrize(("provider", "where"), [("gmail", "gmail.googleapis.com/gmail/v1/users/me/drafts"),
                                                 ("microsoft", "graph.microsoft.com/v1.0/me/messages")])
async def test_a_draft_is_kept_and_not_sent(web, provider, where) -> None:
    said = await tools.email_send(**MAIL, action="draft", provider=provider)
    assert [path for path, _ in web.posts()] == [where]
    assert "Draft saved" in said and "Sent" not in said


async def test_a_reply_goes_to_the_people_the_card_named(web) -> None:
    """Outlook answers the original's sender unless it is told who gets the
    reply: the card said Mona, and the mail went to whoever had written."""
    reply = {"to": "منى <mona@example.com>", "cc": "boss@example.com", "body": BODY, "action": "reply",
             "message_id": "AAMk/1="}
    people = {"mona@example.com": "منى", "boss@example.com": ""}
    await tools.email_send(**reply, provider="microsoft")
    [(path, sent)] = web.posts()
    assert path == "graph.microsoft.com/v1.0/me/messages/AAMk/1=/reply" and sent["comment"] == BODY
    assert _people(sent["message"]) == people

    web.answers["GET /gmail"] = httpx.Response(200, json={
        "id": "m1", "payload": {"headers": [{"name": "Subject", "value": SUBJECT}]}})
    await tools.email_send(**reply, provider="gmail")
    assert _by_gmail(web) == [Left(people, f"Re: {SUBJECT}", BODY)]


async def test_a_forward_reaches_everyone_named_with_its_mail(web) -> None:
    forward = {"to": "mona@example.com", "cc": "boss@example.com", "body": "للاطلاع", "action": "forward",
               "message_id": "m1"}
    people = {"mona@example.com": "", "boss@example.com": ""}
    await tools.email_send(**forward, provider="microsoft")
    [(path, sent)] = web.posts()
    assert path == "graph.microsoft.com/v1.0/me/messages/m1/forward" and sent["comment"] == "للاطلاع"
    assert _people(sent) | _people(sent["message"]) == people

    web.answers["GET /gmail"] = httpx.Response(200, json={"id": "m1", "payload": {
        "headers": [{"name": "Subject", "value": SUBJECT}],
        "body": {"data": base64.urlsafe_b64encode(BODY.encode()).decode().rstrip("=")}}})
    await tools.email_send(**forward, provider="gmail")
    [left] = _by_gmail(web)
    assert (left.people, left.subject) == (people, f"Fwd: {SUBJECT}")
    assert left.body.startswith("للاطلاع") and left.body.endswith(BODY)


@pytest.mark.parametrize("answer_to_read", [httpx.Response(404), httpx.Response(503), httpx.ReadTimeout("slow")])
async def test_a_forward_without_its_mail_is_not_sent(web, answer_to_read) -> None:
    """The original could not be read, and an empty mail went out as "Sent"."""
    web.answers["GET /gmail"] = answer_to_read
    refused_and_correctable(await send_from_chat({**MAIL, "action": "forward", "message_id": "m1", "provider": "gmail"}))
    assert not web.posts()


@pytest.mark.parametrize("missing", ["to", "message_id"])
async def test_a_forward_names_its_mail_and_who_gets_it(web, missing) -> None:
    forward = {**MAIL, "action": "forward", "message_id": "m1", "provider": "microsoft", missing: ""}
    assert f"`{missing}` is required" in await answer(tools.email_send(**forward))
    assert not web.asked


@pytest.mark.parametrize("status", [401, 403, 429])
@SENDS
async def test_a_mail_the_provider_refused_is_not_called_sent(web, provider, send, status) -> None:
    web.answers[send] = httpx.Response(status, json={"error": {"message": "no"}})
    refused_and_correctable(await send_from_chat({**MAIL, "provider": provider}))
    assert len(web.asked) == 1, "a refused mail was sent again by itself"
    web.answers.clear()  # nothing left, so the corrected call may go
    assert "Sent successfully" in (await send_from_chat({**MAIL, "provider": provider}, "call-2"))["content"]


@pytest.mark.parametrize("end", [httpx.Response(500), httpx.Response(503), httpx.ReadTimeout("no answer"),
                                 httpx.RemoteProtocolError("cut")], ids=["500", "503", "no answer", "cut"])
@SENDS
async def test_a_mail_that_may_have_left_is_never_sent_again(web, provider, send, end) -> None:
    web.answers[send] = end
    await is_never_sent_again({**MAIL, "provider": provider}, lambda: len(web.asked))
    said = await tools.email_send(**MAIL, provider=provider)
    assert said.startswith("Error:") and "may have been sent" in said
