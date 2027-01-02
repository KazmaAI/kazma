"""The speech key saved in Settings, Voice belongs to the service it was typed for.

What can go wrong for the owner: they choose another service, and the key of
the first company is sent to the second one with every recording. Every service
here is a stand-in: nothing leaves this computer.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.config_store import ConfigStore, ConfigStoreUnavailableError, get_config_store
from kazma_core.safety.protected_config import is_protected_config_key
from kazma_core.security.vault import reset_posture_cache
from kazma_core.settings_restore import backup_text, restore
from kazma_core.tenant_context import tenant_scope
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


def _whose(store: Any = None) -> list[str]:
    return [service for service in WRITERS if stt_keys.saved_key(service, store)]


def _older(store: Any, **voice: Any) -> None:
    """What an older Kazma left: one key, saved in a person's request."""
    with tenant_scope("default"):
        for name, value in {"enabled": True, "stt_base_url": ADDRESS, "stt_api_key": TYPED, **voice}.items():
            store.set(f"voice.{name}", value, "voice")


@pytest.mark.parametrize("production", ["", "1"], ids=["one computer", "Docker"])
@pytest.mark.parametrize("before", ["Groq", "nvidia", ""], ids=["chosen", "nvidia", "never chosen, so OpenAI"])
async def test_the_one_key_of_an_older_kazma_stays_with_its_service(services, form, vault, monkeypatch, before, production) -> None:  # noqa: F811
    monkeypatch.setenv("KAZMA_PRODUCTION", production)
    reset_posture_cache()
    was, store = before.lower() or "openai", get_config_store()
    services.answers.update({address: _heard(ARABIC) for address, _variable in WRITERS.values()})
    _older(store, **({"stt_provider": before} if before else {}))
    store.reconcile_from_yaml()
    with tenant_scope("default"):
        await voice_helpers.transcribe_audio(AUDIO)
        store.set("voice.stt_provider", "cohere", "voice")  # any page, tool or restore that writes only this
    store.reconcile_from_yaml()
    with tenant_scope("default"):
        await voice_helpers.transcribe_audio(AUDIO)
        assert _whose() == [was]
        assert form() == "" and form(was) == SHOWN
        assert form(was, "", "http://other.example/v1") == ("" if was == "nvidia" else SHOWN), "its key is for the first address"
        assert form(was, LATER) == SHOWN
        await voice_helpers.transcribe_audio(AUDIO)
    assert _asked(services) == [(WRITERS[was][0], f"Bearer {TYPED}"), (WRITERS["cohere"][0], "Bearer demo-key-of-cohere"),
                                (WRITERS[was][0], f"Bearer {LATER}")]


@pytest.mark.parametrize("production", ["", "1"], ids=["readable", "not readable here"])
def test_the_page_writes_down_whose_the_old_key_is_before_another_is_chosen(form, vault, monkeypatch, production) -> None:  # noqa: F811
    """The start could not, or an older backup was restored since."""
    monkeypatch.setenv("KAZMA_PRODUCTION", production)
    reset_posture_cache()
    _older(get_config_store(), stt_provider="groq")
    form("cohere")
    with tenant_scope("default"):
        assert _whose() == ["groq"]


def test_an_old_key_beside_a_service_without_keys_is_given_to_nobody(form, caplog) -> None:
    store = get_config_store()
    _older(store, stt_provider="faster-whisper")
    store.reconcile_from_yaml()
    store.reconcile_from_yaml()
    assert [form(service) for service in WRITERS] == [""] * 4
    assert caplog.text.lower().count("type it again") == 1 and TYPED not in caplog.text


def test_a_start_goes_on_when_whose_the_key_is_cannot_be_written(form, monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO)
    store = get_config_store()
    store.reconcile_from_yaml()
    _older(store, stt_provider="groq")
    with monkeypatch.context() as patch:
        patch.setattr(store, "batch_set", lambda rows: (_ for _ in ()).throw(ConfigStoreUnavailableError()))
        store.reconcile_from_yaml()
    assert "next start tries again" in caplog.text and form() == SHOWN
    store.reconcile_from_yaml()
    assert "belongs to groq alone" in caplog.text and TYPED not in caplog.text
    assert is_protected_config_key(stt_keys.OLD_KEY_FOR), "a tool could give the key to another company"


def test_a_key_in_kazma_yaml_belongs_to_the_service_chosen_at_the_first_start(tmp_path) -> None:
    written = tmp_path / "kazma.yaml"
    written.write_text(f"voice:\n  stt_provider: openai\n  stt_api_key: {TYPED}\n", encoding="utf-8")
    store = ConfigStore(str(tmp_path / "s.db"), str(written))
    store.set("voice.stt_provider", "groq", "voice")
    for chosen in ("groq", "cohere"):
        store.reconcile_from_yaml()
        assert _whose(store) == ["groq"], chosen
        store.set("voice.stt_provider", "cohere", "voice")


async def test_a_restored_backup_brings_each_key_back_to_its_service(services, form, vault) -> None:  # noqa: F811
    store = get_config_store()
    services.answers.update({address: _heard(ARABIC) for address, _variable in WRITERS.values()})
    form("openai", TYPED)
    form("groq")
    kept, _emptied = backup_text(store), store.reset_all()
    restore(kept, store)
    await voice_helpers.transcribe_audio(AUDIO)
    assert _asked(services) == [(WRITERS["groq"][0], "Bearer demo-key-of-groq")] and form("openai") == SHOWN


@pytest.mark.parametrize("address", [ADDRESS, ""], ids=["typed address", "no address"])
def test_a_restore_never_changes_whose_an_old_key_is(form, vault, address) -> None:  # noqa: F811
    store = get_config_store()
    _older(store, stt_provider="nvidia", stt_base_url=address)
    assert _whose() == ["nvidia"], "used as before until the start"
    store.reconcile_from_yaml()
    kept = backup_text(store)
    store.reset_all()
    restore(kept, store)
    store.reconcile_from_yaml()
    assert form("nvidia", "", ADDRESS + "/other") == "" and form("nvidia", "", address) == SHOWN
    store.reset_all()
    _older(store, stt_provider="groq")
    store.reconcile_from_yaml()
    restore(kept, store)  # the backup of another install, whose old key was NVIDIA's
    store.reconcile_from_yaml()
    assert _whose() == ["groq"]


def test_a_nvidia_key_is_used_again_after_a_reset_and_a_restore(form, vault) -> None:  # noqa: F811
    store = get_config_store()
    form("nvidia", TYPED)
    kept = backup_text(store)
    store.reset_all()
    restore(kept, store)
    assert form() == SHOWN and form("nvidia", "", ADDRESS + "/other") == ""


def test_an_old_key_that_arrives_later_moves_no_newer_one(form) -> None:
    """From an older bundle: the newer key would go to the older one's address."""
    store = get_config_store()
    form("nvidia", LATER, ADDRESS + "/other")
    _older(store, stt_provider="nvidia")
    store.reconcile_from_yaml()
    assert _whose() == [] and form("nvidia", "", ADDRESS + "/other") == SHOWN


async def test_the_nvidia_key_goes_to_the_address_it_was_typed_for(services, form) -> None:  # noqa: F811
    """The one service whose address is typed: another address is another company's server."""
    other = "http://other.example/v1"
    services.answers.update({WRITERS["nvidia"][0]: _heard(ARABIC), other + "/audio/transcriptions": _heard(ARABIC)})
    assert form("nvidia", TYPED) == SHOWN and get_config_store().get(stt_keys.OLD_KEY_FOR) is None
    await voice_helpers.transcribe_audio(AUDIO)
    assert form("nvidia", SHOWN, other) == ""
    await voice_helpers.transcribe_audio(AUDIO)
    assert form("nvidia", "", ADDRESS + "/") == SHOWN
    store = get_config_store()
    kept = backup_text(store)
    assert form("nvidia", LATER, other) == SHOWN
    assert "voice.stt_base_url" in restore(kept, store)["plan"]["refused"]
    assert store.get("voice.stt_base_url") == other and form() == SHOWN
    await voice_helpers.transcribe_audio(AUDIO)
    keys = [key for _address, key in _asked(services)]
    assert keys == [f"Bearer {TYPED}", "Bearer demo-key-of-nvidia", f"Bearer {LATER}"] and _asked(services)[-1][0] == other + "/audio/transcriptions"


async def test_the_next_service_is_asked_with_the_key_saved_for_it(services, form, monkeypatch) -> None:  # noqa: F811
    """The chosen service is down, and the only OpenAI key is the one typed in Settings, Voice."""
    monkeypatch.delenv("OPENAI_API_KEY")
    services.answers.update({WRITERS["cohere"][0]: httpx.Response(500), WRITERS["openai"][0]: _heard(ARABIC)})
    assert form("openai", TYPED) == SHOWN and form("cohere") == ""
    assert await voice_helpers.transcribe_audio(AUDIO) == ARABIC
    assert _asked(services) == [(WRITERS["cohere"][0], "Bearer demo-key-of-cohere"),
                                (WRITERS["openai"][0], f"Bearer {TYPED}")]
    store = await asyncio.to_thread(get_config_store)
    await asyncio.to_thread(store.set, "safety.cloud_when_local_unavailable", True, "safety")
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
