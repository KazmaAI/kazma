"""An Outlook reply reaches the people the approval card named, and nobody else.

Outlook's one-step reply goes to whoever wrote the original, and Microsoft does not say whether people named with it
come instead of that person or as well. So Kazma prepares the reply, reads back whom it would reach, and only then
sends it. The stand-in below keeps drafts as a mailbox does; every request Kazma makes is read."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests._sent_mail import BODY, is_never_sent_again, nothing_connected, refused_and_correctable, send_from_chat

REPLY = {"to": "منى <mona@example.com>", "cc": "boss@example.com", "body": BODY, "action": "reply",
         "message_id": "AAMk/1=", "provider": "microsoft"}
WRITER = {"emailAddress": {"address": "writer@example.com"}}
PEOPLE = ("toRecipients", "ccRecipients", "bccRecipients")


class Outlook:
    """The mailbox: ``drafts`` it holds, ``left`` what was sent. ``ends`` says how a step ends instead."""

    def __init__(self) -> None:
        self.drafts: dict[str, dict[str, Any]] = {}
        self.left: list[dict[str, Any]] = []
        self.ends: dict[str, httpx.Response | Exception] = {}
        self.steps: list[str] = []
        self.keeps_the_writer = False

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().partition("?")[0].removeprefix("/v1.0/me/messages/")
        step = {"PATCH": "people", "GET": "look", "DELETE": "remove"}.get(request.method) or path.rpartition("/")[2]
        self.steps.append(step)
        if end := self.ends.get(step):
            if isinstance(end, Exception):
                raise end
            return end
        if step == "createReply":
            assert path == "AAMk%2F1%3D/createReply"
            self.drafts["new%2F1"] = {"id": "new/1", "toRecipients": [WRITER], "ccRecipients": [], "bccRecipients": [],
                                      "said": json.loads(request.content)["comment"]}
            return httpx.Response(201, json=self.drafts["new%2F1"])
        draft = self.drafts[path.removesuffix("/send")]
        if step == "people":
            draft.update(json.loads(request.content))
            if self.keeps_the_writer:
                draft["toRecipients"] = [WRITER, *draft["toRecipients"]]
            return httpx.Response(200, json={"id": draft["id"]})
        if step == "look":
            return httpx.Response(200, json={field: draft[field] for field in request.url.params["$select"].split(",")})
        if step == "remove":
            self.drafts.clear()
            return httpx.Response(204)
        assert step == "send" and not request.content and request.headers["Content-Length"] == "0"
        self.left.append(self.drafts.pop(path.removesuffix("/send")))
        return httpx.Response(202)

    def reached(self) -> list[list[str]]:
        return [[p["emailAddress"]["address"] for field in PEOPLE for p in mail[field]] for mail in self.left]


@pytest.fixture
def outlook(monkeypatch) -> Outlook:
    nothing_connected(monkeypatch)
    mailbox, real = Outlook(), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(mailbox), timeout=5))
    monkeypatch.setenv("EMAIL_MS_ACCESS_TOKEN", "demo-access")
    return mailbox


async def test_a_reply_reaches_only_the_people_the_card_named(outlook) -> None:
    said = await send_from_chat(REPLY)
    assert "Sent successfully" in said["content"] and "mona@example.com" in said["content"]
    assert outlook.reached() == [["mona@example.com", "boss@example.com"]]
    [mail] = outlook.left
    assert mail["said"] == BODY and mail["toRecipients"][0]["emailAddress"]["name"] == "منى"
    assert not outlook.drafts


async def test_a_reply_that_would_reach_someone_else_too_does_not_leave(outlook) -> None:
    """Were Outlook to add the people named to the writer, the card would have hidden the writer."""
    outlook.keeps_the_writer = True
    said = await send_from_chat(REPLY)
    refused_and_correctable(said)
    assert "writer@example.com" in said["content"]
    assert not outlook.left and not outlook.drafts, "it left, or a half-made reply stayed in Drafts"


async def test_a_reply_names_who_gets_it(outlook) -> None:
    """The card would have named nobody, and the mail went to the writer."""
    said = await send_from_chat({**REPLY, "to": ""})
    refused_and_correctable(said)
    assert "`to` is required" in said["content"] and not outlook.steps


@pytest.mark.parametrize("end", [httpx.Response(403), httpx.Response(503), httpx.ReadTimeout("slow"),
                                 httpx.Response(200, json={}), httpx.Response(200, text="<html>")],
                         ids=["refused", "down", "slow", "empty", "not JSON"])
@pytest.mark.parametrize("step", ["createReply", "people", "look"])
async def test_a_reply_that_could_not_be_prepared_is_not_sent(outlook, step, end) -> None:
    """Nothing has left before the last step, so nothing here "may have been sent"."""
    outlook.ends[step] = end
    refused_and_correctable(await send_from_chat(REPLY))
    assert "send" not in outlook.steps and not outlook.drafts
    outlook.ends.clear()
    assert "Sent successfully" in (await send_from_chat(REPLY, "call-2"))["content"]


async def test_a_reply_outlook_refused_to_send_leaves_no_draft(outlook) -> None:
    outlook.ends |= {"send": httpx.Response(429), "remove": httpx.ReadTimeout("slow")}
    refused_and_correctable(await send_from_chat(REPLY))  # also when the draft could not be removed
    del outlook.ends["remove"]
    outlook.drafts.clear()
    refused_and_correctable(await send_from_chat(REPLY, "call-2"))
    assert not outlook.drafts and not outlook.left


async def test_a_reply_that_may_have_left_is_not_sent_again(outlook) -> None:
    outlook.ends["send"] = httpx.ReadTimeout("slow")
    await is_never_sent_again(REPLY, lambda: outlook.steps.count("send"))
    assert "remove" not in outlook.steps, "the mail may be leaving: Kazma does not touch it"
