"""Chat commands that change something do it for the right person, or say why not.

Anyone Kazma talks to in Telegram, Slack or Discord can type a command. Some
change Kazma for everyone: where the swarm's answers are sent, which project
folder the tools work in, which skills are installed. If one gets past the
admin check, a guest can send the owner's results to their own group. Others
write, delete or run on the owner's machine, and must wait for a "yes".

Every message goes through the real gateway, on settings, projects and files
in a temporary folder. Only git, the model and the start of a web
research are stood in for.

Found on 2026-12-25: ``/swarm-x config group ...``, ``/ide! repo switch ...``
and ``/report@bot ...`` ran the command and skipped the admin check.
"""

from __future__ import annotations

import asyncio
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kazma_gateway.agent_handler.store import _InMemoryStore
from tests._no_models import keep_models_out

ADMIN, GUEST = "7", "8"
GitError = subprocess.CalledProcessError
PLACES = {
    "telegram": lambda who: {"chat_id": int(who), "user_id": int(who), "chat_type": "private", "username": "n"},
    "slack": lambda who: {"channel": "D1", "user": who, "channel_type": "im"},
    "discord": lambda who: {"channel_id": "5", "author_id": who},
}
ROUTING = {"platform": "telegram", "chat_id": -100555, "enabled": True}
NOTE = "ملاحظات.txt"


class _Graph:
    """The model's side: keeps each turn a message started."""

    checkpointer = None

    def __init__(self) -> None:
        self.turns: list[str] = []

    async def aget_state(self, config: dict) -> Any:
        return SimpleNamespace(values={}, next=(), tasks=())

    async def ainvoke(self, state: dict, config: dict) -> dict:
        self.turns.append(state["messages"][-1]["content"])
        return {**state, "messages": [*state["messages"], {"role": "assistant", "content": "A model's words."}]}


@pytest.fixture()
def world(tmp_path, monkeypatch):
    from kazma_core import config_store as cs_mod
    from kazma_core.ide.service import reset_ide_service
    from kazma_core.stores import get_knowledge_store
    from kazma_core.stores import workspaces as ws_mod
    from kazma_gateway.agent_handler import report_command

    monkeypatch.setattr(cs_mod, "_DEFAULT_DB", str(tmp_path / "settings.db"))
    monkeypatch.setattr(ws_mod, "_DEFAULT_DB", str(tmp_path / "settings.db"))
    monkeypatch.setenv("KAZMA_WORKSPACE_HOME", str(tmp_path / "projects"))
    monkeypatch.setenv("KAZMA_GATEWAY_ADMINS", ",".join(f"{p}:{ADMIN}" for p in PLACES))
    keep_models_out(monkeypatch)
    monkeypatch.setattr(report_command, "_pending", {})
    cs_mod.reset_config_store()
    ws_mod.set_workspace_store(None)
    reset_ide_service()
    projects = ws_mod.get_workspace_store()
    ids = {}
    for name in ("home", "other"):
        (tmp_path / name).mkdir()
        ids[name] = projects.create_workspace(name, str(tmp_path / name))["id"]
    (tmp_path / "home" / NOTE).write_text("the first words", encoding="utf-8")
    projects.set_active_workspace(ids["home"])
    library = ids["library"] = f"recipes-{uuid.uuid4().hex[:8]}"
    get_knowledge_store().create_library(library, "Recipes")
    settings = cs_mod.get_config_store()
    settings.set("swarm.output_target", ROUTING, category="swarm")
    git = SimpleNamespace(fails=None, asked=[])
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        if "clone" not in argv:
            return real_run(argv, *args, **kwargs)
        git.asked.append(list(argv))
        if git.fails is not None and (kwargs.get("check") or not isinstance(git.fails, GitError)):
            raise git.fails
        Path(argv[-1]).mkdir(parents=True)
        return subprocess.CompletedProcess(argv, 0, "", "")

    async def research(topic: str, **_: Any) -> Any:
        researches.append(topic)
        raise RuntimeError("no web in a test")

    researches: list[str] = []
    monkeypatch.setattr("kazma_core.tools.research_session.start_deep_research", research)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("kazma_gateway.routers.github_client.get_github_token", lambda: "")
    yield SimpleNamespace(dir=tmp_path, settings=settings, projects=projects, ids=ids, git=git, graph=_Graph(),
                          reports=report_command._pending, researches=researches)
    ws_mod.reset_workspace_store()
    cs_mod.reset_config_store()
    reset_ide_service()


def _chat(platform: str) -> Any:
    """The chat app's side: keeps what Kazma sends there."""
    from kazma_gateway.gateway import BaseAdapter

    class Chat(BaseAdapter):
        name = platform

        def __init__(self) -> None:
            super().__init__()
            self.sent: list[str] = []

        async def listen(self, queue: asyncio.Queue, shutdown_event: asyncio.Event) -> None:
            await shutdown_event.wait()

        async def send(self, outbound: Any) -> bool:
            self.sent.append(outbound.text)
            return True

    return Chat()


def _say(world, who: str, platform: str, text: str) -> str:
    """Send *text* as *who* in *platform*; what the person is told."""
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.gateway import GatewayManager, IncomingMessage

    chat = _chat(platform)

    async def exchange() -> None:
        gateway = GatewayManager()
        gateway.add_adapter(chat)
        gateway.on_message(create_graph_handler(graph=world.graph, manager=gateway, store=_InMemoryStore()))
        await gateway.start()
        try:
            await gateway.queue.put(IncomingMessage(platform, f"{platform}:{who}", text.format(**world.ids),
                                                    context_metadata=PLACES[platform](who)))
            while not gateway.queue.empty() or gateway._dispatching or gateway._handler_tasks:
                await asyncio.sleep(0.01)
        finally:
            await gateway.stop()

    asyncio.run(exchange())
    return "\n".join(chat.sent)


def _state(world) -> dict[str, Any]:
    from kazma_core.stores import get_knowledge_store

    home = world.dir / "home"
    return {
        "routing": world.settings.get("swarm.output_target", None),
        "projects": sorted(w["name"] for w in world.projects.list_workspaces()
                           if world.dir in Path(w["root_path"]).parents),
        "active": (world.projects.get_active_workspace() or {}).get("name"),
        "files": {p.name: p.read_text(encoding="utf-8") for p in home.iterdir() if p.is_file()},
        "researches": len(world.researches),
        "library": get_knowledge_store().get_library(world.ids["library"]) is not None,
        "reports": len(world.reports),
        "clones": len(world.git.asked),
    }


#: What only the admin may send, and what it then changes.
FOR_EVERYONE = {
    "/swarm config group -100777": {"routing": {**ROUTING, "chat_id": -100777}},
    "/swarm config disable": {"routing": {**ROUTING, "enabled": False}},
    "/swarm config clear امسح إعدادات السرب": {"routing": None},
    "/ide repo switch {other}": {"active": "other"},
    "/ide repo clone octo/tool": {"active": "tool", "projects": ["home", "other", "tool"], "clones": 1},
    "/kb delete {library}": {"library": False},
    "/report it broke": {"reports": 1},
    # The admin's own goes to the model, which asks before it installs.
    "/skill install octo/tool": {},
    "/skill uninstall notes": {},
    "/skill octo/tool": None,  # it downloads from GitHub: only the refusal here
}


@pytest.mark.parametrize("text", FOR_EVERYONE)
def test_what_changes_kazma_for_everyone_is_the_admins(world, text) -> None:
    before = _state(world)
    for platform in PLACES:
        said = _say(world, GUEST, platform, text)
        assert _state(world) == before, f"a guest in {platform} changed Kazma for everyone with {text!r}"
        assert "admin-only" in said or "للمسؤول وحده" in said, f"the guest is not told why: {said}"
        assert world.graph.turns == [], "a refused command still started, and paid for, a model turn"
    if FOR_EVERYONE[text] is not None:
        said = _say(world, ADMIN, "slack", text)
        assert _state(world) == {**before, **FOR_EVERYONE[text]}, "the admin's own command did not do its work"
        assert "went wrong" not in said and "حدث خطأ" not in said, f"done, and called a failure: {said}"


@pytest.mark.parametrize("text", [
    "/swarm-x config clear", "/swarm! config clear", "/swarm@kazma config clear", "/swarm/ config group -100777",
    "/ide-x repo switch {other}", "/ide! repo clone octo/tool", "/kb-x delete {library}", "/report@kazma it broke",
    "/research-x deep the price of tea",
])
def test_no_spelling_gets_past_the_admin_check(world, text) -> None:
    before = _state(world)
    for platform in PLACES:
        said = _say(world, GUEST, platform, text)
        assert _state(world) == before, f"a guest in {platform} ran the command, spelled {text!r}: {said}"


GIT_REFUSED = GitError(128, ["git"], stderr="fatal: repository not found")


@pytest.mark.parametrize(("text", "told", "git_fails"), [
    ("/swarm config group", "Usage", None),
    ("/swarm config group قناة العائلة", "Invalid chat_id", None),
    ("/ide repo switch nowhere", "not found", None),
    ("/ide repo clone tool", "Usage", None),
    ("/ide repo clone octo/tool", "repository not found", GIT_REFUSED),
    ("/ide repo clone octo/tool", "timed out", subprocess.TimeoutExpired(["git"], 120)),
    ("/ide repo clone octo/tool", "went wrong", FileNotFoundError("git")),
    ("/ide repo clone", "Usage", None),
    ("/ide repo list", "other", None),
    (f"/ide edit {NOTE}", "Usage", None),
    ("/ide delete", "Usage", None),
    ("/ide run", "Usage", None),
    ("/ide remove " + NOTE, "Unknown", None),
])
def test_a_command_that_cannot_be_done_changes_nothing_and_says_why(world, text, told, git_fails) -> None:
    world.git.fails = git_fails
    before = _state(world)
    said = _say(world, ADMIN, "discord", text)
    after = {**_state(world), "clones": 0}
    assert after == before, "it changed something all the same"
    assert told in said and "✅" not in said, f"the person is not told what was wrong: {said}"


@pytest.mark.parametrize(("text", "told", "other"), [
    ("/swarm config group -100777", "went wrong", "حدث خطأ"), ("/swarm config disable", "went wrong", "حدث خطأ"),
    ("/swarm config clear امسح إعدادات السرب كلها من فضلك", "حدث خطأ", "went wrong"),
    # It becomes a task in English before it fails: the person wrote Arabic.
    ("/research deep أسعار الشاي في الكويت", "ممتلئ", "is full"),
])
def test_what_could_not_be_written_is_not_called_done(world, monkeypatch, text, told, other) -> None:
    import sqlite3

    def full(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    async def full_too(*_: Any) -> None:
        full()

    monkeypatch.setattr(world.settings, "set", full)
    monkeypatch.setattr(world.settings, "delete", full)
    if text.startswith("/research"):  # it writes no setting: its turn cannot be opened
        monkeypatch.setattr(_InMemoryStore, "put", full_too)
    said = _say(world, ADMIN, "slack", text)
    assert "✅" not in said and told in said, f"the person is not told that nothing was saved: {said}"
    marks = 0 if text.startswith("/research") else 1  # the full disk has its own sentence, without the mark
    assert other not in said and said.count("⚠️") == marks, f"told twice, or not in their language: {said}"
    assert "disk" not in said, f"the error's own text went to the chat: {said}"


@pytest.mark.parametrize("text", ["/ide\nrepo list", "/x\nhelp", "/documents\nhealth", "/Skill\tlist", "/KB\nlist"])
def test_a_line_break_after_the_command_is_a_space(world, text) -> None:
    said = _say(world, ADMIN, "telegram", text)
    assert said and world.graph.turns == [], f"the command went to the model as a question: {said}"


class _Phone:
    """The admin's phone: gets the approval card, and answers it or does not."""

    def __init__(self, answer: bool | None) -> None:
        self.answer, self.cards = answer, []

    async def request_approval(self, approval: Any, timeout: float) -> bool:
        from kazma_core.swarm import shared_approvals

        async def shown(_row: dict) -> None:
            """The card's buttons go: nothing to keep here."""

        self.cards.append(approval.proposed_output)
        if self.answer is not None:
            await asyncio.to_thread(shared_approvals.resolve, approval.task_id, self.answer, actor="telegram:7")
        return await shared_approvals.await_card(approval.task_id, shown)


@pytest.mark.parametrize("answer", [True, False, None], ids=["yes", "no", "no-answer"])
@pytest.mark.parametrize(("text", "on_the_card", "then"), [
    (f"/ide edit {NOTE} النص الجديد", "النص الجديد", {NOTE: "النص الجديد"}),
    (f"/ide delete {NOTE}", NOTE, {}),
], ids=["edit", "delete"])
def test_a_file_changes_only_after_a_yes(world, monkeypatch, answer, text, on_the_card, then) -> None:
    from kazma_core.swarm import bus, safety

    class Asks(safety.SafetyMiddleware):
        approval_timeout = 0.5 if answer is None else 30.0  # Settings allow 10 seconds at the least

    phone = _Phone(answer)
    monkeypatch.setattr(bus, "_bus", bus.SwarmMessageBus(phone))
    safety.set_safety(Asks(enabled=True))
    before = _state(world)
    said = _say(world, GUEST, "telegram", text)
    assert len(phone.cards) == 1 and on_the_card in phone.cards[0], f"not asked, or not for what: {phone.cards}"
    if answer:
        assert _state(world) == {**before, "files": then}, f"approved, and not done: {said}"
    else:
        assert _state(world) == before, "it touched the file without a yes"
        assert "⚠️" in said and "✅" not in said and "🗑" not in said, f"not told that it was not done: {said}"
