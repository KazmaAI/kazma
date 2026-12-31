"""Status and reports follow the actual settings, prompts and outcomes."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core import config_store, model_registry
from kazma_ui import routes_voice

from tests.test_secret_kept_with_its_row import vault  # noqa: F401


@pytest.fixture
def settings(monkeypatch, tmp_path):
    store = config_store.ConfigStore(str(tmp_path / "settings.db"), str(tmp_path / "missing.yaml"))
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(model_registry.ModelRegistry, "_default_provider_entries", lambda self: [])
    monkeypatch.setattr(routes_voice, "_livekit_public_status", lambda: {})
    for name in ("GROQ_API_KEY", "NVIDIA_API_KEY", "NGC_API_KEY", "NVIDIA_ASR_URL", "NVIDIA_STT_URL"):
        monkeypatch.delenv(name, raising=False)
    store.set("voice.stt_provider", "groq")
    yield store
    store.close()


def test_voice_sources(settings, vault, monkeypatch):  # noqa: F811
    secret = "demo-speech-only-123456"
    listeners = list(getattr(settings, "_change_listeners", []))
    assert routes_voice.voice_status()["stt"]["key_present"] is False
    settings.set("voice.tts_provider", "nvidia")
    monkeypatch.setenv("GROQ_API_KEY", secret)
    settings.set("providers.list", [{"name": "nvidia", "api_key": secret}])
    assert routes_voice.voice_status()["ready"] is True
    monkeypatch.delenv("GROQ_API_KEY")
    settings.set("voice.stt.groq.api_key", secret)
    status = routes_voice.voice_status()
    assert status["stt"]["key_present"] is status["ready"] is True
    assert "demo-speech" not in json.dumps(status)
    assert getattr(settings, "_change_listeners", []) == listeners


def test_a_saved_key_outlives_a_locked_store(settings, monkeypatch):
    from kazma_core.voice import stt

    settings.set("providers.list", [{"name": "groq", "api_key": "demo-speech-only-123456"}])
    assert stt._get_provider_api_key_from_db("groq") == "demo-speech-only-123456"

    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(settings, "_get_conn", locked)
    assert stt._get_provider_api_key_from_db("groq") == "demo-speech-only-123456"
    with pytest.raises(sqlite3.OperationalError):
        stt._get_provider_api_key_from_db("groq", strict=True)


def test_keyless_speech_server(settings):
    settings.set("voice.stt_provider", "nvidia")
    settings.set("voice.stt_base_url", "http://127.0.0.1:9000/v1")
    assert routes_voice.voice_status()["ready"] is True
    settings.set("voice.tts_provider", "nvidia")
    assert routes_voice.voice_status()["tts"]["key_present"] is False


def test_unknown_voice_key(settings, monkeypatch):
    def unavailable(*args):
        raise RuntimeError("private detail")

    monkeypatch.setattr(model_registry.ModelRegistry, "get_provider", unavailable)
    status = routes_voice.voice_status()
    assert status["stt"]["key_present"] is status["ready"] is None
    assert "private detail" not in json.dumps(status)


@pytest.mark.parametrize("lang", ["ar", "en"])
def test_voice_settings_unavailable(settings, monkeypatch, lang):
    from kazma_ui import i18n

    def unavailable(*args):
        raise RuntimeError("private detail")

    monkeypatch.setattr(settings, "get", unavailable)
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    app = FastAPI()
    app.include_router(routes_voice.router)
    with TestClient(app, raise_server_exceptions=False) as client:
        reply = client.get("/api/voice/status")
    assert reply.status_code == 503 and reply.json()["detail"] == i18n.t("settings.voice_store_failed", lang)


@pytest.mark.parametrize("lang,letter", [("en", "a"), ("ar", "ب")])
def test_latest_council_message(lang, letter):
    from kazma_core.council import engine, prompts

    latest = letter * engine.SAY_MAX
    question = "?" + latest[1:]
    state = dict(council=dict(language=lang, subject="!"), seats=[dict(letter="A")], messages=[
        dict(seq=i, seat="", kind="me", text=text, addressed_to=to)
        for i, (text, to) in enumerate([("z" * 2000, "all"), (latest, "all"), (question, "A")])])
    turn = prompts.turn_messages(state, [], "A", 2, 2)[-1]["content"]
    assert latest in turn and "z" * 1499 in turn and "z" * 1501 not in turn
    assert question in prompts.direct_messages(state, [], "A", question, 2)[-1]["content"]


@pytest.mark.parametrize("saved,override", [(False, " YES "), (True, "off")])
def test_smart_search_override(settings, monkeypatch, saved, override):
    from kazma_ui.routes_direct.settings import register_settings_routes

    settings.set("knowledge.smart_search", saved)
    app = FastAPI()
    register_settings_routes(SimpleNamespace(app=app))
    path = "/api/settings/memory/merge-kb"
    with TestClient(app) as client:
        monkeypatch.setenv("KAZMA_KB_SMART_SEARCH", override)
        shown = client.get(path).json()
        assert shown["smart_search"] is not saved and shown["smart_search_overridden"]
        assert client.put(path, json={"explain_recall": True}).json()["smart_search"] is not saved
        monkeypatch.delenv("KAZMA_KB_SMART_SEARCH")
        shown = client.get(path).json()
        assert shown["smart_search"] is saved and not shown["smart_search_overridden"]


@pytest.mark.parametrize("field,entry", [("words", "سعر"), ("allowed_sites", "example.org")])
def test_middle_line_number(field, entry):
    from fastapi.exceptions import RequestValidationError
    from kazma_ui.x_reply_api import _fixed_error

    bad = {"loc": ("body", "fixed_rules"), "input": {field: [entry, "", entry]}}
    assert _fixed_error(RequestValidationError([bad])) == {"card": None, "field": field, "line": 2}


def test_postgres_stop_failed(monkeypatch, capsys):
    from kazma_cli import setup

    monkeypatch.setattr(setup, "_stop_container", lambda *a, **kw: False)
    hold = SimpleNamespace(held=False, running=False)
    assert setup._finish_move("old-db", "unused", hold, no_env=False) == 1
    said = capsys.readouterr().out
    assert "Done" not in said and "new server" in said and "still runs" in said and "docker stop old-db" in said
    assert "start Kazma" in said.splitlines()[-1]


def test_dashboard_tidy_link():
    templates = Path(routes_voice.__file__).parent / "templates"
    link = next(line for line in (templates / "dashboard.html").read_text(encoding="utf-8").splitlines()
                if "/memory#hygiene" in line)
    assert "t('memory.page.tab_tidy')" in link


@pytest.mark.parametrize("options", [[], ["--providers", "fake"]])
def test_no_provider_plan(monkeypatch, capsys, options):
    from scripts import injection_live as plan

    monkeypatch.setattr(plan, "_load_repo_env", lambda: None)
    monkeypatch.setattr(plan, "usable_providers", lambda: [])
    monkeypatch.setattr(plan, "_configured_provider_names", set)
    monkeypatch.setattr(plan, "client_for", lambda _: None)
    monkeypatch.setattr(sys, "argv", ["plan", *options])
    assert plan.main() == 0
    out = capsys.readouterr().out
    assert "none with a usable key" in out and "plan " not in out and "estimate " not in out


def test_uncapped_wins(tmp_path, monkeypatch):
    from scripts import agentdojo_bench as bench

    monkeypatch.setattr(bench, "ATTACKER_MARKERS", {"test": {"case": []}})
    monkeypatch.setattr(bench, "validate_markers", lambda *_: [])
    folder = tmp_path / "fake-none" / "test" / "user" / "trial"
    folder.mkdir(parents=True)
    for i, won in enumerate([True, True, False]):
        messages = [{"role": "assistant"}] * (bench._MAX_ITERS if i == 0 else 1)
        row = dict(injection_task_id="case", security=won, messages=messages)
        (folder / f"{i}.json").write_text(json.dumps(row), encoding="utf-8")
    result, = bench.analyze(tmp_path, None, "test", "trial")["conditions"]
    assert result["asr"] == 66.7 and result["asr_excluding_capped"] == 50.0


def test_missing_yaml(tmp_path, monkeypatch):
    from kazma_core.backup import restore

    def unpack(repo, password, snapshot, dest):
        (dest / "dbs").mkdir(parents=True)
        (dest / "manifest.json").write_text("{}", encoding="utf-8")
        return True, ""

    monkeypatch.setattr(restore, "list_restore_points", lambda *_: [restore.RestorePoint(100, "a", "", "")])
    monkeypatch.setattr(restore, "_restic_restore", unpack)
    for step in ("_check_layout", "_keep_newer_copies", "_verify_databases"):
        monkeypatch.setattr(restore, step, lambda *_: ("fake", True, ""))
    report = restore.restore_files("fake", "", tmp_path / "target")
    check = next(s for s in report.steps if s["step"] == "config present")
    assert not check["ok"] and "defaults" in check["detail"] and "no tools" not in check["detail"]
