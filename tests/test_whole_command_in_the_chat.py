"""An approval card keeps the last private answer of Slack for itself, and a file goes to the thread it belongs to.

What can go wrong for the owner: a request that waits for an answer, and no card that asks for it. The real card and
senders run; only the chat apps are stand-ins."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from kazma_gateway.adapters.slack_commands import keeping_an_answer
from kazma_gateway.agent_handler import hitl, whole_command
from kazma_gateway.agent_handler.store import _build_target_id
from kazma_gateway.gateway import Attachment, OutboundMessage
from tests import test_chat_app_cards_arrive as arrive
from tests.test_chat_approval_card_shows_the_call import apps, chat  # noqa: F401 -- the fixtures


def _card(command: str, gate: str = "gate-1") -> dict:
    return {"tool": "shell_exec", "args": {"command": command}, "card_lang": "ar", "interrupt_id": gate}


def _offers(app: str, body: dict) -> list[str]:
    return [b.split(":")[1] for b in (body.get("buttons", []) if app == "whatsapp" else arrive.buttons(app, body))]


def _send(chat, app: str, payload: dict, **place: str) -> list[dict]:  # noqa: F811
    place = {**chat.place(app), **place}
    assert asyncio.run(whole_command.send_card(chat.manager, app, _build_target_id(app, place), payload, "t", place))
    return chat.got(app)


@pytest.fixture
def files(chat, apps, monkeypatch) -> SimpleNamespace:  # noqa: F811
    """The files each app is ``sent``, and where Slack ``shared`` them; with ``refused`` the apps take none."""
    files, usual = SimpleNamespace(sent=[], shared=[], refused=False), apps.answer

    async def answer(request: httpx.Request) -> httpx.Response:
        raw, path = await request.aread(), request.url.path
        if "getUploadURL" in path:
            return httpx.Response(200, json={"ok": True, "upload_url": "https://files.slack.com/upload/x", "file_id": "F1"})
        if "completeUpload" in path:
            files.shared.append(json.loads(raw))
        elif b"filename=" in raw:
            files.sent.append(raw)
        else:
            return await usual(request)
        return httpx.Response(403 if files.refused else 200, json={"ok": True, "result": {"message_id": 1}, "id": "1"})

    monkeypatch.setattr(apps, "answer", answer)
    return files


@pytest.mark.parametrize("refused", [False, True])
def test_a_file_goes_to_the_slack_thread_of_its_message(chat, files, refused):  # noqa: F811
    place, files.refused = {**chat.place("slack"), "thread_ts": "111.222"}, refused
    message = OutboundMessage(_build_target_id("slack", place), "", context_metadata=place,
                              attachments=[Attachment("file", "text/plain", "a.txt", "خطوة".encode())])
    assert asyncio.run(chat.manager.send(message)) is not refused
    assert refused or ("خطوة".encode() in files.sent[0], files.shared[0]["thread_ts"]) == (True, "111.222")


def test_the_last_private_slack_answer_is_the_cards(chat, monkeypatch):  # noqa: F811
    """Another message of Kazma answers the same command while its card is being made."""
    slack, place, usual = chat.manager.adapter_named("slack"), {**chat.place("slack"), "native_reply_id": "k"}, hitl._build_approval_prompt
    slack._http, other = httpx.AsyncClient(), OutboundMessage(_build_target_id("slack", place), "يعمل", context_metadata=place)
    private = slack._native_replies.put("k", "https://hooks.slack.com/x", "", place["user_id"], place["channel_id"])
    private.sent, took = 4, []

    def made(*args: object, **more: object) -> dict:
        took.append(asyncio.run(slack.send(other)))
        return usual(*args, **more)

    monkeypatch.setattr(hitl, "_build_approval_prompt", made)
    bodies = _send(chat, "slack", _card("ls"), native_reply_id="k")
    assert (took, [_offers("slack", body)[:1] for body in bodies], private.kept) == ([False], [["approve"]], 0)
    with keeping_an_answer(slack, {"native_reply_id": "ended"}) as left:
        assert left == 0
