"""Switching a skill off on the Skills page switches its tools off.

Found on the live install 2026-09-28: the page wrote
``skills.enabled.<id>`` and nothing read it -- a built-in skill switched off
kept all its tools, the page listed every built-in skill as enabled whatever
was saved, and "Uninstall" on a built-in skill answered "not_found" while
the page said "Skill uninstalled".
"""

from __future__ import annotations

import asyncio
import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.config_store import get_config_store
from kazma_core.skills import switches


@pytest.fixture
def registry() -> LocalToolRegistry:
    reg = LocalToolRegistry(include_builtins=False)

    async def browse(selector: str = "") -> str:
        """Read text from the page."""
        return f"text of {selector or 'body'}"

    async def plain(x: int) -> str:
        """Kazma's own tool."""
        return str(x)

    reg.register_function(name="browser_extract_text", func=browse, description="Read text.", category="browser")
    reg.register_function(name="core_plain", func=plain, description="Plain.", category="general")
    reg._tools["browser_extract_text"].skill_id = "native:browser_automation"
    return reg


def _names(reg: LocalToolRegistry) -> set[str]:
    return {d["function"]["name"] for d in reg.get_tool_definitions()}


async def test_a_switched_off_skill_is_neither_offered_nor_run(registry):
    assert {"browser_extract_text", "core_plain"} <= _names(registry)
    switches.set_skill_enabled("native:browser_automation", False)
    try:
        assert "browser_extract_text" not in _names(registry)
        assert "core_plain" in _names(registry)  # Kazma's own tools are not skills
        out = await registry.execute("browser_extract_text", {"selector": "h1"})
        assert out["is_error"] and "switched off" in out["content"]
    finally:
        switches.set_skill_enabled("native:browser_automation", True)
    assert "browser_extract_text" in _names(registry)
    out = await registry.execute("browser_extract_text", {"selector": "h1"})
    assert not out["is_error"]


def test_the_switch_is_read_from_the_saved_setting(registry):
    """A new process (here: a fresh read) honours what the page saved."""
    get_config_store().set(switches._skill_key("native:browser_automation"), False, category="skills")
    try:
        assert "native:browser_automation" in switches.load_switches()
    finally:
        switches.set_skill_enabled("native:browser_automation", True)


def test_the_old_key_was_written_and_never_read(registry, monkeypatch):
    """Negative control: with the switch module out of the picture (the
    registry as it was), the saved "off" changes nothing."""
    monkeypatch.setattr(switches, "is_skill_enabled", lambda skill_id: True)
    get_config_store().set(switches._skill_key("native:browser_automation"), False, category="skills")
    try:
        assert "browser_extract_text" in _names(registry)
    finally:
        switches.set_skill_enabled("native:browser_automation", True)


# ── the Skills page ─────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch) -> TestClient:
    from fastapi.templating import Jinja2Templates
    from jinja2 import ChoiceLoader, DictLoader

    import kazma_ui.i18n
    from kazma_ui import skills_ui

    monkeypatch.setattr("kazma_ui.auth.admin_decision", lambda request: "ok")
    app = FastAPI()
    templates = Jinja2Templates(directory="kazma-ui/kazma_ui/templates")
    templates.env.loader = ChoiceLoader([DictLoader({"base.html": "{% block content %}{% endblock %}"}),
                                         templates.env.loader])
    templates.env.globals["t"] = kazma_ui.i18n.t
    app.include_router(skills_ui.create_skills_router(agent=None, templates=templates))
    return TestClient(app)


@pytest.mark.parametrize(("lang", "words"), [("en", "which skills"), ("ar", "تعذّر على كاظمه")])
def test_unknown_skills_are_reported(client, registry, lang, words, monkeypatch):
    from kazma_ui.i18n import set_install_language

    def read(category):
        if category == "skills":
            raise RuntimeError("locked")
        return {}

    set_install_language(lang)
    monkeypatch.setattr(get_config_store(), "get_category", read)
    for path in ("/api/skills", "/skills"):
        response = client.get(path)
        assert response.status_code == 503 and words in response.text
    assert "browser_extract_text" in _names(registry)
    registry._tools["core_plain"].skill_id = "native:browser_automation"
    result = asyncio.run(registry.execute("core_plain", {}))
    assert result["refused"] and "حاول" in result["content"]
    switches.set_skill_enabled("native:browser_automation", False)
    assert "browser_extract_text" not in _names(registry)
    assert switches.load_switches() is None


def test_the_read_only_copy_keeps_what_is_switched_off(monkeypatch):
    from kazma_core.settings_snapshot import SnapshotSettings

    copy = SnapshotSettings({"tools.shell_exec.enabled": False, "tools.file_read.enabled": True,
                             "tools.web.search.enabled": False, "tools.timeout": 5,
                             "skills.enabled.native:browser_automation": False,
                             "skills.enabled.my.notes": False}, written_at=0)
    monkeypatch.setattr("kazma_core.config_store._config_store", copy)
    assert switches.load_switches() == {"native:browser_automation", "my.notes"}
    assert switches.load_tool_switches() == {"shell_exec", "web.search"}


def test_failed_refresh_keeps_last_read_until_store_changes(monkeypatch):
    from unittest.mock import Mock

    store = get_config_store()
    read = Mock(side_effect=[{"skills.enabled.a": False}, RuntimeError("locked")])
    monkeypatch.setattr(store, "get_category", read)
    assert switches.load_switches() == {"a"}
    switches._skills_off.retry_at = 0  # mark the same store due again
    assert switches.load_switches() == {"a"}
    assert not switches.is_skill_enabled("a") and read.call_count == 2
    other = Mock()
    other.get_category.return_value = {}
    monkeypatch.setattr("kazma_core.config_store._config_store", other)
    assert switches.load_switches() == frozenset()


def test_slow_read_allows_calls_and_keeps_concurrent_toggle(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started, finish = Event(), Event()
    reads = []

    def read(category):
        reads.append(category)
        started.set()
        assert finish.wait(5)
        return {"tools.other.enabled": False}

    monkeypatch.setattr(get_config_store(), "get_category", read)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(switches.load_tool_switches)
        try:
            assert started.wait(5)
            assert switches._is_tool_enabled("other") is None
            switches.set_tool_enabled("current_datetime", False)
            assert switches._is_tool_enabled("current_datetime") is False
        finally:
            finish.set()
        assert first.result() == {"other", "current_datetime"} and reads == ["tools"]


def test_the_page_toggle_is_applied_and_listed(client):
    resp = client.post("/api/skills/toggle", json={"skill_id": "native:browser_automation", "enabled": False})
    assert resp.status_code == 200 and resp.json()["status"] == "ok"
    try:
        assert "native:browser_automation" in switches.load_switches()
        listed = {s["id"]: s for s in client.get("/api/skills").json()}
        entry = listed.get("native:browser_automation")
        assert entry is not None and entry["enabled"] is False and entry["builtin"] is True
    finally:
        client.post("/api/skills/toggle", json={"skill_id": "native:browser_automation", "enabled": True})


def test_a_builtin_skill_cannot_be_uninstalled(client):
    resp = client.post("/api/skills/uninstall", json={"skill_id": "native:browser_automation"})
    assert resp.status_code == 400
    assert "switch the skill off" in resp.json()["error"]


def test_an_installed_skill_is_deleted_off_the_event_loop(client, monkeypatch, tmp_path):
    """The delete, and the wait for a file another program holds, stopped every chat."""
    monkeypatch.setenv("KAZMA_SKILLS_HOME", str(tmp_path))
    skill = tmp_path / ".agents" / "skills" / "coffee"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: coffee\ndescription: d\n---\n", encoding="utf-8")
    loops, real = [], shutil.rmtree
    monkeypatch.setattr(shutil, "rmtree", lambda *args, **kw: (loops.append(asyncio._get_running_loop()), real(*args, **kw)))
    resp = client.post("/api/skills/uninstall", json={"skill_id": "agent-skill:coffee"})
    assert resp.json() == {"status": "ok"} and not skill.exists()
    assert loops == [None]


@pytest.mark.parametrize(("decision", "status"), [("unauthorized", 401), ("forbidden", 403)])
def test_the_toggle_is_for_admins(client, monkeypatch, decision, status):
    """Like install and uninstall: a switched-off skill's tools leave the
    agent for every chat. It was open to any operator (2026-10-01)."""
    monkeypatch.setattr("kazma_ui.auth.admin_decision", lambda request: decision)
    before = switches.load_switches()
    resp = client.post("/api/skills/toggle", json={"skill_id": "native:browser_automation", "enabled": False})
    assert resp.status_code == status
    assert switches.load_switches() == before


def test_a_failed_toggle_says_so(client, monkeypatch):
    """A toggle that failed answered 200 (with ``"status": "error"``)."""

    def broken(skill_id, enabled):
        raise RuntimeError("settings store unavailable")

    monkeypatch.setattr(switches, "set_skill_enabled", broken)
    resp = client.post("/api/skills/toggle", json={"skill_id": "native:browser_automation", "enabled": False})
    assert resp.status_code == 500
    assert resp.json()["status"] == "error"
