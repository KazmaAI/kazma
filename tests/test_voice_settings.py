"""Voice changes only the submitted settings, including on an older page."""

from __future__ import annotations

from kazma_core.voice.stt_keys import saved_key
from kazma_ui.i18n import t

from tests.test_settings_scope import settings_client  # noqa: F401

PATH = "/api/settings/voice"
MASK = "********"


def test_one_voice_setting_at_a_time(settings_client, caplog):
    page, store = settings_client
    chosen = dict(enabled=True, tts_reply=False, stt_provider="faster-whisper", stt_model="small",
                  stt_base_url="https://local.example", stt_language="ar", cloud_when_local_unavailable=True,
                  tts_provider="kokoro", tts_voice="auto", tts_voice_en="en-A", tts_voice_ar="ar-B",
                  tts_output_format="opus", livekit_url="wss://live.example", livekit_api_key="demo-live-key",
                  livekit_api_secret="demo-live-secret", stt_api_key="")
    assert page.put(PATH, json=chosen).is_success
    chosen.update(livekit_api_key=MASK, livekit_api_secret=MASK)
    assert page.get(PATH).json() == chosen
    for patch in ({"enabled": False}, {}, {"stt_provider": "nvidia"}, {"stt_api_key": "demo-speech-key"},
                  {"stt_base_url": ""}, {"cloud_when_local_unavailable": False}, {"livekit_url": ""}):
        reply = page.put(PATH, json=patch)
        chosen.update(patch)
        if "stt_api_key" in patch:
            chosen["stt_api_key"] = MASK
            assert saved_key("nvidia", store) == patch["stt_api_key"]
        if "stt_base_url" in patch:
            chosen["stt_api_key"] = ""
        assert page.get(PATH).json() == chosen
        assert reply.json() == {"status": "ok", **chosen}
    stale = {"stt_key_for": ["nvidia", "https://local.example"], "stt_api_key": "demo-stale-key"}
    assert page.put(PATH, json=stale).status_code == 409
    assert not saved_key("nvidia", store)
    page.put(PATH, json={"stt_base_url": "https://local.example "})  # pasted with a space, and shown with it
    assert page.put(PATH, json={**stale, "stt_key_for": ["nvidia", "https://local.example "]}).is_success
    assert not any(key in caplog.text for key in ("demo-live-key", "demo-live-secret", "demo-speech-key", "demo-stale-key"))


def test_voice_read_and_write_failures(settings_client, monkeypatch, caplog):
    page, store = settings_client
    with monkeypatch.context() as patch:
        patch.setattr(store, "batch_set", lambda rows: 0)
        assert not page.put(PATH, json={"enabled": True}).is_success

    def locked(prefix):
        raise OSError("locked demo-speech-key")

    monkeypatch.setattr(store, "snapshot", locked)
    assert page.get(PATH).status_code == 503
    reply = page.put(PATH, json={"enabled": True})
    assert reply.status_code == 503 and reply.json()["saved"]
    assert "demo-speech-key" not in reply.text + caplog.text
    assert store.get("voice.enabled") is True
    for key in ("settings.voice_load_failed", "settings.voice_save_unknown", "spaces.refused.try_again"):
        assert key != t(key, "en") != t(key, "ar") != key
