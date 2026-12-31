"""A temporary read failure must not become a permanent choice."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from kazma_core import agent_runner, config_store, container_engine, docker_cli
from kazma_core.observability import outage_pages as pages


@pytest.mark.parametrize("level, expected", [("", "WARNING"), ("DEBUG", "DEBUG"), ("unset", "DEBUG")])
def test_logging_recovers_in_place(tmp_path, level, expected):
    # Isolate dictConfig and its writer from pytest's own handlers.
    script = """
import logging, sys
from unittest.mock import Mock
from kazma_core import logging_config as logs, config_store, config_loader
store = Mock()
config_store.get_config_store = lambda: store
config_loader.install_yaml_section = lambda *_: {}
unset = sys.argv[1] == "unset"
store.get.side_effect = {}.get if unset else OSError()
logs.setup_logging(None if unset else sys.argv[1] or None)
handlers = logs._written_handlers
file, = [h for h in handlers if h.name == "file"]
logging.info("before-recovery")
store.get.side_effect = {"logging.level":"WARNING", "logging.format":"json", "logging.retention_days":19}.get
assert logs.setup_logging() == sys.argv[2], "boot level persisted"
assert handlers == logs._written_handlers and file.backupCount == (7 if unset else 19), file.backupCount
assert all(h.level == logging.getLevelName(sys.argv[2]) for h in handlers)
logging.warning("after-recovery")
store.get.reset_mock()
logs.setup_logging()
store.get.assert_not_called()
assert logs._stop_log_writer()
"""
    path = tmp_path / "boot.log"
    env = dict(os.environ, KAZMA_LOG_FILE=str(path), KAZMA_LOG_LEVEL="DEBUG",
               KAZMA_LOG_FORMAT="text", KAZMA_LOG_RETENTION_DAYS="7")
    result = subprocess.run([sys.executable, "-c", script, level, expected], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    log = path.read_text(encoding="utf-8")
    assert log.count("before-recovery") == log.count("after-recovery") == log.count("Logging initialised") == 1
    last = log.splitlines()[-1]
    assert last.endswith("after-recovery") if level == "unset" else json.loads(last)["message"] == "after-recovery"


def test_logging_after_wait(monkeypatch):
    from kazma_core.db import availability
    from kazma_ui.app import KazmaAppBuilder

    events = []
    monkeypatch.setattr(availability._state, "on_wrong", None)
    monkeypatch.setattr("kazma_core.logging_config.setup_logging", lambda: events.append("log"))
    monkeypatch.setattr("kazma_core.config_availability.wait_for_settings_store",
                        lambda *a, **kw: events.append("ready"))
    monkeypatch.setattr("kazma_core.security.boot_guard.open_switches_refusal", Mock(side_effect=StopIteration))
    with pytest.raises(StopIteration):
        KazmaAppBuilder._bootstrap_services(Mock())
    assert events[-2:] == ["ready", "log"]


@pytest.fixture
def engine_store(monkeypatch):
    store = Mock()
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(container_engine, "_recorded_engine", lambda: "kazma")
    monkeypatch.setattr(docker_cli, "_context_exists", lambda _: True)
    for key in ("DOCKER_CONTEXT", "DOCKER_HOST", docker_cli.ENGINE_BY_CHOICE_ENV):
        monkeypatch.setenv(key, "")
    for key in ("_applied", "_applied_said", "_engine_choice", "_choice_applied"):
        monkeypatch.setattr(docker_cli, key, getattr(docker_cli, key))
    monkeypatch.setattr(docker_cli, "_choice_applied", False)
    monkeypatch.setattr(docker_cli, "_retry_at", None)
    store.get.side_effect = OSError("unreadable")
    return store


@pytest.mark.parametrize("previous", ["desktop", ""])
def test_engine_keeps_choice(engine_store, previous):
    docker_cli.apply_engine_choice(previous)
    container_engine.apply_engine_setting()
    assert container_engine.engine_setting() == previous
    assert os.getenv("DOCKER_CONTEXT") == ("desktop-linux" if previous else None)


def test_engine_retries_first_lookup(engine_store, monkeypatch):
    docker_cli._apply_stored_choice_once()
    assert os.environ["DOCKER_CONTEXT"] == "kazma-engine"
    engine_store.get.side_effect = None
    engine_store.get.return_value = "desktop"
    docker_cli._apply_stored_choice_once()
    assert engine_store.get.call_count == 1  # not at every docker call
    monkeypatch.setattr(docker_cli, "_retry_at", 0.0)  # the wait is over
    docker_cli._apply_stored_choice_once()
    docker_cli._apply_stored_choice_once()
    assert engine_store.get.call_count == 2  # read, so no further look
    assert os.environ["DOCKER_CONTEXT"] == "desktop-linux"


def test_engine_page(engine_store, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_ui.settings import create_settings_router

    docker_cli.apply_engine_choice("desktop")
    monkeypatch.setattr(docker_cli, "engine_installed", lambda _: True)
    app = FastAPI()
    app.include_router(create_settings_router(Mock(), engine_store, Mock()))
    body = TestClient(app).get("/api/settings/containers").json()
    assert body["engine"] is None and body["effective"] == "desktop"


def test_unreadable_notes(monkeypatch, tmp_path):
    path = tmp_path / "notes.json"
    monkeypatch.setattr(pages, "_file", lambda: path)
    pages.note_outage_page("keep", since=1)
    pages.note_outage_page("settle", since=2)
    original = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", Mock(side_effect=PermissionError()))
        pages.note_outage_page("new", since=3)
        for n in range(130):
            pages.note_outage_page(f"many{n}", since=4)
            pages.settle_outage_page(f"many{n}")
        pages.settle_outage_page("settle")  # its caller saw nothing owed: no reason to drop the note
        assert path.read_bytes() == original, "overwrote unread notes"
        assert pages.outage_page_owed("new")["since"] == 3
    marks = pages.owed_outage_pages("")
    assert set(marks) == {"keep", "settle", "new"}
    assert json.loads(path.read_text()) == marks and not pages._waiting


def test_waiting_notes_are_bounded_and_a_full_disk_is_not_tried_at_every_look(monkeypatch, tmp_path):
    path = tmp_path / "notes.json"
    monkeypatch.setattr(pages, "_file", lambda: path)
    path.write_text("{}")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", Mock(side_effect=PermissionError()))
        for n in range(130):
            pages.note_outage_page(f"n{n}", since=n)
        assert len(pages.owed_outage_pages("")) == len(pages._waiting[path]) == 100
    with monkeypatch.context() as patch:
        patch.setattr(pages, "atomic_write_text", full := Mock(side_effect=OSError(28, "No space left")))
        for _ in range(3):
            assert len(pages.owed_outage_pages("")) == 100
        assert full.call_count == 1
    pages.settle_outage_page("n129")
    assert len(json.loads(path.read_text())) == 99 and path not in pages._unsaved


def test_a_joined_note_takes_the_oldest_place_and_damaged_bytes_are_said(monkeypatch, tmp_path, caplog):
    path = tmp_path / "notes.json"
    monkeypatch.setattr(pages, "_file", lambda: path)
    path.write_text(json.dumps({f"n{n}": {"since": n, "cause": "", "paged_at": n} for n in range(100)}))
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", Mock(side_effect=PermissionError()))
        pages.note_outage_page("new", since=1)
    assert pages.outage_page_owed("n0") is None and pages.outage_page_owed("new")
    path.write_bytes(b"\xff\xfe{")
    with caplog.at_level("WARNING", logger=pages.__name__):
        assert pages.owed_outage_pages("") == {}
    assert "not readable JSON" in caplog.text


def test_agent_retries_at_prompt(monkeypatch, tmp_path):
    config = tmp_path / "agent.yaml"
    config.write_text("agent: {name: local, language: en}\nsystem_prompt: local")
    store = Mock()
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    store.get.side_effect = OSError()
    loaded = agent_runner.load_config(config)
    assert loaded.name == "local"
    store.get.side_effect = {"agent.name": "saved", "agent.language": "ar", "agent.system_prompt": "saved"}.get
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", Mock())
    monkeypatch.setattr("kazma_core.time_travel.create_recorder", Mock())
    monkeypatch.setattr("kazma_core.agent.tool_registry.LocalToolRegistry._register_builtins", Mock())
    for name in ("create_authority", "create_cost_breaker", "register_runner_breaker", "KazmaTracer"):
        monkeypatch.setattr(agent_runner, name, Mock())
    agent = agent_runner.KazmaAgent(loaded)
    assert agent.system_prompt.startswith("saved")
    assert (loaded.name, loaded.language) == ("saved", "ar")


@pytest.mark.parametrize("doc", ["docs/guide/quickstart.md", "FEATURES.md", "SUPPLY_CHAIN.md"])
def test_installer_release(doc):
    text = (Path(__file__).resolve().parents[1] / "docs" / doc).read_text(encoding="utf-8")
    assert "release after 0.21.2" not in text and "since 0.22.0" in text
