"""Voice: a recording is written down by the service the person chose, and a
reply is read aloud in the language it is written in.

What can go wrong for the owner: the key of one company is sent to another;
a voice note is lost and nobody says why, or words nobody said are sent as
theirs; an Arabic answer is read by an English voice nobody can follow. Every
service here is a stand-in: nothing leaves this computer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core import model_prices
from kazma_core.config_store import get_config_store
from kazma_core.spaces import scope
from kazma_core.voice import stt, tts
from kazma_ui import routes_voice, routes_voice_ws

from kazma_gateway.adapters import voice_helpers
from kazma_gateway.adapters.telegram import MAX_VOICE_BYTES, TelegramAdapter
from tests.test_media_models import _form, api  # noqa: F401 -- the stand-in for every service

AUDIO = b"OggS a person speaking"
ARABIC, ENGLISH = "احجز لي موعدا يوم الأحد", "Book me an appointment on Sunday"
CHOSEN = "demo-key-saved-in-settings"
#: Each service: its address, and the environment name of its own key.
WRITERS = {
    "openai": ("https://api.openai.com/v1/audio/transcriptions", "OPENAI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1/audio/transcriptions", "GROQ_API_KEY"),
    "cohere": ("https://api.cohere.com/v2/audio/transcriptions", "COHERE_API_KEY"),
    "nvidia": ("http://speech.example:9000/v1/audio/transcriptions", "NVIDIA_API_KEY"),
}
#: The language field each service's own page asks for (read 2026-12-25).
#: Cohere refuses a request without one, and takes "auto" with this model.
LANGUAGE_FIELDS = {
    ("openai", "auto"): {}, ("openai", "ar"): {"languages[]": ["ar"]},
    ("groq", "auto"): {}, ("nvidia", "auto"): {}, **dict.fromkeys([("groq", "ar"), ("nvidia", "ar")], {"language": ["ar"]}),
    ("cohere", "auto"): {"language": ["auto"], "model": ["cohere-transcribe-2.0"]},
    ("cohere", "ar"): {"language": ["ar"], "model": ["cohere-transcribe-arabic-07-2026"]},
}


def _heard(words: str) -> httpx.Response:
    return httpx.Response(200, json={"text": words})


@pytest.fixture
def services(api, monkeypatch) -> SimpleNamespace:  # noqa: F811 -- the fixture imported above
    """Every speech service, each with a key of its own; *answers* maps an
    address to what is answered there (a response, or an error to raise)."""
    store, answers = get_config_store(), {}
    for name, (_address, variable) in WRITERS.items():
        monkeypatch.setenv(variable, f"demo-key-of-{name}")
    monkeypatch.delenv("NGC_API_KEY", raising=False)

    def answer(request: httpx.Request) -> httpx.Response:
        given = answers.get(str(request.url), httpx.Response(404))
        if isinstance(given, Exception):
            raise given
        return given

    api["answer"] = answer

    def choose(**settings: Any) -> None:
        for key, value in {"enabled": True, "stt_base_url": "http://speech.example:9000/v1", **settings}.items():
            store.set(f"voice.{key}", value, "voice")

    return SimpleNamespace(answers=answers, choose=choose, seen=api["seen"])


def _asked(services: SimpleNamespace) -> list[tuple[str, str]]:
    return [(str(r.url), r.headers.get("authorization", "")) for r in services.seen]


@pytest.mark.parametrize(("language", "words", "kind"), [("auto", ENGLISH, "ogg"), ("ar", ARABIC, "m4a")])
@pytest.mark.parametrize("service", WRITERS)
async def test_a_recording_is_written_down_by_the_chosen_service(services, service, language, words, kind) -> None:
    address, _variable = WRITERS[service]
    services.choose(stt_provider=service, stt_language=language, stt_api_key=CHOSEN)
    services.answers[address] = _heard(f" {words} ")
    assert await voice_helpers.transcribe_audio(AUDIO, filename=f"voice.{kind}") == words
    assert _asked(services) == [(address, f"Bearer {CHOSEN}")], "the recording did not go to the chosen service alone"
    sent, form = services.seen[0].content, _form(services.seen[0])
    assert AUDIO in sent and f'filename="audio.{kind}"'.encode() in sent, "the recording was not sent as it was made"
    wanted = LANGUAGE_FIELDS[service, language]
    assert {k: v for k, v in form.items() if k in wanted or k.startswith("language")} == wanted


@pytest.mark.parametrize("failure", [
    httpx.Response(401), httpx.Response(500), httpx.Response(200, text="<html>sign in</html>"), httpx.ConnectError("cut"),
], ids=["refused", "down", "a web page", "cut off"])
async def test_a_failed_service_hands_the_recording_on_without_its_key(services, failure) -> None:
    chosen, openai, groq = (WRITERS[name][0] for name in ("cohere", "openai", "groq"))
    services.choose(stt_provider="cohere", stt_api_key=CHOSEN)
    services.answers.update({chosen: failure, openai: httpx.Response(500), groq: _heard(ARABIC)})
    assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC
    assert _asked(services) == [(chosen, f"Bearer {CHOSEN}"), (openai, "Bearer demo-key-of-openai"),
                                (groq, "Bearer demo-key-of-groq")], "a key went to another company"


async def test_a_service_kazma_does_not_know_never_gives_its_key_to_openai(services) -> None:
    store = await asyncio.to_thread(get_config_store)
    await asyncio.to_thread(store.set, "safety.cloud_when_local_unavailable", True, "safety")
    services.answers[WRITERS["openai"][0]] = _heard(ENGLISH)
    assert await stt.transcribe(AUDIO, provider="another-company", api_key=CHOSEN) == ENGLISH
    assert _asked(services) == [(WRITERS["openai"][0], "Bearer demo-key-of-openai")]


async def test_nobody_is_given_words_for_a_silent_recording(services) -> None:
    """Another service makes a sentence up, and it would be sent to Kazma as the person's own."""
    services.choose(stt_provider="groq")
    services.answers.update({WRITERS["groq"][0]: _heard(""), WRITERS["openai"][0]: _heard("Delete it all")})
    assert await voice_helpers.transcribe_audio(AUDIO) is None
    assert len(services.seen) == 1, "a silent recording was handed to another service"


@pytest.mark.parametrize("written", ["{key}\r", " {key}\n", "\u200f{key}"], ids=["line end", "spaces", "Arabic mark"])
@pytest.mark.parametrize("service", WRITERS)
async def test_a_key_pasted_with_something_around_it_works(services, monkeypatch, service, written) -> None:
    """The HTTP library refuses a header with a line end in it, and names the
    whole header, key included, in the error that Kazma logs and shows."""
    address, variable = WRITERS[service]
    monkeypatch.setenv(variable, written.format(key=CHOSEN))
    services.choose(stt_provider=service)
    services.answers[address] = _heard(ARABIC)
    assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC
    assert _asked(services) == [(address, f"Bearer {CHOSEN}")]


async def _telegram_note(services: SimpleNamespace, file: httpx.Response) -> tuple[str | None, list[str]]:
    """What a voice note says, read by the real adapter from a stand-in for
    Telegram, and what its sender was told."""
    base = "https://api.telegram.org"
    services.answers.update({
        f"{base}/bot-x/getFile?file_id=note": httpx.Response(200, json={"ok": True, "result": {"file_path": "v.oga"}}),
        f"{base}/file/botdemo:bot/v.oga": file, f"{base}/bot-x/sendMessage": httpx.Response(200, json={"ok": True})})
    adapter = TelegramAdapter(token="demo:bot")
    async with httpx.AsyncClient(base_url=f"{base}/bot-x") as adapter._http:
        said = await adapter._handle_voice_message({"voice": {"file_id": "note"}, "chat": {"id": 5}})
    return said, [json.loads(r.content)["text"] for r in services.seen if r.url.path.endswith("/sendMessage")]


def _page() -> httpx.Response:
    app = FastAPI()
    app.include_router(routes_voice.router)
    return TestClient(app).post("/api/voice/stt", files={"file": ("voice.webm", AUDIO, "audio/webm")})


async def _live_hears() -> str:
    """A second of speech in live voice, hung up once it is written down."""
    over, told = asyncio.Event(), []
    over.set()

    async def send_text(message: str) -> None:
        told.append(json.loads(message))

    await routes_voice_ws._process_utterance(
        SimpleNamespace(send_text=send_text), b"\x00\x7f" * 16000, stt_provider="openai", tts_provider="",
        sample_rate=16000, session=None, thread_id="", session_id="", cancel=over)
    return told[0]["text"]


@pytest.mark.parametrize("door", ["the page", "live voice", "telegram"])
async def test_every_door_asks_as_settings_say_and_logs_no_words(services, monkeypatch, caplog, door) -> None:
    """The log is the admin's to read, and each person's space is their own."""
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.delenv("GROQ_API_KEY")
    services.choose(stt_provider="groq", stt_language="ar", stt_api_key=CHOSEN)
    services.answers[WRITERS["groq"][0]] = _heard(ARABIC)
    with caplog.at_level(logging.INFO):
        heard = (_page().json()["text"] if door == "the page" else await _live_hears() if door == "live voice"
                 else (await _telegram_note(services, httpx.Response(200, content=AUDIO)))[0])
    assert heard == ARABIC and _asked(services)[-1] == (WRITERS["groq"][0], f"Bearer {CHOSEN}")
    assert _form(services.seen[-1])["language"] == ["ar"]
    assert "Transcribed" in caplog.text and ARABIC not in caplog.text


@pytest.mark.parametrize(("service", "failure", "reason"), [
    ("groq", httpx.Response(401), "check the API key"), ("groq", httpx.Response(413), "too large"),
    ("groq", httpx.ConnectError("cut"), "could not be reached"), ("groq", httpx.ReadTimeout(""), "could not be reached"),
    ("groq", httpx.Response(200, text="<html>"), "Transcription failed"), ("nvidia", None, "NVIDIA chat is not ASR"),
])
def test_the_page_says_why_the_chosen_service_failed(services, monkeypatch, caplog, service, failure, reason) -> None:
    """Not why the last one tried did: that sends a person who chose Groq to the wrong setting."""
    monkeypatch.delenv("OPENAI_API_KEY")
    services.choose(stt_provider=service, stt_api_key=CHOSEN, **({} if failure else {"stt_base_url": ""}))
    services.answers[WRITERS[service][0]] = failure
    with caplog.at_level(logging.DEBUG):
        answer = _page()
    assert answer.status_code == 502 and service in answer.json()["detail"] and reason in answer.json()["detail"]
    assert CHOSEN not in answer.text + caplog.text and "http" not in answer.text, "the key or an address was shown"


async def test_no_service_puts_the_words_of_other_people_in_the_log(services, monkeypatch, caplog) -> None:
    monkeypatch.setattr(scope, "_enforced", True)
    with caplog.at_level(logging.INFO):
        for service, (address, _variable) in WRITERS.items():
            services.choose(stt_provider=service)
            services.answers[address] = _heard(ARABIC)
            assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC
        said = [SimpleNamespace(text=ARABIC)], SimpleNamespace(language="ar", duration=1.0)
        monkeypatch.setitem(stt._whisper_models, "base", SimpleNamespace(transcribe=lambda _path, language: said))
        monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=None))
        services.choose(stt_provider="faster-whisper", stt_model="base")
        assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC
    assert "Transcribed (ar" in caplog.text and ARABIC not in caplog.text


async def test_with_voice_off_a_telegram_note_goes_nowhere(services) -> None:
    services.choose(enabled=False)
    assert await _telegram_note(services, httpx.Response(200, content=AUDIO)) == (None, []) and not services.seen


@pytest.mark.parametrize("file", [
    httpx.Response(404), httpx.Response(200, headers={"content-length": str(MAX_VOICE_BYTES + 1)}),
    httpx.Response(200, content=AUDIO)], ids=["gone", "too large", "silent"])
async def test_the_sender_of_a_lost_telegram_note_is_told_once(services, file) -> None:
    """The silent one is written down as "Thank you.", as Whisper does: not the person's words."""
    services.choose(stt_provider="groq")
    services.answers[WRITERS["groq"][0]] = _heard("Thank you.")
    said, told = await _telegram_note(services, file)
    assert said is None and len(told) == 1 and "type your message" in told[0]


READERS = {
    "openai": ("https://api.openai.com/v1/audio/speech", "OPENAI_API_KEY", "input"),
    "nvidia": ("https://ai.api.nvidia.com/v1/tts/speech", "NVIDIA_API_KEY", "text"),
}


@pytest.mark.parametrize("service", READERS)
async def test_a_reply_is_read_by_the_chosen_service(services, monkeypatch, service) -> None:
    address, variable, field = READERS[service]
    monkeypatch.setattr(model_prices, "_today", lambda: "2026-12-25")
    monkeypatch.delenv("NVIDIA_TTS_URL", raising=False)
    monkeypatch.setenv(variable, f"{CHOSEN}\r")
    services.choose(tts_provider=service)
    services.answers[address] = httpx.Response(200, content=b"ID3 sound")
    assert await voice_helpers.synthesize_speech(f"**{ARABIC}** `rm -rf`") == b"ID3 sound"
    assert _asked(services) == [(address, f"Bearer {CHOSEN}")]
    assert json.loads(services.seen[0].content)[field] == ARABIC, "marks and code were read aloud, or words lost"
    for failure in (httpx.Response(401), httpx.Response(200, content=b""), httpx.ConnectError("cut")):
        services.answers[address] = failure
        assert await voice_helpers.synthesize_speech(ARABIC) is None, "a failed reading was sent as sound"
        assert CHOSEN not in str(tts.get_last_error())


@pytest.fixture
def edge(monkeypatch) -> list[str]:
    """The voices a stand-in for Edge TTS was asked for."""
    asked: list[str] = []

    async def stream():
        yield {"type": "audio", "data": b"sound"}

    def communicate(_text: str, voice: str) -> SimpleNamespace:
        asked.append(voice)
        return SimpleNamespace(stream=stream)

    monkeypatch.setitem(sys.modules, "edge_tts", SimpleNamespace(Communicate=communicate, __spec__=True))
    return asked


@pytest.mark.parametrize(("reply", "settings", "voice", "expected"), [
    (ARABIC, {}, "default", "ar-SA-HamedNeural"),
    (ENGLISH, {}, "auto", "en-US-AriaNeural"),
    (ARABIC, {"tts_voice_ar": "ar-KW-NouraNeural"}, "auto", "ar-KW-NouraNeural"),
    (ENGLISH, {"tts_voice_en": "en-GB-SoniaNeural"}, "auto", "en-GB-SoniaNeural"),
    (ARABIC, {}, "en-GB-SoniaNeural", "en-GB-SoniaNeural"),
])
async def test_unknown_service_uses_edge_voice_for_the_reply(services, edge, reply, settings, voice, expected):
    services.choose(**settings)
    assert await tts.synthesize(reply, provider="unknown-service", voice=voice) == b"sound"
    chunks = tts.synthesize_stream("1.", provider="unknown-service", voice=voice, reply=reply)
    assert [chunk async for chunk in chunks] == [b"sound"]
    assert edge == [expected, expected]


async def _live(text: str) -> bool:
    await routes_voice_ws._speak_reply(None, text, "edgetts")
    return True


@pytest.mark.parametrize("speak", [voice_helpers.synthesize_speech, _live,
                                   lambda text: TelegramAdapter(token="demo:bot").synthesize_reply(text)],
                         ids=["chat apps", "live voice", "telegram"])
@pytest.mark.parametrize(("saved", "arabic", "english"), [
    ({}, "ar-SA-HamedNeural", "en-US-AriaNeural"),
    ({"tts_voice": "auto", "tts_voice_ar": "ar-KW-NouraNeural"}, "ar-KW-NouraNeural", "en-US-AriaNeural"),
    ({"tts_voice": "ar-EG-SalmaNeural"}, "ar-EG-SalmaNeural", "ar-EG-SalmaNeural"),
    ({"tts_provider": "openai", "tts_voice": "nova", "tts_voice_ar": "ar-KW-NouraNeural"},  # OpenAI stopped it
     "ar-KW-NouraNeural", "en-US-AriaNeural"),
], ids=["nothing chosen", "one per language", "one for all", "a stopped service"])
async def test_a_reply_is_read_in_its_own_language(services, edge, monkeypatch, speak, saved, arabic, english) -> None:
    """Live voice speaks a sentence at a time, and "1." names no language:
    the English voice said every number of an Arabic list."""
    monkeypatch.setattr(model_prices, "_today", lambda: "2027-01-06")
    services.choose(**saved)
    assert await speak("لديك موعدان. 1. الطبيب يوم الأحد. 2. البنك.") and await speak(ENGLISH)
    assert set(edge[:-1]) == {arabic} and edge[-1] == english, edge
