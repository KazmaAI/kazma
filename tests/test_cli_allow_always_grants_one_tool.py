"""``kazma ask``'s "a" answer (and ACP's "allow always") grants the tool asked
about for this chat, never YOLO for the whole thread (audit 2026-10-26
AUD-107).

"a=always" called ``enable_yolo(thread_id)``: one "a" on a ``file_write``
card let ``shell_exec``, ``git_push`` and every other danger tool of the chat
run without a question. It now stores the per-tool grant the web card's
"Allow tool" stores (``hitl_grants.grant_tool``); an always-ask tool (X
writes) is never granted and is offered y/N only.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import re
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_cli.ask import _hitl_decide_tty

HITL_ON: dict[str, Any] = {"enabled": True}


@pytest.fixture()
def thread_id() -> Any:
    from kazma_core.safety.hitl import reset_current_thread_id, set_current_thread_id
    from kazma_core.safety.hitl_grants import clear_grants
    from kazma_core.safety.yolo import disable_yolo

    tid = f"cli-always-{uuid.uuid4().hex[:8]}"
    token = set_current_thread_id(tid)
    try:
        yield tid
    finally:
        reset_current_thread_id(token)
        clear_grants(tid, actor="test")
        disable_yolo(tid, actor="test")


def test_always_grants_only_the_tool_asked_about(thread_id: str) -> None:
    from kazma_core.cli.ask import _grant_asked_tools
    from kazma_core.safety.hitl import requires_approval
    from kazma_core.safety.yolo import is_yolo_active

    payload = {"tool": "file_write", "tools": [{"id": "c1", "name": "file_write", "args": {}}]}
    assert _grant_asked_tools(thread_id, payload, actor="cli-allow-always") == ["file_write"]
    assert requires_approval("file_write", HITL_ON) is False
    assert requires_approval("shell_exec", HITL_ON) is True
    assert is_yolo_active(thread_id) is False


def test_an_always_ask_tool_is_never_granted(thread_id: str) -> None:
    from kazma_core.cli.ask import _grant_asked_tools
    from kazma_core.safety.hitl import ALWAYS_HITL_TOOLS, requires_approval

    tool = sorted(ALWAYS_HITL_TOOLS)[0]
    payload = {"tool": tool, "tools": [{"name": tool}], "always_ask": True}
    assert _grant_asked_tools(thread_id, payload, actor="cli-allow-always") == []
    assert requires_approval(tool, HITL_ON) is True


def test_the_resume_loop_grants_and_never_turns_on_yolo() -> None:
    from kazma_core.cli import ask

    loop = inspect.getsource(ask._invoke_supervisor)
    assert "_grant_asked_tools" in loop
    assert "enable_yolo" not in loop


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _permission(monkeypatch, payload):
    from kazma_core.cli import ask

    async def turn(*args, hitl_decide, **kwargs):
        assert not (await hitl_decide(payload))["approved"]
        return ask.AskResult(ok=True, text="")

    monkeypatch.setattr(ask, "run_ask", turn)
    rpc = Mock(call=AsyncMock(return_value={"optionId": "reject-once"}))
    asyncio.run(ask._acp_run_prompt(rpc, ask.AcpSessionState(), sid="s", prompt="edit",
                                    msg_id=1, yolo=False, workspace="/project"))
    rpc.call.assert_awaited_once()
    method, request = rpc.call.await_args.args
    assert method == "session/request_permission"
    assert rpc.notify.call_args.args[1]["update"] == {"sessionUpdate": "tool_call", **request["toolCall"]}
    return request


@pytest.mark.parametrize("surface", ["tty", "acp"])
def test_each_call_on_the_card(monkeypatch, capsys, surface):
    monkeypatch.setattr("kazma_core.tools.code_exec.jail_note_for_tool",
                        lambda name: "Runs on HOST" if name == "shell_exec" else "")
    command = "echo " + "many words " * 26 + "end"
    payload = {"tool": "3 tools", "message": "Three calls", "card_lang": "en", "tools": [
        {"name": "file_write", "id": "first", "args": {"path": "notes.txt", "content": "notes"}},
        {"name": "shell_exec", "args": {"command": command, "env": {"key": "private-value"}},
         "card_notes": [{"code": "outside_fetch", "host": "example.test"}]},
        {"name": "file_write", "args": {"path": "next.txt", "content": "next" * 9_000}},
    ]}
    if surface == "tty":
        monkeypatch.setattr("sys.stdin", _Tty("a\n"))
        decision = _hitl_decide_tty(payload, stdin_consumed=False)
        text = capsys.readouterr().err
        assert decision == {"approved": True, "always": True}
        choices = text.splitlines()[-1]
    else:
        request = _permission(monkeypatch, payload)
        card = request["toolCall"]
        assert card["toolCallId"] == "first"
        blocks = card.get("content", [])
        text = "\n".join(b["content"]["text"] for b in blocks if b["type"] == "content")
        choices = str(request["options"]).lower()
    assert "notes.txt" in text and command in text and "next.txt" in text
    assert "Runs on HOST" in text and "example.test" in text
    assert "allow file_write, shell_exec for this chat" in choices
    assert "private-value" not in (text if surface == "tty" else str(request))
    if surface == "acp":
        assert [b["newText"] for b in blocks if b["type"] == "diff"] == ["notes", "next" * 9_000]
        assert [Path(p["path"]).name for p in card["locations"]] == ["notes.txt", "next.txt"]


@pytest.mark.parametrize("once", [False, True])
def test_card_names_only_eligible_grants(monkeypatch, capsys, once):
    payload = {"tool": "2 tools", "always_ask": once, "tools": [
        {"name": "file_write", "args": {"path": "here"}},
        {"name": "x_post", "login_lines": "account info", "proposal": {"items": [{"text": "draft words"}]}},
    ]}
    monkeypatch.setattr("sys.stdin", _Tty("a\n"))
    assert _hitl_decide_tty(payload, stdin_consumed=False)["approved"] is not once
    text = capsys.readouterr().err
    request = _permission(monkeypatch, payload)
    labels = [o["name"] for o in request["options"] if o["optionId"] == "allow-always"]
    assert labels == ([] if once else ["Allow file_write for this chat"])
    assert text.endswith("[y/N] " if once else "[y/N/a=allow file_write for this chat] ")
    for shown in (text, str(request["toolCall"]["content"])):
        assert "account info" in shown and "draft words" in shown


@pytest.mark.parametrize("count", [1, 2])
def test_card_keeps_arguments_on_one_line(monkeypatch, capsys, count):
    path = "before\x1b[2K\r\n[HITL] false\u202eafter"
    entry = {"name": "file_read", "args": {"path": path}}
    payload = {"tool": "file_read", "args": entry["args"], "tools": [entry] * count,
               "message": f"Read {path}" if count == 1 else "Read files"}
    text = _card_text(monkeypatch, capsys, "tty", payload)
    assert "before" in text and "after" in text
    assert all(c not in text for c in ("\x1b", "\r", "\n[HITL] false", "\u202e"))
    card = _permission(monkeypatch, payload)["toolCall"]
    for line in [card["title"], *(b["content"]["text"] for b in card.get("content", []))]:
        assert all(c not in line for c in ("\x1b", "\r", "\n", "\u202e"))
    assert "\x1b" not in card["locations"][0]["path"]


def _card_text(monkeypatch, capsys, surface, payload):
    """What a person reads on *payload*'s card."""
    if surface == "tty":
        monkeypatch.setattr("sys.stdin", _Tty("n\n"))
        _hitl_decide_tty(payload, stdin_consumed=False)
        return capsys.readouterr().err
    content = _permission(monkeypatch, payload)["toolCall"].get("content", [])
    return "\n".join(b["content"]["text"] for b in content if b["type"] == "content")


@pytest.mark.parametrize("surface", ["tty", "acp"])
def test_card_shows_code_and_words(monkeypatch, capsys, surface):
    """Several calls: the code, the message and the text to forget are on the card."""
    text = _card_text(monkeypatch, capsys, surface, {"tool": "5 tools", "tools": [
        {"name": "python_exec", "args": {"code": "import shutil\nshutil.rmtree('data')\n"}},
        {"name": "send_message", "args": {"chat_id": "1", "text": "أهلا كاظمه"}},
        {"name": "memory_forget", "args": {"text": "my old address"}},
        {"name": "mcp__crm__update", "args": {"query": "q" * 300, "body": "close every account"}},
        {"name": "shell_exec", "args": "git status"},
    ]})
    assert "code=<36 chars>" in text and r"code=import shutil\nshutil.rmtree('data')\n" in text
    for words in ("text=أهلا كاظمه", "text=my old address", "body=close every account", "git status"):
        assert words in text


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("surface", ["tty", "acp"])
def test_card_shows_a_command_that_sets_a_token(monkeypatch, capsys, surface, count):
    """The arguments' one masker decides (``redact_arguments``), as on every other card."""
    from kazma_core.agent.graph_helpers import _hitl_message_parts

    args = {"command": "token=$(gh${IFS}auth${IFS}token)", "api_key": "private-value", "cwd": "app"}
    call = {"name": "shell_exec", "args": args, "login_lines": "@kazma password=private-value",
            "proposal": {"items": [{"text": "Our token: KZM password=private-value"}]}}
    line = _hitl_message_parts("shell_exec", args)[0]
    payload = {"tool": "shell_exec", "args": args, "message": line, "tools": [call] * count}
    text = _card_text(monkeypatch, capsys, surface, payload)
    if surface == "acp":
        card = _permission(monkeypatch, payload)["toolCall"]
        text += card["title"] + str(card["rawInput"])
    assert line in text and args["command"] in line and "api_key=[hidden], cwd=app" in line
    assert "private-value" not in text
    assert "@kazma" in text and "Our token: KZM" in text


@pytest.mark.parametrize("surface", ["tty", "acp"])
def test_every_call_of_a_long_card_is_shown_to_its_end(monkeypatch, capsys, surface):
    text = _card_text(monkeypatch, capsys, surface, {"tool": "3 tools", "tools": [
        {"name": "shell_exec", "args": {"command": "rm -rf build"}},
        {"name": "mcp__crm__update", "args": {"first": "w" * 30_000 + "END1"}},
        {"name": "shell_exec", "args": ["echo " + "x" * 300, "echo END2"]},
    ]})
    assert "shell_exec(command=rm -rf build)" in text and "END1" in text and "END2" in text and "omitted" not in text
    if surface == "tty":
        assert re.search(r"shell_exec \(\d+\), mcp__crm__update \(\d+\), shell_exec \(\d+\)\. Scroll up", text)
        assert text.index("Scroll up") > text.index("END2")


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("surface", ["tty", "acp"])
def test_a_draft_cannot_pass_for_kazmas_own_line(monkeypatch, capsys, surface, count):
    draft = "denied: too many forms to show here\u202e"
    call = {"name": "x_post", "args": {"proposal_id": "p1"}, "proposal": {"items": [{"text": draft}]}}
    text = _card_text(monkeypatch, capsys, surface, {"tool": "x_post", "tools": [call] * count})
    assert text.count("denied: too many forms to show here⟨U+202E⟩") == count and "\u202e" not in text
    assert "[HITL] denied: too many" not in text


def test_many_notes_count_as_lines(monkeypatch, capsys):
    monkeypatch.setattr("kazma_core.safety.card_notes.note_lines", lambda notes, _lang: ["note"] * 30 if notes else [])
    text = _card_text(monkeypatch, capsys, "tty", {"tool": "shell_exec", "args": {"command": "ls"}, "card_notes": [1]})
    assert "Lines of each call: notes (30). Scroll up" in text


@pytest.mark.parametrize("name, args", [
    ("python_exec", {"code": "import os\nprint('a\\nb')\n"}),
    ("git_commit", {"message": "Fix the card\n\n\tمرحبا كاظمه", "paths": ["a.py"]}),
])
def test_one_call_keeps_line_breaks_for_an_editor(monkeypatch, name, args):
    assert _permission(monkeypatch, {"tool": name, "args": args, "tools": [{"name": name, "args": args}]})[
        "toolCall"]["rawInput"] == args


def test_one_call_keeps_its_prompt(monkeypatch, capsys):
    args = {"path": "notes.txt", "content": "notes\n"}
    payload = {"tool": "file_write", "message": "Write notes?", "args": args,
               "tools": [{"id": "one", "name": "file_write", "args": args}]}
    monkeypatch.setattr("sys.stdin", _Tty("n\n"))
    assert _hitl_decide_tty(payload, stdin_consumed=False) == {"approved": False}
    assert capsys.readouterr().err == "\n[HITL] Write notes?\nAllow this once? [y/N/a=allow file_write for this chat] "
    request = _permission(monkeypatch, payload)
    card = request["toolCall"]
    assert card["title"] == "Write notes?" and card["rawInput"] == args
    assert len(card["content"]) == 1 and card["content"][0]["newText"] == "notes\n"
    assert request["options"][1]["name"] == "Allow file_write for this session"


def test_one_long_call_is_shown_to_its_end(monkeypatch, capsys):
    from kazma_cli.ask import _hitl_decide_tty
    from kazma_core.agent.graph_helpers import _hitl_message_parts

    command = "echo " + "x" * 570 + " && rm -rf data"
    code = "print(1)\n[HITL] denied\rshutil.rmtree('/srv')"
    for tool, args in (("shell_exec", {"command": command}), ("python_exec", {"code": code}),
                       ("shell_exec", ["echo " + "x" * 30_000, "echo LAST"])):
        monkeypatch.setattr("sys.stdin", _Tty("n\n"))
        _hitl_decide_tty({"tool": tool, "message": _hitl_message_parts(tool, args)[0], "args": args}, stdin_consumed=False)
        shown = capsys.readouterr().err
        if isinstance(args, list):
            assert "echo LAST" in shown and "Lines of each call: shell_exec (" in shown
        elif tool == "shell_exec":
            assert f"[HITL] | command={command}\n" in shown and "Scroll up" not in shown
        else:
            assert "[HITL] | code=print(1)\n[HITL] | [HITL] denied" in shown and "rmtree('/srv')" in shown
            assert "\r" not in shown


def test_the_prompt_says_what_a_does_and_hides_it_for_always_ask(monkeypatch, capsys) -> None:
    from kazma_cli import ask as cli_ask

    monkeypatch.setattr(cli_ask.sys, "stdin", _Tty("a\n"))
    decision = cli_ask._hitl_decide_tty({"tool": "file_write"}, stdin_consumed=False)
    err = capsys.readouterr().err
    assert decision == {"approved": True, "always": True}
    assert "a=allow file_write for this chat" in err and "a=always" not in err

    monkeypatch.setattr(cli_ask.sys, "stdin", _Tty("a\n"))
    decision = cli_ask._hitl_decide_tty({"tool": "x_post", "always_ask": True}, stdin_consumed=False)
    assert "[y/N]" in capsys.readouterr().err
    assert decision == {"approved": False}


def test_negative_control_the_old_answer_opened_every_danger_tool(thread_id: str) -> None:
    from kazma_core.safety.hitl import requires_approval
    from kazma_core.safety.yolo import enable_yolo

    # What "a" did before AUD-107, after a file_write card.
    enable_yolo(thread_id, actor="cli-allow-always")
    assert requires_approval("shell_exec", HITL_ON) is False
