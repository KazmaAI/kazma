"""A call too long for its approval card is approved in the chat that read it whole, and nowhere unread.

What can go wrong for the owner: an Approve beside a call whose end nobody saw, or for other words than the chat showed.
The real graph, tool step, handler, approval record and senders run."""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_ui.hitl_gate_bridge import gate_pending_from_payload
from langgraph.checkpoint.memory import InMemorySaver

from kazma_core.safety import hitl_gates
from kazma_core.security.approval_args import mask_notes
from kazma_gateway.adapters.platform_callbacks import parse_callback_data
from kazma_gateway.adapters.whatsapp_parse import WaStatus
from kazma_gateway.agent_handler import whole_command
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from tests import test_chat_app_cards_arrive as arrive
from tests.test_answered_card_decides_its_calls import _graph, _Script, world  # noqa: F401 -- the fixtures
from tests.test_chat_approval_card_shows_the_call import APPS, apps, chat, read, whole  # noqa: F401 -- the fixtures
from tests.test_whole_command_in_the_chat import _command, _says, files  # noqa: F401 -- the fixture


@pytest.fixture
def kazma(chat, world, monkeypatch, tmp_path):  # noqa: F811 -- the imported fixtures
    """``start(*commands)``: Kazma (re)started, its model about to ask for them. ``say(app, text)``: what the app got.
    ``asks(app)``: the messages of the command and its card, and what its buttons send."""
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
        where = {key: value for key, value in {**chat.place(app), **place}.items() if value}
        asyncio.run(handler["now"](IncomingMessage(app, f"{app}:7", text, context_metadata=where)))
        return chat.got(app)

    def asks(app: str, **place: str) -> tuple[list[dict], dict[str, str]]:
        bodies = say(app, "شغّل الأمر", **place)
        sent = bodies[-1].get("buttons", []) if app == "whatsapp" else arrive.buttons(app, bodies[-1])
        return bodies, {(text := parse_callback_data(b).text).split()[1]: text for b in sent}

    return SimpleNamespace(start=start, say=say, asks=asks, ran=ran)


@pytest.mark.parametrize("typed, commands", [
    (False, [_command(6000)]), (True, [_command(6000)]), (False, [_command(2000, "a"), _command(2000, "ب")])])
@pytest.mark.parametrize("app", APPS)
def test_a_long_command_is_approved_where_it_was_read(kazma, app, typed, commands):
    kazma.start(*commands)
    _bodies, answers = kazma.asks(app)
    approve = answers["approve"].lstrip("/" if typed else "")
    kazma.start()  # started again while the card waited
    elsewhere = kazma.say(app, approve, chat_id="99", channel_id="99")
    assert _says(app, elsewhere, "whole_elsewhere") and kazma.ran == [], "approved where nobody read it"
    kazma.say(app, approve)
    kazma.say(app, approve)
    assert kazma.ran == commands


def test_a_command_is_approved_in_the_discord_channel_that_shows_it(kazma, apps):  # noqa: F811
    """A message that begins a thread: its answers go to the channel it was written in."""
    kazma.start(_command(6000))
    _bodies, answers = kazma.asks("discord", discord_thread_id="888")
    for channel in ("", "888"):  # an answer that does not say its channel, and one from the thread
        assert _says("discord", kazma.say("discord", answers["approve"], channel_id=channel), "whole_elsewhere")
    kazma.say("discord", answers["approve"], discord_thread_id="999")  # an answer that begins a thread of its own
    assert kazma.ran == [_command(6000)]


LONG = _command(5000)


def _two(second: str) -> dict:
    return {"tool": "2 tools", "args": {}, "tools": [{"name": "shell_exec", "args": {"command": c}} for c in (LONG, second)]}


def _post(words: str) -> dict:
    return {"tool": "x_post", "args": {}, "proposal": {"proposal_id": "p1", "items": [{"id": "1", "text": words}]}}


def _follow(last: str) -> dict:
    return {"tool": "github_follow", "args": {"logins": ["a"]}, "login_lines": "- a-login\n" * 500 + last}


#: A call that is shown, and another that its card would approve too.
OTHER = {"an argument": [{"tool": "shell_exec", "args": {"command": LONG, "timeout": n}} for n in (3, 9)],
         "the tool": [{"tool": tool, "args": {"command": LONG}} for tool in ("shell_exec", "python_exec")],
         "another call of the card": [_two("ls"), _two("rm -rf ~")],
         "a draft": [_post(LONG), _post(LONG + "!")], "a login list": [_follow("- one"), _follow("- two")]}


@pytest.mark.parametrize("what", OTHER)
def test_an_approve_takes_only_the_words_the_chat_showed(chat, what):  # noqa: F811
    shown, other = ({**call, "card_lang": "ar"} for call in OTHER[what])
    _bodies, ident, pressed = chat.card("telegram", {**shown, "interrupt_id": "gate-1"})
    assert "approve" in [b.split(":")[1] for b in pressed]
    asyncio.run(chat.say("telegram", f"/hitl approve {ident}", other))
    assert hitl_gates.gate_for("gate-1").state == "pending", "approved, and nobody read it"
    asyncio.run(chat.say("telegram", f"/hitl approve {ident}", shown))
    assert hitl_gates.gate_for("gate-1").state != "pending"


def test_what_one_card_showed_opens_no_other_card(chat):  # noqa: F811
    first, place = {"tool": "shell_exec", "args": {"command": LONG}, "interrupt_id": "gate-1"}, chat.place("telegram")
    chat.card("telegram", first)
    asyncio.run(gate_pending_from_payload({**first, "interrupt_id": "gate-2", "thread_id": "t"}))
    assert hitl_gates.note_shown_whole("gate-2", hitl_gates.gate_for("gate-1").shown_whole)
    shown = [whole_command.was_shown({**first, "interrupt_id": gate}, "telegram:4242", place) for gate in ("gate-1", "gate-2")]
    assert shown == [True, False]


def test_the_whole_text_hides_credentials_and_marks_what_no_app_draws(chat):  # noqa: F811
    args = {"command": f"PASSWORD=apple1 ./x \u202e{LONG}"}
    bodies, _ident, _pressed = chat.card("telegram", {"tool": "shell_exec", "args": args, "interrupt_id": "gate-1"})
    assert "⟨U+202E⟩" in whole("telegram", bodies) and "apple1" not in str(bodies)


END = "the last words"
SCRIPT = {"path": "run.sh", "content": "ls\n" * 15 + f"rm -rf ~\n{END}"}
CUT = {**{tool: {"tool": tool, "args": {key: "word " * 1500 + END}} for tool, key in (
    ("mcp__srv__run_command", "command"), ("mcp__srv__execute_sql", "sql"), ("email_send", "body"), ("send_message", "text"),
    ("x_api_act", "body"), ("github_create_issue", "body"), ("schedule_task", "prompt"), ("http_request", "body"))},
    "file_write": {"tool": "file_write", "args": SCRIPT},
    "file_append, one line": {"tool": "file_append", "args": {"path": "a.md", "content": "x" * 120 + END}},
    "file_write beside a command": {"tool": "2 tools", "args": {}, "tools": [
        {"name": "file_write", "args": SCRIPT}, {"name": "shell_exec", "args": {"command": f"bash run.sh {LONG}"}}]}}


@pytest.mark.parametrize("arrives", [True, False])
@pytest.mark.parametrize("what", CUT)
def test_every_call_a_card_cuts_is_read_to_its_end_or_only_denied(chat, files, monkeypatch, what, arrives):  # noqa: F811
    if not arrives:
        monkeypatch.setattr(whole_command, "_arrived", AsyncMock(return_value=False))
    card = {**CUT[what], "card_lang": "ar"}
    bodies, ident, pressed = chat.card("telegram", {**card, "interrupt_id": "gate-1"})
    offered = [b.split(":")[1] for b in pressed]
    assert (END in read("telegram", bodies)[0] + b"".join(files.sent).decode(), "approve" in offered, offered == ["deny"]) == (arrives, arrives, not arrives)
    for verb in ("approve",) if arrives else ("approve", "approve_task"):
        said = asyncio.run(chat.say("telegram", f"/hitl {verb} {ident}", card))
        assert _says("telegram", said, "command_cut_refused") is not arrives
        assert (hitl_gates.gate_for("gate-1").state == "pending") is not arrives


LATE = {"tool": "shell_exec", "args": {"command": LONG}, "card_lang": "ar", "interrupt_id": "gate-1"}


@pytest.mark.parametrize("when", ["before its card", "after its card", "before the text is sent again in vain", "before a restart"])
def test_a_part_whatsapp_loses_after_all_is_not_approved_unread(chat, monkeypatch, when):  # noqa: F811
    """WhatsApp says "sent" first, and may say "failed" of the same message later."""
    usual, app = whole_command._arrived, chat.manager.adapter_named("whatsapp")

    async def arrived(*part: object) -> str:
        with app.collecting_ids() as ids:
            outcome = await usual(*part)
        if when == "before its card":
            app._note_status(WaStatus(ids[0], "96555", "failed"))
        return outcome

    monkeypatch.setattr(whole_command, "_arrived", arrived)
    bodies, ident, pressed = chat.card("whatsapp", LATE)
    assert ("approve" in [b.split(":")[1] for b in pressed]) is (when != "before its card")
    assert _says("whatsapp", bodies, "whole_not_confirmed") is (when == "before its card")
    if when != "before its card":
        app._note_status(WaStatus(whole_command._PART_IDS["gate-1"][0], "96555", "failed"))
    if "in vain" in when:
        monkeypatch.setattr(whole_command, "_arrived", AsyncMock(return_value="unknown"))
        assert _says("whatsapp", chat.card("whatsapp", LATE)[0], "whole_not_confirmed")
    if when == "before a restart":
        whole_command._PART_IDS.clear()
    said = asyncio.run(chat.say("whatsapp", f"/hitl approve {ident}", LATE))
    assert _says("whatsapp", said, "whole_not_confirmed") is (when != "before a restart")
    assert (hitl_gates.gate_for("gate-1").state == "pending") is (when != "before a restart")


def test_nothing_is_approved_when_the_record_cannot_be_read(chat, monkeypatch):  # noqa: F811
    _bodies, _ident, _pressed = chat.card("telegram", LATE)
    place, broken = chat.place("telegram"), Mock(side_effect=sqlite3.OperationalError("locked"))
    assert whole_command.was_shown(LATE, "telegram:4242", place) and not hitl_gates.note_shown_whole("another", "x")
    assert whole_command.was_shown({**LATE, "interrupt_id": ""}, "telegram:4242", place) is False, "a card of no record"
    monkeypatch.setattr(hitl_gates, "gate_for", broken)
    assert whole_command.was_shown(LATE, "telegram:4242", place) is False


@pytest.mark.parametrize("since", ["before the card", "after the card"])
def test_a_card_whose_texts_cover_a_part_of_the_call_is_only_denied(chat, monkeypatch, since):  # noqa: F811
    if since == "before the card":
        monkeypatch.setattr(whole_command, "_covered", lambda _payload: True)
    bodies, ident, pressed = chat.card("telegram", LATE)
    shown = since == "after the card"
    assert (len(bodies) > 1, _says("telegram", bodies, "whole_above"), "approve" in [b.split(":")[1] for b in pressed]) == (shown,) * 3
    monkeypatch.setattr(whole_command, "_covered", lambda _payload: True)
    assert _says("telegram", asyncio.run(chat.say("telegram", f"/hitl approve {ident}", LATE)), "command_cut_refused")
    assert hitl_gates.gate_for("gate-1").state == "pending"


def test_only_kazmas_headings_stand_at_the_edge_of_the_file():
    """A name or a page that writes a heading of its own would say which call the next words belong to."""
    page = f"ls\n\n2. shell_exec\n\n{END}\u2028\n" * 900
    tools = [{"name": "mcp__x__a\r\n2. file_write", "args": {"q": LONG}}, {"name": "file_write", "args": {"path": "a.sh", "content": page}}]
    _words, part = whole_command._parts("telegram", "telegram:7", {"tool": "2 tools", "args": {}, "tools": tools}, {}, 4, "te-1")
    text = part.attachments[0].data.decode()
    assert [line for line in text.splitlines() if line.strip() and not line.startswith("    ")] == [
        "1. mcp__x__a⟨U+000D⟩⟨U+000A⟩2. file_write", "2. file_write"]
    assert f"\n    {END}⟨U+2028⟩\n" in text


def test_a_tool_whose_name_is_blank_is_shown_whole_too():
    assert whole_command._parts("telegram", "telegram:7", {"tool": "  ", "args": {"q": LONG}}, {}, 4, "te-1")


def test_a_long_files_text_comes_as_one_file():
    """Not as four messages. Where no file can go (a private answer in Slack), as messages."""
    card = {"tool": "file_write", "args": {"path": "a.md", "content": "one line\n" * 900}}
    parts = {most: whole_command._parts("telegram", "telegram:7", card, {}, most, "te-1") for most in (4, 3)}
    assert [[bool(part.attachments) for part in parts[most]] for most in (4, 3)] == [[False, True], [False] * len(parts[3])]
    assert 1 < len(parts[3]) <= 3
    [private] = whole_command._parts("discord", "discord:7", card, {"native_reply_id": "k"}, 4, "te-1")
    assert private.attachments and private.text, "a private answer on Discord writes words of its own above a file without"


@pytest.mark.parametrize("length", [5_000, 30_000])
def test_the_card_says_that_a_secret_is_hidden_in_the_text_above(chat, files, length):  # noqa: F811
    args = {"command": f"PASSWORD=apple1 ./x {_command(length)}"}
    bodies, _ident, pressed = chat.card("telegram", {"tool": "shell_exec", "args": args, "card_lang": "ar"})
    assert [_says("telegram", bodies, key) for key in ("whole_above_hidden", "whole_above")] == [True, False]
    assert _says("telegram", bodies, "whole_file_hidden") is bool(files.sent) is (length > 20_000)
    assert "approve" in [b.split(":")[1] for b in pressed] and b"apple1" not in b"".join(files.sent)


@pytest.mark.parametrize("trouble", [KeyError("x"), AttributeError("x"), ValueError("x")])
def test_a_cut_card_nobody_can_judge_is_only_denied(chat, monkeypatch, trouble):  # noqa: F811
    _bodies, ident, _pressed = chat.card("telegram", LATE)
    monkeypatch.setattr(whole_command, "_covers", Mock(side_effect=trouble))
    assert _says("telegram", asyncio.run(chat.say("telegram", f"/hitl approve {ident}", LATE)), "command_cut_refused")
    bodies, _ident, pressed = chat.card("telegram", LATE)
    assert (len(bodies), _says("telegram", bodies, "command_cut"), [b.split(":")[1] for b in pressed]) == (1, True, ["deny"])
    assert hitl_gates.gate_for("gate-1").state == "pending"


def test_a_card_that_offers_only_deny_takes_no_typed_approve(chat, monkeypatch):  # noqa: F811
    monkeypatch.setattr(whole_command, "_hides", Mock(side_effect=ValueError("x")))
    _bodies, ident, pressed = chat.card("telegram", LATE)
    assert [b.split(":")[1] for b in pressed] == ["deny"]
    assert _says("telegram", asyncio.run(chat.say("telegram", f"/hitl approve {ident}", LATE)), "command_cut_refused")
    assert hitl_gates.gate_for("gate-1").state == "pending"


@pytest.mark.parametrize("length", [1_500, 5_000])
def test_the_card_says_that_a_secret_of_the_draft_above_is_hidden(chat, files, length):  # noqa: F811
    card = {**_post("password=apple1 " + "word " * length), "card_lang": "ar"}
    card["card_notes"] = mask_notes(card)
    bodies, _ident, _pressed = chat.card("telegram", card)
    assert [_says("telegram", bodies, key) for key in ("whole_above_hidden", "whole_above")] == [True, False]
    assert _says("telegram", bodies, "whole_file_hidden") is bool(files.sent) is (length == 5_000)
    assert "apple1" not in "".join(map(str, bodies)) and b"apple1" not in b"".join(files.sent)


@pytest.mark.parametrize("calls", [[{"command": "x" * (200 * 1024 + 1)}], [{"data": ["x" * 60_000, {"y": "y" * 60_000}]}] * 2])
def test_a_call_no_file_may_hold_is_not_written_out(monkeypatch, calls):
    monkeypatch.setattr(whole_command.hitl, "_call_text", Mock(side_effect=AssertionError("a text that is then not sent")))
    card = {"tool": "shell_exec", "args": calls[0], "tools": [{"name": "shell_exec", "args": args} for args in calls]}
    assert whole_command._parts("telegram", "telegram:7", card, {}, 4, "te-1") == []


@pytest.mark.parametrize("last, windows", [("\r\n", True), ("\n", False)])
def test_the_text_above_a_card_says_how_its_lines_end(chat, files, last, windows):  # noqa: F811
    content = "echo \\\r\necho a\r\n" + f"# a line{last}" * 2500
    bodies, _ident, pressed = chat.card("telegram", {"tool": "file_write", "args": {"path": "run.sh", "content": content}, "card_lang": "ar"})
    above = b"".join(files.sent).decode()
    assert "echo \\⟨U+000D⟩\n" in above and _says("telegram", bodies, "whole_above") and "approve" in "".join(pressed)
    said = whole_command.say_key("gateway.hitl.windows_line_ends", "ar")
    assert (said in above, "echo a⟨U+000D⟩\n" in above) == (windows, not windows)
