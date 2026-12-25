"""Voice: a recording is written down by the service the person chose, and a
reply is read aloud in the language it is written in.

What can go wrong for the owner: the key of one company is sent to another;
a voice note is lost and nobody says why, or words nobody said are sent as
theirs; an Arabic answer is read by an English voice nobody can follow. Every
service here is a stand-in: nothing leaves this computer.
"""

from __future__ import annotations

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
from kazma_ui import routes_voice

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
    ("groq", "auto"): {}, ("groq", "ar"): {"language": ["ar"]},
    ("nvidia", "auto"): {}, ("nvidia", "ar"): {"language": ["ar"]},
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


# ── what a person says ──────────────────────────────────────────────────


@pytest.mark.parametrize(("language", "words"), [("auto", ENGLISH), ("ar", ARABIC)])
@pytest.mark.parametrize("service", WRITERS)
async def test_a_recording_is_written_down_by_the_chosen_service(services, service, language, words) -> None:
    address, _variable = WRITERS[service]
    services.choose(stt_provider=service, stt_language=language, stt_api_key=CHOSEN)
    services.answers[address] = _heard(f" {words} ")

    assert await voice_helpers.transcribe_audio(AUDIO, filename="voice.ogg") == words

    assert _asked(services) == [(address, f"Bearer {CHOSEN}")], "the recording did not go to the chosen service alone"
    sent, form = services.seen[0].content, _form(services.seen[0])
    assert AUDIO in sent and b'filename="audio.ogg"' in sent, "the recording was not sent as it was made"
    wanted = LANGUAGE_FIELDS[service, language]
    assert {k: v for k, v in form.items() if k in wanted or k.startswith("language")} == wanted


@pytest.mark.parametrize("failure", [
    httpx.Response(401), httpx.Response(500), httpx.Response(200, text="<html>sign in</html>"),
    httpx.ConnectError("cut"),
], ids=["refused", "down", "a web page", "cut off"])
async def test_a_failed_service_hands_the_recording_on_without_its_key(services, failure) -> None:
    chosen, openai, groq = (WRITERS[name][0] for name in ("cohere", "openai", "groq"))
    services.choose(stt_provider="cohere", stt_api_key=CHOSEN)
    services.answers.update({chosen: failure, openai: httpx.Response(500), groq: _heard(ARABIC)})

    assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC

    assert _asked(services) == [(chosen, f"Bearer {CHOSEN}"), (openai, "Bearer demo-key-of-openai"),
                                (groq, "Bearer demo-key-of-groq")], "a key went to another company"


async def test_a_service_kazma_does_not_know_never_gives_its_key_to_openai(services) -> None:
    services.answers[WRITERS["openai"][0]] = _heard(ENGLISH)
    assert await stt.transcribe(AUDIO, provider="another-company", api_key=CHOSEN) == ENGLISH
    assert _asked(services) == [(WRITERS["openai"][0], "Bearer demo-key-of-openai")]


async def test_nobody_is_given_words_for_a_silent_recording(services) -> None:
    """Another service asked about silence makes a sentence up, and the
    sentence would be sent to Kazma as the person's own."""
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


@pytest.mark.parametrize(("service", "failure", "reason"), [
    ("groq", httpx.Response(401), "check the API key"), ("groq", httpx.Response(413), "too large"),
    ("groq", httpx.ConnectError("cut"), "could not be reached"),
    ("groq", httpx.Response(200, text="<html>"), "Transcription failed"),
    ("nvidia", None, "NVIDIA chat is not ASR"),
])
def test_the_page_says_why_the_chosen_service_failed(services, monkeypatch, caplog, service, failure, reason) -> None:
    """Not why the last one tried did: "OpenAI API key not configured" sends
    a person who chose Groq to the wrong setting."""
    monkeypatch.delenv("OPENAI_API_KEY")
    services.choose(stt_provider=service, stt_api_key=CHOSEN, **({} if failure else {"stt_base_url": ""}))
    services.answers[WRITERS[service][0]] = failure
    app = FastAPI()
    app.include_router(routes_voice.router)
    with caplog.at_level(logging.DEBUG):
        answer = TestClient(app).post("/api/voice/stt", files={"file": ("voice.webm", AUDIO, "audio/webm")})
    assert answer.status_code == 502 and service in answer.json()["detail"] and reason in answer.json()["detail"]
    assert CHOSEN not in answer.text + caplog.text, "the key was shown"


async def test_with_other_people_in_kazma_their_words_stay_out_of_the_log(services, monkeypatch, caplog) -> None:
    """The log is the admin's to read, and each person's space is their own."""
    monkeypatch.setattr(scope, "_enforced", True)
    with caplog.at_level(logging.INFO):
        for service, (address, _variable) in WRITERS.items():
            services.choose(stt_provider=service)
            services.answers[address] = _heard(ARABIC)
            assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC
    assert "Transcribed" in caplog.text and ARABIC not in caplog.text


# ── a Telegram voice note ───────────────────────────────────────────────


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


async def test_a_telegram_note_is_written_down_with_the_key_saved_in_settings(services, monkeypatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY")
    services.choose(stt_provider="groq", stt_api_key=CHOSEN)
    services.answers[WRITERS["groq"][0]] = _heard(ARABIC)
    assert await _telegram_note(services, httpx.Response(200, content=AUDIO)) == (ARABIC, [])
    assert (WRITERS["groq"][0], f"Bearer {CHOSEN}") in _asked(services)


@pytest.mark.parametrize("file", [
    httpx.Response(404), httpx.Response(200, headers={"content-length": str(MAX_VOICE_BYTES + 1)}, content=b""),
    httpx.Response(200, content=AUDIO),
], ids=["gone", "too large", "silent"])
async def test_the_sender_of_a_lost_telegram_note_is_told_once(services, file) -> None:
    """The silent one is answered "Thank you.", as Whisper does: not the
    person's words, so not handed to Kazma as theirs."""
    services.choose(stt_provider="groq")
    services.answers[WRITERS["groq"][0]] = _heard("Thank you.")
    said, told = await _telegram_note(services, file)
    assert said is None and len(told) == 1 and "type your message" in told[0]


# ── a reply read aloud ──────────────────────────────────────────────────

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

    class Communicate:
        def __init__(self, _text: str, voice: str) -> None:
            asked.append(voice)

        async def stream(self):
            yield {"type": "audio", "data": b"sound"}

    monkeypatch.setitem(sys.modules, "edge_tts", SimpleNamespace(Communicate=Communicate))
    return asked


async def _live(text: str) -> bytes:
    voice = str(voice_helpers.live_voice_settings()["tts_voice"])
    return b"".join([chunk async for chunk in tts.synthesize_stream(text, voice=voice)])


@pytest.mark.parametrize("speak", [voice_helpers.synthesize_speech, _live,
                                   lambda text: TelegramAdapter(token="demo:bot").synthesize_reply(text)],
                         ids=["chat apps", "live voice", "telegram"])
@pytest.mark.parametrize(("saved", "arabic", "english"), [
    ({}, "ar-SA-HamedNeural", "en-US-AriaNeural"),
    ({"tts_voice": "auto", "tts_voice_ar": "ar-KW-NouraNeural"}, "ar-KW-NouraNeural", "en-US-AriaNeural"),
    ({"tts_voice": "ar-EG-SalmaNeural"}, "ar-EG-SalmaNeural", "ar-EG-SalmaNeural"),
], ids=["nothing chosen", "one per language", "one for all"])
async def test_a_reply_is_read_in_its_own_language(services, edge, speak, saved, arabic, english) -> None:
    services.choose(**saved)
    assert await speak(ARABIC) and await speak(ENGLISH)
    assert edge == [arabic, english]
