"""The speech key saved in Settings, Voice belongs to the service it was typed for.

What can go wrong for the owner: they choose another service, and the key of
the first company is sent to the second one with every recording. Every service
here is a stand-in: nothing leaves this computer.
"""

from __future__ import annotations

import sqlite3
import threading
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.config_store import get_config_store
from kazma_core.settings_restore import backup_text, restore
from kazma_core.voice import stt, stt_keys
from kazma_ui.settings import create_settings_router

from kazma_gateway.adapters import voice_helpers
from tests.test_media_models import api  # noqa: F401 -- the stand-in for every service
from tests.test_secret_kept_with_its_row import vault  # noqa: F401 -- a fixture
from tests.test_voice_reaches_the_right_service import (
    ARABIC,
    AUDIO,
    WRITERS,
    _asked,
    _heard,
    _live_hears,
    _page,
    _telegram_note,
    services,  # noqa: F401 -- a fixture
)

TYPED, LATER, SHOWN = "demo-key-typed-in-settings", "demo-key-typed-later", "********"
ADDRESS = "http://speech.example:9000/v1"


@pytest.fixture
def form() -> Any:
    """Settings, Voice, as its page sends it: ``form(provider, key)`` saves and
    answers what the key's box shows then; ``form()`` opens the page."""
    app = FastAPI()
    app.include_router(create_settings_router(None, get_config_store(), None))
    page = TestClient(app)

    def send(provider: str = "", key: str = "", address: str = ADDRESS) -> str:
        if not provider:
            return page.get("/api/settings/voice").json()["stt_api_key"]
        saved = page.put("/api/settings/voice", json={"enabled": True, "stt_provider": provider, "stt_api_key": key,
                                                      "stt_base_url": address})
        assert saved.status_code == 200 and saved.json()["status"] == "ok", saved.text
        return saved.json()["stt_api_key"]

    return send


async def _hears(door: str, services: Any) -> str:  # noqa: F811
    if door == "the page":
        return _page().json()["text"]
    if door == "live voice":
        return await _live_hears()
    if door == "telegram":
        return (await _telegram_note(services, httpx.Response(200, content=AUDIO)))[0]
    return await voice_helpers.transcribe_audio(AUDIO)


@pytest.mark.parametrize("door", ["the page", "live voice", "telegram", "the other chat apps"])
async def test_a_key_is_used_for_its_own_service_alone(services, form, door) -> None:  # noqa: F811
    services.answers.update({address: _heard(ARABIC) for address, _variable in WRITERS.values()})
    assert form("openai", TYPED) == SHOWN
    assert await _hears(door, services) == ARABIC and _asked(services)[-1] == (WRITERS["openai"][0], f"Bearer {TYPED}")
    assert form("groq", SHOWN) == form() == "", "the box shows a key that this service does not have"
    assert await _hears(door, services) == ARABIC
    assert _asked(services)[-1] == (WRITERS["groq"][0], "Bearer demo-key-of-groq"), "OpenAI's key went to Groq"
    assert form("openai") == form() == SHOWN, "the key was lost on the way"
    assert await _hears(door, services) == ARABIC and _asked(services)[-1] == (WRITERS["openai"][0], f"Bearer {TYPED}")


async def test_a_new_key_belongs_to_the_service_chosen_with_it(services, form) -> None:  # noqa: F811
    services.answers.update({address: _heard(ARABIC) for address, _variable in WRITERS.values()})
    form("openai", TYPED)
    assert form("groq", LATER) == SHOWN
    await voice_helpers.transcribe_audio(AUDIO)
    assert form("openai") == SHOWN, "a key typed for another service took this one's place"
    await voice_helpers.transcribe_audio(AUDIO)
    assert form("openai", "   ") == SHOWN
    await voice_helpers.transcribe_audio(AUDIO)
    assert _asked(services) == [(WRITERS["groq"][0], f"Bearer {LATER}"), *[(WRITERS["openai"][0], f"Bearer {TYPED}")] * 2]


@pytest.mark.parametrize("before", ["Groq", ""], ids=["chosen", "never chosen, so OpenAI"])
async def test_the_one_key_of_an_older_kazma_goes_to_its_service_at_the_next_start(services, form, vault, before) -> None:  # noqa: F811
    was = before.lower() or "openai"
    store = get_config_store()
    services.choose(**({"stt_provider": before} if before else {}))
    services.answers.update({address: _heard(ARABIC) for address, _variable in WRITERS.values()})
    store.set(stt_keys.OLD_KEY, TYPED, "voice")
    store.reconcile_from_yaml()
    store.set("voice.stt_provider", "cohere", "voice")  # any page, tool or restore that writes only this
    store.reconcile_from_yaml()
    await voice_helpers.transcribe_audio(AUDIO)
    assert form() == "" and form(was) == SHOWN
    await voice_helpers.transcribe_audio(AUDIO)
    assert _asked(services) == [(WRITERS["cohere"][0], "Bearer demo-key-of-cohere"), (WRITERS[was][0], f"Bearer {TYPED}")]
    assert store.snapshot("voice").stored(stt_keys.OLD_KEY) is None


async def test_an_old_key_is_not_given_to_a_guess_or_over_a_newer_one(services, form, caplog) -> None:  # noqa: F811
    store = get_config_store()
    services.choose(stt_provider="faster-whisper")
    store.set(stt_keys.OLD_KEY, TYPED, "voice")
    store.reconcile_from_yaml()
    assert [stt.saved_key(service) for service in WRITERS] == [None] * 4 and store.get(stt_keys.OLD_KEY) == TYPED
    assert "type it again" in caplog.text.lower() and TYPED not in caplog.text
    assert form("openai", LATER) == SHOWN and store.snapshot("voice").stored(stt_keys.OLD_KEY) is None
    store.set(stt_keys.OLD_KEY, TYPED, "voice")
    store.reconcile_from_yaml()
    assert stt.saved_key("openai") == LATER


def test_a_key_in_kazma_yaml_belongs_to_the_service_named_there() -> None:
    from kazma_core.config_store import shipped_settings

    written = {"voice": {"stt_provider": "groq", "stt_api_key": TYPED, "tts_reply": True}}
    assert sorted(shipped_settings(written)) == [("voice.stt.groq.api_key", TYPED, "voice"),
                                                 ("voice.stt_provider", "groq", "voice"), ("voice.tts_reply", True, "voice")]


async def test_a_restored_backup_brings_each_key_back_to_its_service(services, form, vault) -> None:  # noqa: F811
    store = get_config_store()
    services.answers.update({address: _heard(ARABIC) for address, _variable in WRITERS.values()})
    form("openai", TYPED)
    form("groq")
    kept = backup_text(store)
    store.reset_all()
    restore(kept, store)
    await voice_helpers.transcribe_audio(AUDIO)
    assert _asked(services) == [(WRITERS["groq"][0], "Bearer demo-key-of-groq")] and form("openai") == SHOWN


async def test_the_nvidia_key_goes_to_the_address_it_was_typed_for(services, form) -> None:  # noqa: F811
    """The one service whose address is typed: another address is another company's server."""
    other = "http://other.example/v1"
    services.answers.update({WRITERS["nvidia"][0]: _heard(ARABIC), other + "/audio/transcriptions": _heard(ARABIC)})
    assert form("nvidia", TYPED) == SHOWN
    await voice_helpers.transcribe_audio(AUDIO)
    assert form("nvidia", SHOWN, other) == ""
    await voice_helpers.transcribe_audio(AUDIO)
    assert form("nvidia", "", ADDRESS + "/") == SHOWN
    get_config_store().set("voice.stt_base_url", other, "voice")  # any page, tool or restore that writes only this
    await voice_helpers.transcribe_audio(AUDIO)
    keys = [key for _address, key in _asked(services)]
    assert keys == [f"Bearer {TYPED}", "Bearer demo-key-of-nvidia", "Bearer demo-key-of-nvidia"]


async def test_the_next_service_is_asked_with_the_key_saved_for_it(services, form, monkeypatch) -> None:  # noqa: F811
    """The chosen service is down, and the only OpenAI key is the one typed in Settings, Voice."""
    monkeypatch.delenv("OPENAI_API_KEY")
    services.answers.update({WRITERS["cohere"][0]: httpx.Response(500), WRITERS["openai"][0]: _heard(ARABIC)})
    form("openai", TYPED)
    form("cohere")
    assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC
    assert _asked(services) == [(WRITERS["cohere"][0], "Bearer demo-key-of-cohere"),
                                (WRITERS["openai"][0], f"Bearer {TYPED}")]
    assert await stt.transcribe(AUDIO, provider="a service Kazma does not know") == ARABIC
    assert _asked(services)[-1] == (WRITERS["openai"][0], f"Bearer {TYPED}")


async def test_a_recording_is_still_written_down_when_the_settings_cannot_be_read(services, monkeypatch, caplog) -> None:  # noqa: F811
    services.answers[WRITERS["groq"][0]] = _heard(ARABIC)
    asked_on = []

    def locked(prefix: str) -> None:
        asked_on.append(threading.current_thread())
        raise sqlite3.OperationalError(f"database is locked {TYPED}")

    monkeypatch.setattr(get_config_store(), "snapshot", locked)
    assert await stt.transcribe(AUDIO, provider="groq") == ARABIC
    assert await stt.transcribe(AUDIO, provider="groq", api_key=LATER) == ARABIC
    assert _asked(services) == [(WRITERS["groq"][0], "Bearer demo-key-of-groq"), (WRITERS["groq"][0], f"Bearer {LATER}")]
    assert "speech key" in caplog.text and TYPED not in caplog.text
    assert len(asked_on) == 1 and asked_on[0] is not threading.main_thread(), "read on the server's loop"
