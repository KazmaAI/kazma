"""Local speech, from recording to the sender's answer. All services are stand-ins."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.config_store import get_config_store
from kazma_core.safety.protected_config import is_protected_config_key
from kazma_core.settings_restore import backup_text, restore
from kazma_core.settings_scope import INSTALL, _scope_of_key
from kazma_core.settings_validation import SettingRejected, validate_setting
from kazma_core.spaces import chat_links, scope
from kazma_core.voice import stt, tts
from kazma_ui import auth, i18n, routes_voice_ws

from kazma_gateway.adapters.discord import DiscordAdapter
from kazma_gateway.adapters.slack import SlackAdapter
from kazma_gateway.adapters.telegram import TelegramAdapter
from kazma_gateway.adapters.whatsapp import WhatsAppAdapter
from kazma_gateway.adapters.whatsapp_parse import WaInbound
from kazma_gateway.gateway import Attachment, IncomingMessage
from tests.test_media_models import api  # noqa: F401
from tests.test_settings_scope import settings_client  # noqa: F401
from tests.test_voice_reaches_the_right_service import AUDIO, ENGLISH, WRITERS, _heard, _page, services  # noqa: F401

KEY = "safety.cloud_when_local_unavailable"
HOME = "http://192.168.1.20:9000/v1"
OPENAI, GROQ = WRITERS["openai"][0], WRITERS["groq"][0]


def _only(services, *addresses):
    assert [str(r.url) for r in services.seen] == list(addresses)


async def _chat(app):
    queue = asyncio.Queue()
    send = AsyncMock(return_value=True)
    if app == "telegram":
        bot = TelegramAdapter(token="demo:bot")
        bot.download_voice_file = AsyncMock(return_value=AUDIO)
        bot._http = AsyncMock()
        note = {"voice": {"file_id": "note"}, "chat": {"id": 1}, "from": {"id": 7}, "message_id": 2, "caption": "1"}
        result = await bot._read_message({"message": note}, note)
        return [call.kwargs["json"]["text"] for call in bot._http.post.await_args_list], result
    if app == "whatsapp":
        client = AsyncMock()
        client.download_media.return_value = (AUDIO, "audio/ogg")
        bot = WhatsAppAdapter("demo", "1", allowed_users=["123456789"], client=client)
        bot.send, bot._queue = send, queue
        await bot._process(WaInbound("m", "123456789", "Sam", "1", 1, "audio", media_id="note"))
        await bot.settled()
    else:
        msg = IncomingMessage(platform=app, sender_id="7", text="[audio]",
                              attachments=[Attachment(kind="audio", mime="audio/ogg", data=AUDIO)],
                              context_metadata={"user_id": "7", "channel_id": "1", "message_id": "2"})
        if app == "discord":
            bot = DiscordAdapter("demo")
            bot.send = send
            await bot._process_and_enqueue(msg, queue)
        else:
            bot = SlackAdapter("demo")
            bot.send, bot._queue = send, queue
            await bot._finalize_event(msg, {"user": "7", "channel": "1", "ts": "2"})
    return [call.args[0].text for call in send.await_args_list], None if queue.empty() else queue.get_nowait()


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
