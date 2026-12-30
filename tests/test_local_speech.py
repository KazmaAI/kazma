"""Local speech, from recording to the sender's answer. All services are stand-ins."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from kazma_core.background import drain_background
from kazma_core.config_store import get_config_store
from kazma_core.safety.protected_config import is_protected_config_key
from kazma_core.settings_restore import backup_text, restore
from kazma_core.settings_scope import INSTALL, _scope_of_key
from kazma_core.settings_validation import SettingRejected, validate_setting
from kazma_core.spaces import chat_links, scope
from kazma_core.voice import stt, tts
from kazma_ui import auth, i18n, routes_voice_ws

from kazma_gateway.adapters import voice_helpers
from kazma_gateway.adapters.discord import DiscordAdapter
from kazma_gateway.adapters.slack import SlackAdapter
from kazma_gateway.adapters.telegram import TelegramAdapter
from kazma_gateway.adapters.whatsapp import WhatsAppAdapter
from kazma_gateway.adapters.whatsapp_parse import WaInbound
from kazma_gateway.forwarded import forwarded_text
from kazma_gateway.gateway import Attachment, IncomingMessage
from tests.test_media_models import api  # noqa: F401
from tests.test_settings_scope import settings_client  # noqa: F401
from tests.test_voice_reaches_the_right_service import AUDIO, ENGLISH, WRITERS, _heard, _page, services  # noqa: F401

KEY = "safety.cloud_when_local_unavailable"
HOME = "http://192.168.1.20:9000/v1"
OPENAI, GROQ = WRITERS["openai"][0], WRITERS["groq"][0]


def _only(services, *addresses):
    assert [str(r.url) for r in services.seen] == list(addresses)


APPS = ["telegram", "discord", "slack", "slack poll", "whatsapp"]


async def _chat(app, caption="", *files, send=None, queue=None, about=None):
    """What the sender is told, and what is handed on: the recording, *caption* and *files* sent in one message."""
    files, about = [f for f in files if f], about or {}
    queue, send = queue or asyncio.Queue(), send or AsyncMock(return_value=True)
    waiting, posted = queue.qsize(), []
    if app == "telegram":
        bot = TelegramAdapter(token="demo:bot", allowed_users=[7])
        bot.download_voice_file = AsyncMock(return_value=AUDIO)
        bot._http, bot.send, bot._bot_username = AsyncMock(is_closed=False), send, "kazma_demo_bot"
        bot._set_reaction = bot._announce_if_added_to_group = AsyncMock()
        note = {"voice": {"file_id": "private-note"}, "chat": {"id": 1}, "from": {"id": 7},
                "message_id": 2, "caption": caption, **about}
        for file in files:
            note["document"] = {"file_id": "doc", "file_name": file.filename, "mime_type": file.mime}
            bot._download_media_file = AsyncMock(return_value=file.data)
        await bot._process_update({"message": note}, queue)
        posted = [call.kwargs["json"]["text"] for call in bot._http.post.await_args_list]
    elif app == "whatsapp":
        client = AsyncMock()
        client.download_media.return_value = (AUDIO, "audio/ogg")
        bot = WhatsAppAdapter("demo", "1", allowed_users=["123456789"], client=client)
        bot.send, bot._queue = send, queue
        await bot._process(WaInbound("m", "123456789", "Sam", "1", 1, "audio", text=caption,
                                     media_id="private-note", filename="private-note.ogg", voice=True))
        await bot.settled()
    else:
        audio = Attachment(kind="audio", mime="audio/ogg", data=AUDIO, filename="private-note.ogg",
                           meta={"path": "/private-note/clip"})
        attachments = [audio, *files] if app == "discord" else [*files, audio]
        msg = IncomingMessage(platform=app, sender_id="7", text=caption or f"[{attachments[0].kind}]",
                              attachments=attachments,
                              context_metadata={"user_id": "7", "channel_id": "1", "message_id": "2", "media": True, **about})
        if files:
            msg.context_metadata.update(voice_transcribed=True, voice_bytes=len(AUDIO), voice_filename=audio.filename)
        if app == "discord":
            bot = DiscordAdapter("demo")
            bot.send = send
            await bot._process_and_enqueue(msg, queue)
        else:
            bot = SlackAdapter("demo", allowed_users=["7"])
            bot.send, bot._queue = send, queue
            if app == "slack":
                await bot._finalize_event(msg, {"user": "7", "channel": "1", "ts": "2"})
            else:
                bot._prefetch_private_files = AsyncMock(side_effect=lambda m: replace(m, attachments=attachments))
                await bot._handle_message("1", {"user": "7", "ts": "2", "text": caption, **about, "files": [
                    {"name": a.filename, "mimetype": a.mime} for a in attachments]})
    await drain_background(0.5)
    taken = queue.qsize() - waiting
    assert taken <= 1 and sum(bot._receive.dropped.values()) == 1 - taken
    return posted + [call.args[0].text for call in send.await_args_list], queue.get_nowait() if taken else None


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("caption,with_file,key,lang", [
    ("What does this contract say?", False, "gateway.voice.keep_text", "en"),
    ("", True, "gateway.voice.keep_files", "ar"),
    ("ماذا يقول هذا العقد؟", True, "gateway.voice.keep_both", "ar"),
    ("", False, "voice.local_unavailable", "ar"),
    ("1", False, "gateway.voice.keep_text", "ar"),
], ids=["words", "file", "both", "alone", "number"])
async def test_unread_note_keeps_the_rest(services, monkeypatch, caplog, app, caption, with_file, key, lang):
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    local = AsyncMock(side_effect=OSError("private-note"))
    monkeypatch.setitem(stt._providers, "faster-whisper", local)
    monkeypatch.setattr(chat_links, "language_of_sender", lambda *_: "ar")
    file = Attachment("file", "application/pdf", "contract.pdf", b"contract bytes") if with_file else None
    if app == "whatsapp" and file:
        # WaInbound has one media id. Supply the companion at the normalized message boundary.
        transcribe = voice_helpers.transcribe_inbound_message

        async def with_document(msg):
            msg.attachments.append(file)
            return await transcribe(msg)

        monkeypatch.setattr(voice_helpers, "transcribe_inbound_message", with_document)
    with caplog.at_level(logging.INFO):
        told, handed = await _chat(app, caption, file)
    local.assert_awaited_once()
    _only(services)
    if caption or file:
        assert handed is not None, "the unread recording took the rest of the message with it"
        assert handed.text == (caption or "[file]")
        assert [(a.kind, a.filename, a.data) for a in handed.attachments] == (
            [("file", "contract.pdf", b"contract bytes")] if file else [])
        assert not any(s in repr(handed) for s in ("private-note", "OggS", "voice_", "stt_", "audio/"))
        assert bool(handed.context_metadata.get("media")) == with_file
        assert not await asyncio.to_thread(voice_helpers.should_send_tts_reply, handed.context_metadata)
    else:
        assert handed is None
    assert told == [i18n.TRANSLATIONS[key][lang]]
    assert "private-note" not in caplog.text and "contract.pdf" not in caplog.text
    if len(caption) > 1:
        assert caption not in caplog.text


@pytest.mark.parametrize("app", ["discord", "slack", "slack poll"])
@pytest.mark.parametrize("caption,with_file", [("Read this", True), ("Read this", False), ("", False)])
async def test_no_recording_of_several_goes_on(services, monkeypatch, app, caption, with_file):
    """Only the first is tried. The others must not reach the agent as files."""
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    monkeypatch.setitem(stt._providers, "faster-whisper", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_links, "language_of_sender", lambda *_: "en")
    file = Attachment("file", "application/pdf", "contract.pdf", b"contract bytes") if with_file else None
    told, handed = await _chat(app, caption, Attachment("audio", "audio/ogg", "second.ogg", AUDIO), file,
                               Attachment("file", "audio/mpeg", "third.mp3", AUDIO))
    assert (handed and [a.filename for a in handed.attachments]) == (
        ["contract.pdf"] if file else [] if caption else None)
    key = "gateway.voice.keep_both" if file else "gateway.voice.keep_text" if caption else "voice.local_unavailable"
    assert told == [i18n.t(key, "en")]
    _only(services)


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("failure", [httpx.ConnectError("cut"), KeyError("odd"), "never answers"], ids=str)
async def test_a_failed_notice_never_costs_the_message(services, monkeypatch, app, failure):
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    monkeypatch.setitem(stt._providers, "faster-whisper", AsyncMock(return_value=None))

    async def silence(_):
        await asyncio.Event().wait()

    send = AsyncMock(side_effect=silence if failure == "never answers" else failure)
    async with asyncio.timeout(20):  # bounded: an awaited notice would never end
        told, handed = await _chat(app, "Read this", send=send)
    assert handed.text == "Read this" and len(told) == 1


@pytest.mark.parametrize("app", APPS)
async def test_nobody_is_told_it_goes_on_when_it_does_not(services, monkeypatch, app):
    """A full queue: Slack's polling reads the message again each time, and would tell its sender each time."""
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    monkeypatch.setitem(stt._providers, "faster-whisper", AsyncMock(return_value=None))
    queue = asyncio.Queue(1)
    queue.put_nowait("an earlier message")
    told, handed = await _chat(app, "Read this", queue=queue)
    assert handed is None and i18n.t("gateway.voice.keep_text", "en") not in told
    if app == "telegram":  # the words are for another bot of the group
        assert await _chat(app, "/status@another_bot") == ([], None)


@pytest.mark.parametrize("app,about,place", [
    ("telegram", {"message_thread_id": 44}, ("telegram:1", {"chat_id": 1, "message_thread_id": 44, "parse_mode": ""})),
    ("discord", {"discord_thread_id": "44"}, ("discord:44", {"discord_thread_id": "44"})),
    ("slack", {"thread_ts": "1"}, ("slack:1", {"thread_ts": "1"})),
    ("slack poll", {"thread_ts": "1"}, ("slack:1", {"thread_ts": "1"})),
])
@pytest.mark.parametrize("caption", ["Read this", ""])
async def test_the_notice_goes_where_the_message_came_from(services, monkeypatch, app, about, place, caption):
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    monkeypatch.setitem(stt._providers, "faster-whisper", AsyncMock(return_value=None))
    send = AsyncMock(return_value=True)
    await _chat(app, caption, send=send, about=about)
    told = send.await_args.args[0]
    assert told.target_id == place[0] and place[1].items() <= told.context_metadata.items()
    if app == "telegram":  # with the message's id, a sent notice would mark it as answered
        assert told.context_metadata == place[1]


async def test_forwarded_words_stay_somebody_elses(services, monkeypatch):
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    monkeypatch.setitem(stt._providers, "faster-whisper", AsyncMock(return_value=None))
    _, handed = await _chat("telegram", "I live in Oslo", about={
        "forward_origin": {"type": "user", "sender_user": {"first_name": "Dana"}}})
    assert handed.text == forwarded_text("I live in Oslo", "Dana")


@pytest.mark.parametrize("app", APPS)
async def test_voice_off_still_stops_the_caption(monkeypatch, app):
    words = i18n.t("gateway.voice.off", "en")
    refused = AsyncMock(return_value=words)
    monkeypatch.setattr(voice_helpers, "voice_refused", refused)
    told, handed = await _chat(app, "What does this contract say?")
    refused.assert_awaited_once()
    assert told == [words] and handed is None


async def test_telegram_local_failure_never_downloads_the_recording_as_a_file(services, monkeypatch):
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    monkeypatch.setitem(stt._providers, "faster-whisper", AsyncMock(return_value=None))
    bot = TelegramAdapter(token="demo:bot")
    bot.download_voice_file = AsyncMock(return_value=AUDIO)
    bot._download_media_file = AsyncMock(return_value=AUDIO)
    bot.send = AsyncMock(return_value=True)
    bot._http = AsyncMock()
    note = {"audio": {"file_id": "private-note", "file_name": "private-note.ogg"},
            "chat": {"id": 1}, "from": {"id": 7}, "message_id": 2, "caption": "Read this"}
    msg = await bot._read_message({"message": note}, note)
    bot._download_media_file.assert_not_awaited()
    assert msg.text == "Read this" and not msg.attachments and "private-note" not in repr(msg)
    _only(services)


async def _live(lang):
    ws = SimpleNamespace(send_text=AsyncMock(), cookies={"kazma-lang": lang})
    await routes_voice_ws._process_utterance(ws, b"\x00\x7f" * 16000, stt_provider="openai", tts_provider="",
                                              sample_rate=16000, session=None, thread_id="", session_id="")
    return [json.loads(call.args[0])["content"] for call in ws.send_text.await_args_list], None


@pytest.mark.parametrize("door", ["web", "live", "telegram", "discord", "slack", "whatsapp"])
@pytest.mark.parametrize("lang", ["en", "ar", "silent"])
async def test_local_recording(services, monkeypatch, caplog, door, lang):
    silent = lang == "silent"
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    monkeypatch.setattr(chat_links, "language_of_sender", lambda *_: lang)
    await asyncio.to_thread(services.choose, stt_provider="faster-whisper")
    local = AsyncMock(return_value="" if silent else None)
    monkeypatch.setitem(stt._providers, "faster-whisper", local)
    with caplog.at_level(logging.INFO):
        if door == "web":
            response = await asyncio.to_thread(_page)
            told = [] if response.is_success else [response.json()["detail"]]
            handed = response.json().get("text")
        else:
            told, handed = await (_live(lang) if door == "live" else _chat(door))
    local.assert_awaited_once()
    _only(services)
    assert caplog.text.count("stayed here: the local service gave no transcript (") == int(not silent)
    if silent:  # answered as before, and nobody is told that a service failed
        assert i18n.t("voice.local_unavailable", "en") not in told
    else:
        assert not handed
        assert told == [i18n.t("voice.local_unavailable", lang)]
        assert ("not sent" if lang == "en" else "لم") in told[0]
        assert ("Settings" if lang == "en" else "الإعدادات") in told[0]


@pytest.mark.parametrize("door", ["live", "telegram", "discord"])
@pytest.mark.parametrize("lost", ["voice.stt_provider", "voice.stt_base_url"])
async def test_unreadable_settings_stay_here(services, monkeypatch, caplog, door, lost):
    monkeypatch.setattr(chat_links, "language_of_sender", lambda *_: "en")
    await asyncio.to_thread(services.choose, stt_provider="nvidia", stt_base_url=HOME)
    services.answers[OPENAI] = _heard(ENGLISH)
    store = await asyncio.to_thread(get_config_store)
    read = store.get

    def get(key, default=None):
        if key in (lost, KEY):
            raise OSError("disk")
        return read(key, default)

    monkeypatch.setattr(store, "get", get)
    told, handed = await (_live("en") if door == "live" else _chat(door))
    _only(services)
    assert not handed and told == [i18n.t("voice.local_unavailable", "en")]
    assert caplog.text.count("stayed here: the local service gave no transcript (") == 1


@pytest.mark.parametrize("provider", ["local", "missing-service"])
@pytest.mark.parametrize("call", [stt.transcribe, stt.transcribe_preferring])
async def test_unregistered_choice_stays_here(services, provider, call):
    await asyncio.to_thread(services.choose, stt_provider=provider)
    assert await call(AUDIO, provider=provider) is None
    _only(services)


@pytest.mark.parametrize("address,allow", [(HOME, "false"), (HOME, True), ("https://speech.example/v1", False)])
async def test_service_order_and_control(services, caplog, address, allow):
    await asyncio.to_thread(services.choose, stt_provider="nvidia", stt_base_url=address)
    store = await asyncio.to_thread(get_config_store)
    await asyncio.to_thread(store.set, KEY, allow, "safety")
    services.answers[GROQ] = _heard(ENGLISH)
    first = address + "/audio/transcriptions"
    with caplog.at_level(logging.INFO):
        result = await stt.transcribe_preferring(AUDIO, provider="nvidia")
    if address == HOME and allow is not True:
        _only(services, first)
        assert result is None
    else:
        _only(services, first, OPENAI, GROQ)
        with pytest.raises(AssertionError):
            _only(services, first)
        assert result == ENGLISH and "[STT/groq] Transcribed" in caplog.text


@pytest.mark.parametrize("allow", [False, True])
async def test_local_exception(services, monkeypatch, caplog, allow):
    store = await asyncio.to_thread(get_config_store)
    await asyncio.to_thread(store.set, KEY, allow, "safety")
    monkeypatch.setitem(stt._providers, "faster-whisper", AsyncMock(side_effect=OSError(ENGLISH)))
    services.answers[OPENAI] = _heard(ENGLISH)
    result = await stt.transcribe_preferring(AUDIO, provider="faster-whisper")
    _only(services, *([OPENAI] if allow else []))
    assert result == (ENGLISH if allow else None) and (allow or ENGLISH not in caplog.text)
    assert caplog.text.count("stayed here: the local service gave no transcript (OSError)") == int(not allow)


def test_private_by_default_and_restored_for_the_install(monkeypatch, settings_client):
    page, store = settings_client
    path, field = "/api/settings/voice", KEY.split(".")[1]
    assert page.get(path).json()[field] is False
    assert page.put(path, json={}).is_success and page.get(path).json()[field] is False  # an older page
    assert page.put(path, json={field: True}).is_success
    saved = backup_text(store)
    store.set(KEY, False, "safety")
    restore(saved, store)
    assert page.get(path).json()[field] is True
    with pytest.raises(SettingRejected):
        validate_setting(KEY, "sometimes")
    assert _scope_of_key(KEY) == _scope_of_key("voice.stt_provider") == INSTALL
    assert is_protected_config_key(KEY)
    monkeypatch.setattr(scope, "_enforced", True)
    assert not auth.principal_allows({"role": "operator", "source": "session", "user_id": "u1"}, path, "PUT")


@pytest.mark.parametrize("name", ["kokoro", "coqui"])
async def test_spoken_reply_uses_only_the_local_voice(monkeypatch, name):
    local, cloud = AsyncMock(return_value=None), AsyncMock(return_value=b"cloud")
    monkeypatch.setattr(tts, "_providers", {name: local, "edgetts": cloud})
    assert await tts.synthesize(ENGLISH, provider=name) is None
    assert [part async for part in tts.synthesize_stream(ENGLISH, provider=name)] == []
    assert local.await_count == 2
    cloud.assert_not_awaited()
