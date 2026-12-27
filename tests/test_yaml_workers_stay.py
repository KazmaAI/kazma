"""The Swarm page's edits and removals of workers from kazma.yaml survive a restart."""
from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from kazma_core.swarm import SwarmConfig, get_swarm_engine, registry
from kazma_core.swarm.config import WorkerConfig
from tests._secured_app import SECRET, secured_app


def _owner(monkeypatch):
    return TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1",
                      headers={"x-kazma-secret": SECRET, "x-requested-with": "XMLHttpRequest"})


@pytest.mark.parametrize("action", ["edit", "remove", "tools"])
def test_yaml_restart(tmp_path, monkeypatch, action, caplog):
    caplog.set_level("INFO", logger=registry.__name__)
    path = tmp_path / "kazma.yaml"
    saved = tmp_path / "workers.json"
    read = SwarmConfig.from_yaml
    monkeypatch.setattr(SwarmConfig, "from_yaml", staticmethod(lambda _: read(path)))

    def restart(model, last):
        workers = [{"name": name, "type": "in_process", "model": model, "provider": "openai",
                    "capabilities": {"role": "writer", "expertise": ["books"], "tools": ["file_read"]}}
                   for name in ("chosen", "untouched", last)]
        path.write_text(json.dumps({"swarm": {"enabled": True, "workers": workers}}), encoding="utf-8")
        monkeypatch.setattr(registry, "_REGISTRY_SINGLETON", registry.WorkerRegistry(saved))
        return _owner(monkeypatch)

    saved.write_text('[{"name":"untouched","model":"old"}]', encoding="utf-8")
    owner = restart("first", "old")
    assert get_swarm_engine().get_worker("untouched").capabilities.tools == ["file_read"]
    url = "/api/swarm/workers/chosen"
    change = {"tools": ["file_write"]} if action == "tools" else {
        "model": "edited", "provider": "anthropic", "system_prompt": "Be brief", "role": "editor", "expertise": ["news"]}
    answer = owner.delete(url) if action == "remove" else owner.put(url, json=change)
    assert answer.json()["status"] == "ok", answer.text
    if action == "tools":
        assert get_swarm_engine().get_worker("chosen").capabilities.tools == ["file_write"]
    if action == "remove":  # added again and removed again, it stays removed
        entries = registry.get_worker_registry()
        assert entries.update("chosen", initial=registry.WorkerEntry("chosen"), model="late") is None
        entries.register(registry.WorkerEntry("chosen"))
        assert entries.delete("chosen")
        row = json.loads(saved.read_text(encoding="utf-8"))[-1]
        assert (row["name"], row["enabled"]) == ("chosen", False)  # an older version keeps such a row
        assert registry.WorkerEntry.from_dict(row).to_dict() == row
    restart("second", "renamed")
    get = get_swarm_engine().get_worker
    assert get("untouched").model == "second" and get("renamed") and not get("old")
    if action == "remove":
        assert get("chosen") is None
        assert any("Removed" in m and "kazma.yaml" in m and "chosen" in m for m in caplog.messages)
    elif action == "edit":
        assert get("chosen").model == "edited"
        chosen = get("chosen")
        assert chosen.capabilities.tools == ["file_read"] and chosen.capabilities.expertise == ["news"]
        assert (chosen.provider, chosen.system_prompt, chosen.role) == ("anthropic", "Be brief", "editor")
        assert chosen.capabilities.role == "editor"
    else:
        assert get("chosen").capabilities.tools == ["file_write"]
        caps = get("chosen").capabilities
        assert (caps.role, caps.expertise) == ("writer", ["books"])
        assert any("chosen" in m and "ignored" in m and "kazma.yaml" in m for m in caplog.messages)


@pytest.mark.parametrize("content", ["[5, {}, {\"name\": \"odd\", \"tools\": 5}, {\"name\": \"good\"}]", "كاتب"])
def test_a_broken_worker_file(tmp_path, monkeypatch, caplog, content):
    """The workers of kazma.yaml run, and no row of the file is lost."""
    path, saved = tmp_path / "kazma.yaml", tmp_path / "workers.json"
    read = SwarmConfig.from_yaml
    monkeypatch.setattr(SwarmConfig, "from_yaml", staticmethod(lambda _: read(path)))
    path.write_text(json.dumps({"swarm": {"enabled": True, "workers": [
        {"name": "chosen", "type": "in_process", "model": "first"}]}}), encoding="utf-8")
    saved.write_bytes(content.encode("cp1256"))
    monkeypatch.setattr(registry, "_REGISTRY_SINGLETON", None)
    monkeypatch.setattr(registry, "default_registry_path", lambda: saved)
    monkeypatch.setattr(registry, "_DEFAULT_PATH", saved)
    owner = _owner(monkeypatch)
    assert get_swarm_engine().get_worker("chosen").model == "first"
    assert any("workers.json" in m for m in caplog.messages)
    if content.startswith("["):
        assert any(r.levelname == "WARNING" and "3 unreadable" in r.message and str(saved) in r.message
                   for r in caplog.records)
        assert get_swarm_engine().get_worker("good")
        assert owner.put("/api/swarm/workers/chosen", json={"model": "edited"}).json()["status"] == "ok"
        assert json.loads(saved.read_text(encoding="utf-8"))[-3:] == json.loads(content)[:3]
        get_swarm_engine().add_worker(WorkerConfig(name="for-one-task", type="in_process"))
        assert owner.put("/api/swarm/workers/for-one-task", json={"model": "x"}).json()["status"] == "ok"
        assert registry.get_worker_registry().get("for-one-task") is None
    else:
        assert saved.read_bytes() == content.encode("cp1256")
        assert owner.put("/api/swarm/workers/chosen", json={"model": "edited"}).json()["status"] == "ok"
        assert next(tmp_path.glob("workers.json.unread-*")).read_bytes() == content.encode("cp1256")


def test_collision(tmp_path, caplog):
    path = tmp_path / "workers.json"
    path.write_text('[{"name":"chosen","model":"old"}]', encoding="utf-8")
    reg = registry.WorkerRegistry(path)
    worker = WorkerConfig(type="in_process", name="chosen", model="file", system_prompt="brief")
    worker.capabilities.tools = ["file_read"]
    workers = [worker]
    reg.apply_to_yaml(workers)
    assert workers == [worker] and workers[0].capabilities.tools == ["file_read"]
    assert reg.list_all() == [reg.get("chosen")] and reg.get("chosen").model == "file"
    assert reg.get("chosen").tools == ["file_read"] and reg.get("chosen").system_prompt == "brief"
    assert any("chosen" in m and "kazma.yaml" in m for m in caplog.messages)
    reg.register(registry.WorkerEntry("chosen", model="replacement"))
    registry.WorkerRegistry(path).apply_to_yaml(workers)
    assert workers[0].model == "replacement"


@pytest.mark.parametrize("bad", [b"{", b"{}", b"\xff"])
def test_keep_unread(tmp_path, monkeypatch, caplog, bad):
    path = tmp_path / "workers.json"
    path.write_bytes(bad)
    older = tmp_path / "workers.json.unread-old"
    older.write_bytes(b"old")
    reg = registry.WorkerRegistry(path)
    assert any(str(path) in r.message and r.levelname == "WARNING" for r in caplog.records)
    reg.apply_to_yaml([WorkerConfig(type="in_process", name="chosen")])
    with monkeypatch.context() as patch:
        patch.setattr(registry.os, "fsync", Mock(side_effect=OSError("disk full")))
        with pytest.raises(OSError, match="disk full"):
            reg.delete("chosen")
    assert path.read_bytes() == bad and set(tmp_path.glob("workers.json.unread-*")) == {older}
    assert reg.delete("chosen")
    reg.register(registry.WorkerEntry("other"))
    copy, = set(tmp_path.glob("workers.json.unread-*")) - {older}
    assert copy.read_bytes() == bad and older.read_bytes() == b"old" and str(copy) in caplog.text


def test_locked_at_start(tmp_path, monkeypatch):
    path = tmp_path / "workers.json"
    path.write_text('[{"name":"kept","system_prompt":"brief"}]', encoding="utf-8")
    with monkeypatch.context() as patch:
        def locked(*args, **kwargs):
            raise PermissionError("locked")
        patch.setattr(type(path), "open", locked)
        reg = registry.WorkerRegistry(path)
        with pytest.raises(PermissionError):  # still locked: the healthy file isn't written over
            reg.register(registry.WorkerEntry("added"))
    assert [row["name"] for row in json.loads(path.read_text(encoding="utf-8"))] == ["kept"]
    reg.register(registry.WorkerEntry("added"))
    assert registry.WorkerRegistry(path).get("kept").system_prompt == "brief"
    assert not list(tmp_path.glob("workers.json.unread-*"))


def test_a_lesson_leaves_the_file_in_charge(tmp_path):
    """Kazma's own lesson isn't an edit of the page; it keeps an edit that was made there."""
    path = tmp_path / "workers.json"
    path.write_text('[{"name":"chosen","model":"old"}]', encoding="utf-8")

    def start(model):
        workers = [WorkerConfig(type="in_process", name="chosen", model=model)]
        reg = registry.WorkerRegistry(path)
        reg.apply_to_yaml(workers)
        return reg, workers[0]

    reg, _ = start("file")
    assert reg.update("chosen", system_prompt="Learned").system_prompt == "Learned"
    reg, worker = start("newer")
    assert worker.model == "newer"
    reg.update("chosen", initial=reg.get("chosen"), model="page")
    reg.update("chosen", system_prompt="Learned")
    assert (start("last")[1].model, start("last")[1].system_prompt) == ("page", "Learned")


def test_a_removed_worker_stays_removed_when_another_changes(tmp_path):
    path = tmp_path / "workers.json"
    names = ("gone", "other")
    reg = registry.WorkerRegistry(path)
    reg.apply_to_yaml([WorkerConfig(type="in_process", name=name) for name in names])
    assert reg.delete("gone")
    reg.update("other", initial=registry.WorkerEntry("other"), model="edited")
    workers = [WorkerConfig(type="in_process", name=name) for name in names]
    registry.WorkerRegistry(path).apply_to_yaml(workers)
    assert [w.name for w in workers] == ["other"]


def test_a_damaged_file_that_was_taken_away_is_an_empty_list(tmp_path):
    path = tmp_path / "workers.json"
    path.write_bytes(b"{")
    reg = registry.WorkerRegistry(path)
    path.unlink()
    reg.register(registry.WorkerEntry("added"))
    assert registry.WorkerRegistry(path).get("added")


def test_an_edit_of_a_removed_worker_is_not_ok(tmp_path, monkeypatch):
    """The list was locked at the start, so the removed worker ran again."""
    path, saved = tmp_path / "kazma.yaml", tmp_path / "workers.json"
    read = SwarmConfig.from_yaml
    monkeypatch.setattr(SwarmConfig, "from_yaml", staticmethod(lambda _: read(path)))
    path.write_text(json.dumps({"swarm": {"enabled": True, "workers": [
        {"name": "chosen", "type": "in_process", "model": "first"}]}}), encoding="utf-8")
    reg = registry.WorkerRegistry(saved)
    monkeypatch.setattr(registry, "_REGISTRY_SINGLETON", reg)
    owner = _owner(monkeypatch)
    reg.delete("chosen")
    assert owner.put("/api/swarm/workers/chosen", json={"model": "x"}).status_code == 404
    assert get_swarm_engine().get_worker("chosen").model == "first"
