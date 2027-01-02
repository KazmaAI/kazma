"""What an approval card cuts arrives whole above it, or the card says that it may not have arrived.

What can go wrong for the owner: the end of a command is missing and nothing says so, the text of one card is read as
another's, or no card comes at all. The real card and senders run; only the chat apps are stand-ins."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from kazma_ui.hitl_gate_bridge import gate_pending_from_payload

from kazma_core.safety import hitl_gates
from kazma_gateway.adapters.platform_callbacks import parse_callback_data
from kazma_gateway.adapters.slack_commands import keeping_an_answer
from kazma_gateway.adapters.whatsapp_api import WhatsAppError
from kazma_gateway.agent_handler import whole_command
from kazma_gateway.agent_handler.store import _build_target_id
from kazma_gateway.approval_words import say_key
from kazma_gateway.chat_outbox import ChatOutbox
from kazma_gateway.gateway import OutboundMessage
from tests import test_chat_app_cards_arrive as arrive
from tests.test_chat_approval_card_shows_the_call import (  # noqa: F401 -- the fixtures
    APPS, HEAD, ODD, ODD_SHOWN, apps, chat, read, whole)


def _command(length: int, name: str = "خطوة") -> str:
    return ("echo" + "".join(f" {name}-{i}" for i in range(length)))[:length - 8] + " النهاية"


def _card(command: str, gate: str = "gate-1") -> dict:
    return {"tool": "shell_exec", "args": {"command": command}, "card_lang": "ar", "interrupt_id": gate}


def _says(app: str, bodies: list[dict], key: str, mark: str = "te-1") -> bool:
    return "".join(say_key(f"gateway.hitl.{key}", "ar", mark=mark).split()) in "".join(read(app, bodies)[0].split())


def _offers(app: str, body: dict) -> list[str]:
    return [b.split(":")[1] for b in (body.get("buttons", []) if app == "whatsapp" else arrive.buttons(app, body))]


def _send(chat, app: str, payload: dict, **place: str) -> list[dict]:  # noqa: F811
    place = {**chat.place(app), **place}

    async def send() -> bool:
        await gate_pending_from_payload({**payload, "thread_id": f"gw-{app}-7"})
        return await whole_command.send_card(chat.manager, app, _build_target_id(app, place), payload, f"gw-{app}-7", place)

    assert asyncio.run(send())
    return chat.got(app)


@pytest.mark.parametrize("length", [20, 6000])
@pytest.mark.parametrize("fault", ["kazma_gateway.agent_handler.whole_command._cut_texts",
    "kazma_core.security.approval_args.covered_notes", "kazma_core.safety.card_notes.text_missing"])
def test_missing_card_text_after_an_earlier_card(chat, monkeypatch, length, fault):  # noqa: F811
    card, missing = _card(_command(length)), whole_command.hitl.NOTE_TEXT["text_missing"]["ar"]
    assert "approve" in _offers("telegram", _send(chat, "telegram", card)[-1])
    with monkeypatch.context() as patch:
        patch.setattr(fault, Mock(side_effect=KeyError("private words")))
        bodies = _send(chat, "telegram", card)
    assert missing in read("telegram", bodies)[0] and _offers("telegram", bodies[-1]) == ["deny"]
    # Only of a long text the card says that it is cut, and when nobody can tell.
    cut = any(_says("telegram", bodies[-1:], key) for key in ("command_cut", "whole_not_confirmed"))
    assert cut == (length > 20 or fault.endswith("_cut_texts"))
    reply = asyncio.run(chat.say("telegram", "/hitl approve gw-telegram-7~gate-1", card))
    assert missing in read("telegram", reply)[0] and hitl_gates.gate_for("gate-1").state == "pending"
    # The next card comes whole: what it offers is taken.
    assert "approve" in _offers("telegram", _send(chat, "telegram", card)[-1])
    reply = asyncio.run(chat.say("telegram", "/hitl approve gw-telegram-7~gate-1", card))
    assert missing not in read("telegram", reply)[0]


@pytest.mark.parametrize("why", ["", "whole_above", "whole_not_confirmed"])
def test_a_cut_command_names_the_page_that_shows_it_whole(monkeypatch, why):
    monkeypatch.setenv("KAZMA_PUBLIC_URL", "https://kazma.example.org")
    said = say_key(f"gateway.hitl.{why}", "ar", mark="te-1") if why else ""
    text = whole_command.hitl._build_approval_prompt(_card(_command(4400)), "t", cut_why=said)["text"]
    assert text.count("https://kazma.example.org/dashboard") == 1 and "".join(said.split()) in "".join(text.split())


@pytest.mark.parametrize("app", APPS)
def test_every_call_the_card_cuts_arrives_whole_above_it(chat, app):  # noqa: F811
    calls = [("shell_exec", {"command": _command(4400)}), ("file_write", {"path": "a.md", "content": "x"}),
             ("http\u202erequest", {"url": "https://example.test/", "body": _command(1100, "b")})]
    bodies, _ident, pressed = chat.card(app, {**_card(""), "tools": [{"name": name, "args": args} for name, args in calls]})
    texts, before = {}, {}
    for head, text in [(HEAD.search(seen)[0], whole(app, [b])) for b in bodies if HEAD.search(seen := read(app, [b])[0])]:
        call = head.split(" · ")[0]
        assert call.endswith("(te-1)") and ("تتمة" in head) == (not before.get(call, "\n").endswith("\n")), head
        texts[call], before[call] = texts.get(call, "") + text, text
    shown = {call.split()[1]: json.JSONDecoder().raw_decode(text)[0] for call, text in texts.items()}
    assert shown == {"shell_exec": calls[0][1], "http⟨U+202E⟩request": calls[2][1]}
    assert _says(app, bodies, "whole_above") and "approve" in [b.split(":")[1] for b in pressed]


def test_a_file_beside_a_cut_command_is_shown_to_its_end_too(chat, files):  # noqa: F811
    """The card shows the first 15 lines of a file, and says that the whole text stands above."""
    script = {"path": "run.sh", "content": "ls\n" * 15 + "\n".join(ODD)}
    tools = [{"name": "file_write", "args": script}, {"name": "shell_exec", "args": {"command": _command(4000)}}]
    bodies, _ident, _pressed = chat.card("telegram", {**_card(""), "tools": tools})
    assert [line for line in ODD_SHOWN if line not in files.sent[0].decode()] == []
    assert _says("telegram", bodies, "whole_above")


@pytest.mark.parametrize("beside", [False, True])
def test_a_login_list_its_card_cuts_arrives_whole_above_it(chat, beside):  # noqa: F811
    follow = {"args": {"usernames": ["u"]}, "login_lines": "\n".join(f"- @user{i}" for i in range(400))}
    tools = [{"name": "github_follow", **follow}, {"name": "shell_exec", "args": {"command": "ls"}}] if beside else []
    bodies, _ident, _pressed = chat.card("telegram", {**_card(""), "tool": "github_follow", **follow, "tools": tools})
    assert follow["login_lines"] in whole("telegram", bodies) and _says("telegram", bodies, "whole_above")


def test_the_voice_reply_and_the_reaction_come_with_the_card_alone():
    asked = {"chat_id": "7", "message_id": "5", "voice_transcribed": True}
    parts = whole_command._parts("telegram", "telegram:7", _card(_command(6000)), asked, 4, "te-1")
    assert [part.context_metadata.keys() & asked.keys() for part in parts] == [{"chat_id"}, {"chat_id"}]


@pytest.mark.parametrize("app, how", [*((a, h) for a in APPS for h in ("refused", "unknown")), ("whatsapp", "failed a moment later")])
def test_a_part_that_may_not_have_arrived_is_said_and_not_sent_again(chat, apps, monkeypatch, tmp_path, app, how):  # noqa: F811
    tried, shown, taken = [], apps._cannot_show, chat.client.send_text
    chat.manager.set_outbox(box := ChatOutbox(tmp_path / "outbox.db"))

    def lost(message: object) -> str:
        if "النهاية" not in str(message):
            return ""
        tried.append(message)
        if how == "unknown" or app == "whatsapp" and how == "refused":
            raise httpx.ReadError("") if how == "unknown" else WhatsAppError(400, None, "forbidden")
        return "forbidden"

    async def send_text(to: str, text: str) -> str:
        return chat.client.taken("failed") if lost(text) else await taken(to, text)

    monkeypatch.setattr(apps, "_cannot_show", lambda name, body: lost(body) or shown(name, body))
    chat.client.send_text = send_text
    bodies = _send(chat, app, _card(_command(6000)))
    assert _says(app, bodies, "whole_not_confirmed") and _offers(app, bodies[-1]) == ["deny"]
    assert len(tried) == 1 or how == "refused", "sent twice, and nobody knows if the first arrived"
    assert set(box.counts()) <= {"sent"}, "a part comes again after its card"


@pytest.mark.parametrize("app", APPS)
def test_the_texts_of_two_cards_sent_at_once_are_told_apart(chat, app):  # noqa: F811
    place, cards = chat.place(app), [_card(_command(6000, "a"), "0f3-a1b2"), _card(_command(6000, "b"), "0f3-c3d4")]

    async def both() -> None:
        for card in cards:
            await gate_pending_from_payload({**card, "thread_id": card["interrupt_id"]})
        assert all(await asyncio.gather(*(whole_command.send_card(
            chat.manager, app, _build_target_id(app, place), card, card["interrupt_id"], place) for card in cards)))

    asyncio.run(both())
    seen = [text for body in chat.got(app) if HEAD.search(text := read(app, [body])[0]) or "hitl deny" in text]
    assert len(seen) >= 4 and all(("(a1b2)" in text, "(c3d4)" in text) == (" a-" in text, " b-" in text) for text in seen), "whose text is it?"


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
    chat.client.upload_media = AsyncMock(side_effect=lambda data, _mime, name: files.sent.append(f'filename="{name}"'.encode() + data))
    chat.client.send_media = AsyncMock(side_effect=lambda *_a, **_k: chat.client.taken("failed" if files.refused else "sent"))
    return files


@pytest.mark.parametrize("case", ["it arrives", "it is refused", "past 200 KB"])
@pytest.mark.parametrize("app", APPS)
def test_a_command_too_long_for_four_messages_comes_as_one_file(chat, files, app, case):  # noqa: F811
    command, files.refused = _command(210_000 if "past" in case else 170_000 if app == "slack" else 30_000, "s"), "refused" in case
    bodies = _send(chat, app, _card(command), **({"thread_ts": "111.222"} if app == "slack" else {}))
    assert [command.encode() in file and b'filename="approval-te-1.txt"' in file for file in files.sent] == [True] * ("past" not in case)
    assert app != "slack" or case != "it arrives" or files.shared[0]["thread_ts"] == "111.222", "the file is not in the card's thread"
    assert _says(app, bodies, "command_cut" if "past" in case else "whole_above" if "arrives" in case else "whole_file_refused")
    sent = bodies[-1]["buttons"] if app == "whatsapp" else arrive.buttons(app, bodies[-1])
    pressed = [parse_callback_data(b).text for b in sent if ":approve:" in b] or [f"/hitl approve gw-{app}-7~gate-1"]
    assert ("approve" in _offers(app, bodies[-1])) is (case == "it arrives")
    asyncio.run(chat.say(app, pressed[0], _card(command)))
    assert (hitl_gates.gate_for("gate-1").state != "pending") is (case == "it arrives")


@pytest.mark.parametrize("app", APPS)
def test_a_page_whose_file_the_app_refuses_comes_in_messages(chat, files, app):  # noqa: F811
    files.refused, line = True, "one line of the page\n"
    bodies, _ident, pressed = chat.card(app, {"tool": "file_write", "args": {"path": "a.md", "content": line * 200}, "card_lang": "ar"})
    assert whole(app, bodies).count(line.strip()) == 200 and "approve" in [b.split(":")[1] for b in pressed]


@pytest.mark.parametrize("used, size, texts", [(0, 100_000, 3), (0, 150_000, 0), (3, 5_000, 1), (3, 60_000, 0), (4, 5_000, 0)])
def test_a_private_slack_answer_keeps_room_for_its_card(chat, used, size, texts):  # noqa: F811
    slack, place = chat.manager.adapter_named("slack"), chat.place("slack")  # it takes five to a command, and no file
    slack._http = httpx.AsyncClient()
    slack._native_replies.put("k", "https://hooks.slack.com/x", "", place["user_id"], place["channel_id"]).sent = used
    bodies = _send(chat, "slack", _card(_command(size, "s")), native_reply_id="k")
    assert [_offers("slack", body)[:1] for body in bodies] == [[]] * texts + [["approve" if texts else "deny"]]


def test_the_last_private_slack_answer_is_the_cards(chat, monkeypatch):  # noqa: F811
    """Another message of Kazma answers the same command before each part, as long as Slack takes one."""
    slack, place, usual = chat.manager.adapter_named("slack"), {**chat.place("slack"), "native_reply_id": "k"}, whole_command._arrived
    slack._http = httpx.AsyncClient()
    slack._native_replies.put("k", "https://hooks.slack.com/x", "", place["user_id"], place["channel_id"])

    async def arrived(manager: object, part: OutboundMessage) -> bool:
        await slack.send(OutboundMessage(part.target_id, "يعمل", context_metadata=dict(place)))
        return await usual(manager, part)

    monkeypatch.setattr(whole_command, "_arrived", arrived)
    bodies = _send(chat, "slack", _card(_command(100_000, "s")), native_reply_id="k")
    assert [_offers("slack", body) for body in bodies] == [[]] * 4 + [["deny"]] and _says("slack", bodies, "whole_not_confirmed")
    with keeping_an_answer(slack, {"native_reply_id": "ended"}) as left:
        assert left == 0


@pytest.mark.parametrize("app", APPS)
def test_an_app_that_says_wait_or_says_nothing_does_not_hold_the_card_back(chat, apps, monkeypatch, app):  # noqa: F811
    usual, apps.answers[app] = asyncio.sleep, ["limited for long"]
    monkeypatch.setattr(asyncio, "sleep", lambda seconds, *more: usual(min(seconds, 2), *more))
    monkeypatch.setattr(whole_command, "_PARTS_S", 0.3)
    monkeypatch.setattr(chat.manager.adapter_named("whatsapp"), "_note_status", lambda _status: None)
    bodies = _send(chat, app, _card(_command(6000)))
    assert _says(app, bodies, "whole_not_confirmed") and _offers(app, bodies[-1]) == ["deny"]


@pytest.mark.parametrize("step", [{"_cut_texts": Mock(side_effect=KeyError("x"))}, {"_arrived": AsyncMock(side_effect=Exception("x"))}])
@pytest.mark.parametrize("app", APPS)
def test_the_card_comes_when_its_text_could_not_be_prepared_or_sent(chat, monkeypatch, app, step):  # noqa: F811
    for name, fails in step.items():
        monkeypatch.setattr(whole_command, name, fails)
    bodies, _ident, pressed = chat.card(app, _card(_command(6000)))
    assert _says(app, bodies, "whole_not_confirmed") and [b.split(":")[1] for b in pressed] == ["deny"]
