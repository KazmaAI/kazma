"""A mail Kazma sends by Gmail or Outlook reaches the people named, once, and
Kazma says what happened: outside Kazma nothing can be undone. A cut in the
connection is the hard case: the mail may have left, so it is not sent again.

``email_send`` runs whole, inside the tool registry and the effect journal; only
Google's and Microsoft's HTTP answers are stand-ins, and every request is read."""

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
        return [(r.url.host + r.url.raw_path.decode(), json.loads(r.content)) for r in self.asked if r.method == "POST"]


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
    return {mark + person["emailAddress"]["address"]: person["emailAddress"].get("name", "")
            for mark, field in (("", "toRecipients"), ("Cc ", "ccRecipients")) for person in message.get(field, [])}


def _left(sent: dict[str, Any]) -> Left:
    """One mail as Gmail (written out) or Outlook (field by field) is given it."""
    if "raw" in sent:
        return read_mail(base64.urlsafe_b64decode(sent["raw"] + "=="))
    return Left(_people(sent), sent["subject"], sent["body"]["content"], sent["body"]["contentType"].lower())


def _by_gmail(web: Web) -> list[Left]:
    return [_left(sent) for path, sent in web.posts() if path == "gmail.googleapis.com/gmail/v1/users/me/messages/send"]


def _by_outlook(web: Web) -> list[Left]:
    return [_left(sent["message"]) for path, sent in web.posts() if path == "graph.microsoft.com/v1.0/me/sendMail"]


SENDS = pytest.mark.parametrize(("provider", "send"), [("gmail", "messages/send"), ("microsoft", "sendMail")])
ORIGINAL = {"id": "m1", "payload": {"headers": [{"name": "Subject", "value": SUBJECT}],
                                    "body": {"data": base64.urlsafe_b64encode(BODY.encode()).decode().rstrip("=")}}}
LEAVES = pytest.mark.parametrize(("provider", "left"), [("gmail", _by_gmail), ("microsoft", _by_outlook)])


@LEAVES
@pytest.mark.parametrize("kind", ["text", "html"])
async def test_an_arabic_mail_leaves_whole_to_the_people_named(web, provider, left, kind) -> None:
    said = await tools.email_send(**NAMED, body_format=kind, provider=provider)
    assert left(web) == [WHOLE._replace(kind=kind)]
    assert "Sent successfully" in said and "omar@example.com" in said


@pytest.mark.parametrize("to", ['"Ali, M" <mona@example.com>, omar@example.com', "mona@example.com; omar@example.com",
                                ["mona@example.com <mona@example.com>", "omar@example.com"]], ids=[",", ";", "list"])
@LEAVES
async def test_everyone_named_gets_it_however_written(web, provider, left, to) -> None:
    await tools.email_send(**{**MAIL, "to": to}, provider=provider)
    assert list(left(web)[0].people) == ["mona@example.com", "omar@example.com"]


@pytest.mark.parametrize("person", ["Ali, Mona <mona@example.com>", "mona@example.com omar@example.com",
                                    "mona@example.com\nBcc: omar@example.com"], ids=["parted", "two", "line break"])
@pytest.mark.parametrize(("provider", "field"), [("gmail", "to"), ("microsoft", "to"), ("microsoft", "cc")])
async def test_a_person_without_one_address_stops_the_mail(web, provider, field, person) -> None:
    refused_and_correctable(await send_from_chat({**MAIL, field: person, "provider": provider}))
    assert not web.asked


@pytest.mark.parametrize(("provider", "where"), [("gmail", "/v1/users/me/drafts"), ("microsoft", "/v1.0/me/messages")])
async def test_a_draft_is_kept_and_not_sent(web, provider, where) -> None:
    said = await tools.email_send(**MAIL, action="draft", provider=provider)
    [(path, kept)] = web.posts()
    assert path.endswith(where) and _left(kept.get("message", kept)) == Left({"mona@example.com": ""}, SUBJECT, BODY)
    assert "Draft saved" in said and "Sent" not in said


async def test_a_reply_goes_to_the_people_the_card_named(web) -> None:
    """Untold, Outlook answers whoever wrote the original: the card had said Mona."""
    reply = {"to": "منى <mona@example.com>", "cc": "boss@example.com", "body": BODY, "action": "reply",
             "message_id": "AAMk/1="}
    people = {"mona@example.com": "منى", "Cc boss@example.com": ""}
    await tools.email_send(**reply, provider="microsoft")
    [(path, sent)] = web.posts()
    assert path == "graph.microsoft.com/v1.0/me/messages/AAMk%2F1%3D/reply" and sent["comment"] == BODY
    assert _people(sent["message"]) == people
    web.answers["GET /gmail"] = httpx.Response(200, json=ORIGINAL)
    await tools.email_send(**reply, provider="gmail")
    await tools.email_send(**reply, subject="Re:\nموعد", provider="gmail")
    web.answers["GET /gmail"] = httpx.Response(404)  # the original is gone: the subject given stands
    await tools.email_send(**reply, subject="موعد", provider="gmail")
    assert _by_gmail(web) == [Left(people, subject, BODY) for subject in (f"Re: {SUBJECT}", "Re: موعد", "موعد")]


async def test_a_forward_reaches_everyone_named_with_its_mail(web) -> None:
    forward = {"to": "mona@example.com", "cc": "boss@example.com", "body": "للاطلاع", "action": "forward",
               "message_id": "m1"}
    await tools.email_send(**forward, provider="microsoft")
    [(path, sent)] = web.posts()
    assert path == "graph.microsoft.com/v1.0/me/messages/m1/forward" and sent["comment"] == "للاطلاع"
    # Outlook refuses a forward that names its people in both places.
    assert (_people(sent), _people(sent["message"])) == ({"mona@example.com": ""}, {"Cc boss@example.com": ""})
    web.answers["GET /gmail"] = httpx.Response(200, json=ORIGINAL)
    await tools.email_send(**forward, provider="gmail")
    assert _by_gmail(web) == [Left({"mona@example.com": "", "Cc boss@example.com": ""}, f"Fwd: {SUBJECT}",
                                   f"للاطلاع\n\n---------- Forwarded message ----------\n{BODY}")]


@pytest.mark.parametrize("answer_to_read", [httpx.Response(404), httpx.Response(503), httpx.ReadTimeout("slow")])
async def test_a_forward_without_its_mail_is_not_sent(web, answer_to_read) -> None:
    """The original could not be read, and an empty mail went out as "Sent"."""
    web.answers["GET /gmail"] = answer_to_read
    refused_and_correctable(await send_from_chat({**MAIL, "action": "forward", "message_id": "m1", "provider": "gmail"}))
    assert not web.posts()


@pytest.mark.parametrize("missing", ["to", "message_id"])
async def test_a_forward_names_its_mail_and_who_gets_it(web, missing) -> None:
    forward = {**MAIL, "action": "forward", "message_id": "m1", "provider": "microsoft", missing: " "}
    assert f"`{missing}` is required" in (await send_from_chat(forward))["content"]
    assert not web.asked


@pytest.mark.parametrize("status", [401, 403, 429])
@SENDS
async def test_a_mail_the_provider_refused_is_not_called_sent(web, provider, send, status) -> None:
    web.answers[send] = httpx.Response(status, json={"error": {"message": "no"}})
    refused_and_correctable(await send_from_chat({**MAIL, "provider": provider}))
    assert len(web.asked) == 1, "a refused mail was sent again by itself"
    web.answers.clear()  # nothing left, so the corrected call may go
    assert "Sent successfully" in (await send_from_chat({**MAIL, "provider": provider}, "call-2"))["content"]


@pytest.mark.parametrize("end", [httpx.Response(500), httpx.Response(504), httpx.WriteTimeout("half way"),
                                 httpx.ReadTimeout("slow"), httpx.ReadError("reset"), httpx.RemoteProtocolError("cut")])
@SENDS
async def test_a_mail_that_may_have_left_is_never_sent_again(web, provider, send, end) -> None:
    web.answers[send] = end
    await is_never_sent_again({**MAIL, "provider": provider}, lambda: len(web.asked))
    said = await tools.email_send(**MAIL, provider=provider)
    assert said.startswith("Error:") and "may have been sent" in said
