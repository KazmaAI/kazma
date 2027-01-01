"""The Telegram stand-in of ``scripts/everyday_test.py``, driven by Kazma's own Telegram
part: what each side sends reaches the other, and what Telegram refuses is refused."""

from __future__ import annotations

import asyncio
import io
import random
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import everyday_telegram as et  # noqa: E402

CHAT = 5550001
KEYS = {"inline_keyboard": [[{"text": "Yes", "callback_data": "hitl:approve:t1"}]]}


def test_kazmas_telegram_part_talks_to_the_stand_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_gateway.adapters import telegram
    from kazma_gateway.gateway import Attachment, OutboundMessage

    async def talk(tg: et.Telegram) -> list:
        adapter, inbox, got = telegram.TelegramAdapter(et.TOKEN, [CHAT]), asyncio.Queue(), []
        adapter._queue = inbox
        listening = asyncio.create_task(adapter.listen(inbox, asyncio.Event()))
        for act in (lambda: tg.say(CHAT, "spend?", ("a.csv", "text/csv", b"x,1\n")), lambda: tg.press(card, "hitl:approve:t1")):
            act()
            got.append(await asyncio.wait_for(inbox.get(), 20))
            place = {"chat_id": CHAT, "message_id": got[0].context_metadata["message_id"]}
            made = Attachment(kind="file", mime="application/pdf", filename="b.pdf", data=b"%PDF-1.4 x")
            assert await adapter.send(OutboundMessage(target_id=f"telegram:{CHAT}", text="*Here*", attachments=[made],
                                                      context_metadata={**place, "reply_markup": KEYS}))
            card = max(n for n, m in tg.messages.items() if m["buttons"])
        while tg._updates:  # until Kazma has confirmed them
            await asyncio.sleep(0.01)
        return listening.cancel() and got

    sent_on = httpx.AsyncHTTPTransport.handle_async_request

    async def to_the_stand_in(self, request: httpx.Request) -> httpx.Response:
        request.url = httpx.URL(tg.address).copy_with(raw_path=request.url.raw_path)
        return await sent_on(self, request)

    monkeypatch.setenv("KAZMA_GATEWAY_ADMINS", f"telegram:{CHAT}")
    monkeypatch.setattr(random, "uniform", lambda low, high: 0.01)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", to_the_stand_in)
    with et.Telegram({CHAT}) as tg:
        got = asyncio.run(talk(tg))
        assert "spend?" in got[0].text and "x,1" in str(got[0]) and "approve" in got[1].text
        sent = [(e["kind"], e["text"], e.get("data")) for e in tg.events if e["kind"] in ("text", "document")]
        assert sent == [("text", "Here", None), ("document", "", b"%PDF-1.4 x")] * 2
        assert {e["text"] for e in tg.events if e["kind"] == "reaction"} == {"👀", "✅"}
        assert tg.unknown == []


def _picture(wide: int, high: int) -> bytes:
    et.Image.new("1", (wide, high)).save(out := io.BytesIO(), "PNG")
    return out.getvalue()


def test_what_telegram_refuses_is_refused() -> None:
    with et.Telegram({CHAT}) as tg:
        for method, args, data, words in (
            ("sendMessage", {"chat_id": 1, "text": "x"}, b"", "chat not found"),
            ("sendMessage", {"text": " "}, b"", "text is empty"),
            ("sendMessage", {"text": "\U0001f35e" * 2049}, b"", "too long"),
            ("sendMessage", {"text": "*open", "parse_mode": "Markdown"}, b"", "can't parse entities"),
            ("sendMessage", {"text": "<b>x</i>", "parse_mode": "HTML"}, b"", "can't parse entities"),
            ("sendMessage", {"text": "<p>x</p>", "parse_mode": "HTML"}, b"", "can't parse entities"),
            ("sendMessage", {"text": "x", "reply_markup": '{"inline_keyboard": [[{"text": "y"}]]}'}, b"", "BUTTON_DATA_INVALID"),
            ("sendPhoto", {}, b"no picture", "IMAGE_PROCESS_FAILED"),
            ("sendPhoto", {}, _picture(9000, 1001), "PHOTO_INVALID_DIMENSIONS"),
            ("sendPhoto", {}, b"x" * ((10 << 20) + 1), "Too Large"),
            ("sendDocument", {"caption": "x" * 1025}, b"x", "caption is too long"),
            ("editMessageText", {"message_id": 7, "text": "x"}, b"", "edit not found"),
            ("answerCallbackQuery", {"callback_query_id": "old"}, b"", "too old"),
            ("sendPoll", {}, b"", "Not Found"),
        ):
            with pytest.raises(et.Refused, match=words):
                tg.call(method, {"chat_id": CHAT, **args}, {"photo": ("a", data), "document": ("a", data)})
    assert tg.events == [] and tg.unknown == ["sendPoll"]


def test_what_telegram_takes_is_taken() -> None:
    """The control of the refusals: the same calls inside the limits."""
    with et.Telegram({CHAT}) as tg:
        for text, mode, seen in (("\U0001f35e" * 2048, "", "\U0001f35e" * 2048), ("<pre><b>a</b> &lt; b</pre>", "HTML", "a < b"),
                                 ("*a* `b_c` [d](http://e)", "Markdown", "a b_c d")):
            number = tg.call("sendMessage", {"chat_id": CHAT, "text": text, "parse_mode": mode}, {})["message_id"]
            assert tg.messages[number]["text"] == seen
        tg.call("sendPhoto", {"chat_id": CHAT}, {"photo": ("a.png", _picture(90, 60))})
        edit = ("editMessageText", {"chat_id": CHAT, "message_id": number, "text": "new"}, {})
        tg.call(*edit)
        with pytest.raises(et.Refused, match="not modified"):
            tg.call(*edit)
        assert [e["kind"] for e in tg.events] == ["text"] * 3 + ["photo", "edit"]
        wrong = httpx.get(f"{tg.address}/bot1:wrong/getMe")
        assert (wrong.status_code, wrong.json()["description"]) == (401, "Unauthorized")
