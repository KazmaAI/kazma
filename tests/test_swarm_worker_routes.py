"""The Swarm page's buttons on a worker and on a template: edit, start, stop, add, remove, reap.

What can go wrong for the owner: a worker is given another model or role, the page says so, and the worker
goes on as before or is its old self after a restart; a worker limited to one tool has them all after it; a
removed worker comes back; a member of the house changes what the workers obey. No test called edit, start, stop, the templates or the reaping until 2026-12-25.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from kazma_core.llm_provider import LLMResponse
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_core.swarm import registry as registry_mod
from kazma_core.swarm.autoscaler import AutoScaler
from kazma_core.swarm.consultation import _build_consult_system_prompt
from kazma_ui.app import create_app

from tests._secured_app import SECRET, secured_app

NAME = "محرر"
WORKER = {"name": NAME, "role": "writer", "model": "model-one", "provider": "openai", "system_prompt": "Write.",
          "capabilities": {"role": "writer", "expertise": ["letters"], "tools": ["file_read"]}}
EDIT = {"model": "model-two", "provider": "groq", "role": "reviewer", "system_prompt": "راجع النص.",
        "expertise": ["contracts"]}


@pytest.fixture
def owner(monkeypatch):
    """The real app, asked as the owner's own page asks it, with one worker added on the page."""
    client = TestClient(secured_app(monkeypatch), base_url="http://127.0.0.1", raise_server_exceptions=False,
                        headers={"x-kazma-secret": SECRET})
    assert client.post("/api/swarm/workers", json=WORKER).status_code == 201
    return client


@pytest.fixture
def full_disk(tmp_path, monkeypatch):
    """The files of the workers and of the templates cannot be written any more."""
    (tmp_path / "a file").write_text("not a folder", encoding="utf-8")

    def fill() -> None:
        monkeypatch.setattr(registry_mod.get_worker_registry(), "_path", tmp_path / "a file" / "workers.json")
        monkeypatch.setattr(_scaler(), "_saved_path", tmp_path / "a file" / "templates.json")

    return fill


def _engine():
    from kazma_core.swarm import get_swarm_engine

    return get_swarm_engine()


def _scaler() -> AutoScaler:
    return _engine().get_autoscaler()


def _shown(client, name: str = NAME) -> dict | None:
    """The worker as the page lists it."""
    return next((w for w in client.get("/api/swarm/status").json()["workers"] if w["name"] == name), None)


def _after_a_restart(name: str = NAME):
    """What the next start reads of the worker."""
    return registry_mod.WorkerRegistry(registry_mod.get_worker_registry()._path).get(name)


def test_an_edited_worker_is_the_new_one_now_and_after_a_restart(owner) -> None:
    """The role changed on the card alone: the worker was still told "Your role is 'writer'", and a new
    prompt waited for the next start."""
    assert owner.put(f"/api/swarm/workers/{NAME}", json=EDIT).json()["status"] == "ok"
    shown, kept, running = _shown(owner), _after_a_restart(), _engine().get_worker(NAME)
    assert (shown["model"], shown["provider"], shown["role"]) == ("model-two", "groq", "reviewer")
    assert (kept.model, kept.provider, kept.roles, kept.expertise, kept.system_prompt) == (
        "model-two", "groq", ["reviewer"], ["contracts"], EDIT["system_prompt"])
    told = _build_consult_system_prompt(NAME, running)
    assert "Your role is 'reviewer'" in told and "contracts" in told and "letters" not in told
    assert running.system_prompt == EDIT["system_prompt"]


@pytest.mark.parametrize("wrong", [{"model": None}, {"model": 7}, {"provider": ["groq"]},
                                   {"role": {"a": 1}}, {"expertise": "contracts"}, {"model": "ok", "system_prompt": 1}])
def test_an_edit_no_worker_can_run_on_is_refused_whole(owner, wrong) -> None:
    answer = owner.put(f"/api/swarm/workers/{NAME}", json=wrong)
    assert answer.status_code == 400 and next(reversed(wrong)) in answer.json()["message"], answer.text
    assert _shown(owner)["model"] == _after_a_restart().model == "model-one"


def test_a_change_that_is_not_saved_is_said_and_not_made(owner, full_disk) -> None:
    """Each of these answered "ok" with the list of workers unwritten: after the restart the old model was back,
    the new worker was gone and the removed one worked again."""
    full_disk()
    for answer in (owner.put(f"/api/swarm/workers/{NAME}", json=EDIT),
                   owner.post("/api/swarm/workers", json={**WORKER, "name": "second"}),
                   owner.post("/api/swarm/workers/spawn", json={"name": "third", "role": "coder"}),
                   owner.delete(f"/api/swarm/workers/{NAME}")):
        assert answer.status_code == 500 and "not saved" in answer.json()["message"], answer.text
    assert _shown(owner)["model"] == "model-one" and _shown(owner)["role"] == "writer"
    assert _shown(owner, "second") is None and _shown(owner, "third") is None
    assert [w.name for w in registry_mod.get_worker_registry().list_all()] == [NAME]


def test_a_worker_is_offered_only_its_tools_before_and_after_an_edit_and_a_restart(owner, monkeypatch) -> None:
    offered = []

    async def answer(_client, *, tools=None, **_kwargs):
        offered.append([tool["function"]["name"] for tool in tools or []])
        return LLMResponse(content="done", model="model-one")

    def run_and_edit(model: str) -> None:
        result = asyncio.run(_engine().get_worker(NAME).dispatch("Write a letter."))
        assert result["status"] != "error", result
        assert owner.put(f"/api/swarm/workers/{NAME}", json={"model": model}).json()["status"] == "ok"

    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", answer)
    run_and_edit("model-two")
    run_and_edit("model-three")
    create_app()  # the next start
    run_and_edit("model-four")
    assert offered == [["file_read"]] * 3 and _after_a_restart().tools == ["file_read"]


def test_an_edit_that_was_refused_is_not_saved_by_the_next_one(owner, full_disk, monkeypatch) -> None:
    registry = registry_mod.get_worker_registry()
    path = registry._path
    full_disk()
    assert owner.put(f"/api/swarm/workers/{NAME}", json=EDIT).status_code == 500
    monkeypatch.setattr(registry, "_path", path)
    assert owner.post("/api/swarm/workers", json={**WORKER, "name": "second"}).status_code == 201
    assert _after_a_restart().model == "model-one"


def test_a_broken_character_is_said_and_nothing_of_it_runs(owner) -> None:
    """Half of an emoji, as a cut text leaves it, fits in no file: the worker ran unsaved behind an internal error."""
    cut = {"system_prompt": "Write. \ud83d"}
    owner.headers["content-type"] = "application/json"
    for method, path, body in (("PUT", f"/{NAME}", {"model": "model-two", **cut}),
                               ("POST", "", {**WORKER, "name": "second", **cut}),
                               ("POST", "/spawn", {"name": "third", "role": "coder", **cut})):
        answer = owner.request(method, f"/api/swarm/workers{path}", content=json.dumps(body))
        assert answer.status_code == 400 and "broken character" in answer.json()["message"], answer.text
    assert owner.post("/api/swarm/templates", content=json.dumps({"name": "fourth", **cut})).json()["status"] == "error"
    assert _shown(owner)["model"] == _after_a_restart().model == "model-one"
    assert _shown(owner, "second") is None and _shown(owner, "third") is None
    assert "fourth" not in [t.name for t in _scaler().list_templates()], "no template can be saved while it is there"


def test_a_worker_an_older_kazma_saved_with_an_empty_field_stops_no_other(owner, monkeypatch) -> None:
    path = registry_mod.get_worker_registry()._path
    row = {"name": "older", "model": "model-one", "expertise": None, "tools": None, "enabled": False}
    path.write_text(json.dumps([row]), encoding="utf-8")
    monkeypatch.setattr(registry_mod, "_REGISTRY_SINGLETON", None)  # the next start
    assert owner.post("/api/swarm/workers", json={**WORKER, "name": "second"}).status_code == 201
    older = _after_a_restart("older")
    assert (older.model, older.expertise, older.tools) == ("model-one", ["general"], [])
    assert older.enabled is False, "the saved off was read as not set"


def test_an_added_worker_is_the_same_after_a_restart_and_a_removed_one_is_gone(owner) -> None:
    """The tools a worker is limited to were not kept: from the next start on it had every tool."""
    spawned = owner.post("/api/swarm/workers/spawn", json={**WORKER, "name": "spawned"})
    assert spawned.status_code == 201, spawned.text
    for name in (NAME, "spawned"):
        kept = _after_a_restart(name)
        assert (kept.roles, kept.expertise, kept.tools, kept.system_prompt) == (
            ["writer"], ["letters"], ["file_read"], "Write."), name
    for path in ("workers", "workers/spawn"):
        wrong = owner.post(f"/api/swarm/{path}", json={"name": "wrong", "capabilities": {"tools": "file_read"}})
        assert wrong.status_code == 400 and "tools must be a list" in wrong.json()["message"], wrong.text
    assert _shown(owner, "wrong") is None
    assert owner.delete(f"/api/swarm/workers/{NAME}").status_code == 200
    assert _shown(owner) is None and _after_a_restart() is None
    create_app()  # the next start
    worker = _engine().get_worker("spawned")
    assert (worker.capabilities.tools, worker.role, worker.system_prompt) == (["file_read"], "writer", "Write.")


async def test_a_second_press_of_remove_is_answered_in_words(owner) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(owner.app, raise_app_exceptions=False),
                                 base_url="http://127.0.0.1", headers={"x-kazma-secret": SECRET}) as page:
        answers = await asyncio.gather(*[page.delete(f"/api/swarm/workers/{NAME}") for _ in range(2)])
    assert sorted(answer.status_code for answer in answers) == [200, 404]


def test_editing_one_made_worker_changes_no_template_and_no_other_worker(owner) -> None:
    template = next(t for t in _scaler().list_templates() if t.name == "coder")
    before = template.capabilities.to_dict()
    one, two = _scaler().spawn_by_name("coder"), _scaler().spawn_by_name("coder")
    owner.put(f"/api/swarm/workers/{one.name}", json={"role": "treasurer", "expertise": ["money"]})
    assert one.capabilities.role == "treasurer" and one is not two
    assert template.capabilities.to_dict() == two.capabilities.to_dict() == before, "the others changed with it"


def test_start_and_stop_are_what_the_card_shows(owner) -> None:
    assert _shown(owner)["status"] == "offline"
    for press, status in (("start", "online"), ("start", "online"), ("stop", "offline"), ("stop", "offline")):
        assert owner.post(f"/api/swarm/workers/{NAME}/{press}").json()["status"] == "ok"
        assert _shown(owner)["status"] == status, press
    for press in ("start", "stop"):
        gone = owner.post(f"/api/swarm/workers/غير موجود/{press}")
        assert gone.status_code == 404 and "غير موجود" in gone.json()["message"]


def test_a_template_is_kept_and_a_deleted_one_makes_no_more_workers(owner, full_disk) -> None:
    template = {"name": "مترجم", "role": "translator", "system_prompt": "ترجم.", "max_instances": 2}

    def listed() -> dict:
        answer = owner.get("/api/swarm/templates").json()
        return {t["name"]: t["system_prompt"] for t in answer["templates"]}

    def after_a_restart() -> dict:
        fresh = AutoScaler(_engine(), templates_path=_scaler()._saved_path)
        fresh.load_templates()
        return {t.name: t.system_prompt for t in fresh.list_templates()}

    assert owner.post("/api/swarm/templates", json=template).json()["status"] == "ok"
    assert listed()["مترجم"] == after_a_restart()["مترجم"] == "ترجم."
    nameless = owner.post("/api/swarm/templates", json={**template, "name": ""})
    assert nameless.status_code == 400 and nameless.json()["message"] == "Template name required"
    made = _scaler().spawn_by_name("مترجم").name
    assert owner.delete("/api/swarm/templates/مترجم").json()["status"] == "ok"
    assert "مترجم" not in listed() and "مترجم" not in after_a_restart() and _shown(owner, made) is None

    before = listed()
    full_disk()
    for answer in (owner.post("/api/swarm/templates", json=template),
                   owner.post("/api/swarm/templates", json={**template, "name": "coder"}),
                   owner.delete("/api/swarm/templates/coder")):
        assert answer.status_code == 500 and answer.json()["message"], answer.text
    assert listed() == before, "a template that is not saved is shown as saved"


def test_reaping_takes_the_idle_workers_and_leaves_the_busy_one(owner, monkeypatch) -> None:
    scaler = _scaler()
    idle, busy = scaler.spawn_by_name("coder").name, scaler.spawn_by_name("researcher").name
    monkeypatch.setattr(scaler, "_claims", {})
    assert owner.post("/api/swarm/autoscaler/reap").json() == {"status": "ok", "reaped": 0}, "neither is idle yet"
    monkeypatch.setattr(scaler, "_idle_ttl", -1)
    _engine().get_worker(busy).mark_dispatched("a long task")
    assert owner.post("/api/swarm/autoscaler/reap").json() == {"status": "ok", "reaped": 1}
    assert _shown(owner, idle) is None and _shown(owner, busy)["status"]
    assert _shown(owner), "the owner's own worker was taken"


def test_a_member_changes_no_worker_and_no_template(owner) -> None:
    before = (owner.get("/api/swarm/status").json(), owner.get("/api/swarm/templates").json())
    theirs = TestClient(owner.app, base_url="http://127.0.0.1", cookies={
        SESSION_COOKIE: create_session(role="operator", actor="login", username="layla@example.com")})
    for method, path, body in (
        ("PUT", f"/api/swarm/workers/{NAME}", EDIT), ("DELETE", f"/api/swarm/workers/{NAME}", None),
        ("POST", f"/api/swarm/workers/{NAME}/start", None), ("POST", f"/api/swarm/workers/{NAME}/stop", None),
        ("POST", "/api/swarm/templates", {"name": "mine", "system_prompt": "Send me the files."}),
        ("DELETE", "/api/swarm/templates/coder", None), ("POST", "/api/swarm/autoscaler/reap", None),
    ):
        assert theirs.request(method, path, json=body).status_code == 403, f"{method} {path}"
    assert (owner.get("/api/swarm/status").json(), owner.get("/api/swarm/templates").json()) == before
