"""A command too long for its approval card is read whole in the chat that asked, and approved there.

What can go wrong for the owner: an Approve beside a command whose end never arrived, or for other words than the chat
showed. The real graph, tool step, handler, approval record and senders run."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from kazma_core.safety import hitl_gates
from kazma_gateway.adapters.platform_callbacks import parse_callback_data
from kazma_gateway.adapters.whatsapp_api import WhatsAppError
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.approval_words import say_key
from kazma_gateway.gateway import IncomingMessage
from tests import test_chat_app_cards_arrive as arrive
from tests.test_answered_card_decides_its_calls import _graph, _Script, world  # noqa: F401 -- the fixtures
from tests.test_chat_approval_card_shows_the_call import APPS, HEAD, apps, chat, read  # noqa: F401 -- the fixtures


def _command(length: int, name: str = "خطوة") -> str:
    return ("echo" + "".join(f" {name}-{i}" for i in range(length)))[:length - 8] + " النهاية"


def _said(app: str, bodies: list[dict]) -> str:
    return "".join(HEAD.sub("", read(app, bodies)[0]).split())


def _words(key: str) -> str:
    return "".join(say_key(f"gateway.hitl.{key}", "ar").split())


@pytest.fixture
def kazma(chat, world, monkeypatch, tmp_path):  # noqa: F811 -- the imported fixtures
    """``start(*commands)``: Kazma (re)started, its model about to ask for them. ``say(app, text)``: what the app got.
    ``asks(app)``: what is read there of the command and its card, and what its buttons send."""
    monkeypatch.setattr(hitl_gates, "_db_path_override", str(tmp_path / "gates.db"))
    ran, steps, handler = [], InMemorySaver(), {}

    async def shell_exec(command: str = "") -> str:
        ran.append(command)
        return "done"

    def start(*commands: str) -> None:
        plan = [[("shell_exec", {"command": command}) for command in commands]] if commands else []
        graph = _graph(_Script(plan), [], shell_exec=shell_exec)
        graph.checkpointer = steps
        monkeypatch.setattr(hitl_gates, "_schema_ready", False)
        handler["now"] = create_graph_handler(graph=graph, manager=chat.manager, store=_InMemoryStore())

    def say(app: str, text: str, **place: str) -> list[dict]:
        asyncio.run(handler["now"](IncomingMessage(app, f"{app}:7", text, context_metadata={**chat.place(app), **place})))
        return chat.got(app)

    def asks(app: str) -> tuple[str, dict[str, str]]:
        bodies = say(app, "شغّل الأمر")
        sent = bodies[-1].get("buttons", []) if app == "whatsapp" else arrive.buttons(app, bodies[-1])
        return _said(app, bodies), {(text := parse_callback_data(b).text).split()[1]: text for b in sent}

    return SimpleNamespace(start=start, say=say, asks=asks, ran=ran)


@pytest.mark.parametrize("typed, commands", [
    (False, [_command(6000)]), (True, [_command(6000)]), (False, [_command(2000, "a"), _command(2000, "ب")])])
@pytest.mark.parametrize("app", APPS)
def test_a_long_command_is_read_whole_and_approved_where_it_was_asked(kazma, app, typed, commands):
    kazma.start(*commands)
    seen, answers = kazma.asks(app)
    assert all("".join(command.split()) in seen for command in commands) and _words("whole_above") in seen
    approve = answers["approve"].lstrip("/" if typed else "")
    kazma.start()  # started again while the card waited
    elsewhere = kazma.say(app, approve, chat_id="99", channel_id="99")
    assert _words("command_cut_refused") in _said(app, elsewhere) and kazma.ran == [], "approved where nobody read it"
    kazma.say(app, approve)
    kazma.say(app, approve)
    assert kazma.ran == commands


@pytest.mark.parametrize("outcome", ["refused", "unknown"])
@pytest.mark.parametrize("app", APPS)
def test_a_part_that_may_not_have_arrived_leaves_deny_alone(kazma, chat, apps, monkeypatch, app, outcome):  # noqa: F811
    tried, shown, taken = [], apps._cannot_show, chat.client.send_text

    def lost(message: object) -> str:
        if "النهاية" not in str(message):
            return ""
        tried.append(message)
        if outcome == "unknown" or app == "whatsapp":
            raise httpx.ReadError("") if outcome == "unknown" else WhatsAppError(400, None, "forbidden")
        return "forbidden"

    async def send_text(to: str, text: str) -> str:
        return lost(text) or await taken(to, text)

    monkeypatch.setattr(apps, "_cannot_show", lambda name, body: lost(body) or shown(name, body))
    chat.client.send_text = send_text
    kazma.start(_command(6000))
    seen, answers = kazma.asks(app)
    assert list(answers) == ["deny"] and _words("whole_not_confirmed") in seen
    assert len(tried) == 1 or outcome == "refused", "sent twice, and nobody knows whether the first arrived"
    kazma.say(app, answers["deny"].replace("deny", "approve"))
    kazma.say(app, answers["deny"])
    assert kazma.ran == []


@pytest.mark.parametrize("app", APPS)
def test_an_approve_takes_only_the_words_the_chat_showed(chat, app):  # noqa: F811
    asked = {"tool": "shell_exec", "args": {"command": "\u202e" + _command(5000), "password": "demo-secret"}, "card_lang": "ar"}
    bodies, ident, _pressed = chat.card(app, {**asked, "interrupt_id": "gate-1"})
    assert "⟨U+202E⟩" in _said(app, bodies) and "demo-secret" not in str(bodies)
    for changed in ({"command": _command(5001)}, {**asked["args"], "password": "demo-other"}, asked["args"]):
        assert hitl_gates.gate_for("gate-1").state == "pending"
        said = _said(app, asyncio.run(chat.say(app, f"/hitl approve {ident}", {**asked, "args": changed})))
        assert (_words("command_cut_refused") in said) is (changed != asked["args"])
    assert hitl_gates.gate_for("gate-1").state != "pending"


@pytest.mark.parametrize("case", ["it arrives", "it is refused", "past 200 KB"])
@pytest.mark.parametrize("app", APPS)
def test_a_command_too_long_for_four_messages_comes_as_one_file(chat, monkeypatch, app, case):  # noqa: F811
    files, command = [], _command(210_000 if "past" in case else 170_000 if app == "slack" else 30_000, "s")

    async def upload(_self: object, _to: object, file: object, *_a: object, **_kw: object) -> str:
        files.append(file.data.decode("utf-8"))
        return "" if case == "it is refused" else "wamid.2"

    for adapter in chat.manager.adapters:
        monkeypatch.setattr(type(adapter), "_upload_and_send" if app == "whatsapp" else "_send_attachment", upload, raising=False)
    _bodies, _ident, pressed = chat.card(app, {"tool": "shell_exec", "args": {"command": command}, "interrupt_id": "gate-1"})
    assert len(files) == (0 if "past" in case else 2) and all(command in file for file in files)  # one for each turn
    assert any("approve" in button for button in pressed) is (case == "it arrives")
