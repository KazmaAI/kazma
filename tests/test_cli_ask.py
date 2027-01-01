"""kazma ask + ACP JSON-RPC (no live LLM)."""

from __future__ import annotations

import asyncio
import io
import json
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core.cli.ask import (
    ACP_PROTOCOL_VERSION,
    AcpSessionState,
    AskOptions,
    acp_tool_call_content,
    apply_repl_line,
    extract_hitl_interrupt,
    handle_acp_request,
    map_permission_outcome,
    parse_ask_argv,
    prompt_from_acp_blocks,
    run_ask,
    tool_kind_for,
)


class TestParse:
    def test_prompt_and_flags(self) -> None:
        o = parse_ask_argv(["--plan", "--json", "fix", "the", "tests"])
        assert o.plan is True
        assert o.json_out is True
        assert o.prompt == "fix the tests"
        assert o.acp is False
        assert o.stream is True

    def test_workspace_and_yolo(self) -> None:
        o = parse_ask_argv(["--workspace", "/tmp/ws", "--yolo", "hello"])
        assert o.workspace == "/tmp/ws"
        assert o.yolo is True
        assert o.prompt == "hello"

    def test_no_stream(self) -> None:
        o = parse_ask_argv(["--no-stream", "hi"])
        assert o.stream is False
        assert o.prompt == "hi"

    def test_unknown_flag(self) -> None:
        with pytest.raises(ValueError, match="Unknown flag"):
            parse_ask_argv(["--nope", "x"])

    def test_help(self) -> None:
        assert parse_ask_argv(["--help"]).help is True


class TestRepl:
    def test_exit_and_new_and_prompt(self) -> None:
        tid, prompt = apply_repl_line("/exit", "cli-1")
        assert tid == "cli-1"
        assert prompt == ""
        tid2, prompt2 = apply_repl_line("/new", "cli-1")
        assert tid2 != "cli-1"
        assert prompt2 is None
        tid3, prompt3 = apply_repl_line("fix the tests", "cli-1")
        assert tid3 == "cli-1"
        assert prompt3 == "fix the tests"

    def test_two_prompts_share_thread_id(self) -> None:
        seen: list[str] = []
        opts = AskOptions(thread_id="cli-fixed")
        for line in ("fix the tests", "now run them"):
            tid, prompt = apply_repl_line(line, opts.thread_id)
            assert prompt
            opts.thread_id = tid
            seen.append(opts.thread_id)
        assert seen == ["cli-fixed", "cli-fixed"]


class TestToolKind:
    def test_kinds(self) -> None:
        assert tool_kind_for("file_write") == "edit"
        assert tool_kind_for("file_apply_patch") == "edit"
        assert tool_kind_for("file_apply_patch_set") == "edit"
        assert tool_kind_for("shell_exec") == "execute"
        assert tool_kind_for("file_read") == "read"
        assert tool_kind_for("codebase_search") == "search"
        assert tool_kind_for("file_delete") == "delete"
        assert tool_kind_for("memory_store") == "other"


class TestHitlHelpers:
    def test_extract_from_snapshot(self) -> None:
        class Intr:
            value = {"type": "hitl_approval", "tool": "shell_exec", "args": {"c": "1"}}

        class Task:
            interrupts = [Intr()]

        class Snap:
            tasks = [Task()]

        payload = extract_hitl_interrupt(Snap())
        assert payload is not None
        assert payload["tool"] == "shell_exec"

    def test_extract_from_interrupt_list(self) -> None:
        snap = {"__interrupt__": [{"type": "hitl_approval", "tool": "file_write"}]}
        assert extract_hitl_interrupt(snap)["tool"] == "file_write"

    def test_extract_none(self) -> None:
        class Snap:
            tasks = []

        assert extract_hitl_interrupt(Snap()) is None
        assert extract_hitl_interrupt(None) is None
        assert extract_hitl_interrupt({}) is None

    def test_map_allow_once(self) -> None:
        r = map_permission_outcome(
            {"outcome": {"outcome": "selected", "optionId": "allow-once"}}
        )
        assert r["approved"] is True
        assert not r.get("always")

    def test_map_allow_always(self) -> None:
        r = map_permission_outcome({"outcome": {"optionId": "allow-always"}})
        assert r["approved"] is True
        assert r["always"] is True

    def test_map_reject(self) -> None:
        r = map_permission_outcome({"outcome": {"optionId": "reject-once"}})
        assert r["approved"] is False

    def test_map_cancelled(self) -> None:
        r = map_permission_outcome({"outcome": {"outcome": "cancelled"}})
        assert r["approved"] is False
        assert r.get("cancelled") is True


class TestAcp:
    def test_prompt_blocks(self) -> None:
        text = prompt_from_acp_blocks(
            [
                {"type": "text", "text": "Look at this"},
                {
                    "type": "resource",
                    "resource": {"uri": "file:///x.py", "text": "print(1)"},
                },
            ]
        )
        assert "Look at this" in text
        assert "print(1)" in text

    def test_initialize_and_session_new(self) -> None:
        st = AcpSessionState()
        init = handle_acp_request(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {"protocolVersion": 1},
            },
            st,
        )
        assert init is not None
        assert init["result"]["protocolVersion"] == ACP_PROTOCOL_VERSION
        assert init["result"]["agentInfo"]["name"] == "kazma"
        assert st.initialized is True

        new = handle_acp_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "session/new",
                "params": {"cwd": "/tmp/proj"},
            },
            st,
        )
        assert new is not None
        sid = new["result"]["sessionId"]
        assert sid in st.sessions
        assert st.workspace == "/tmp/proj"

    def test_prompt_is_async_marker(self) -> None:
        st = AcpSessionState()
        handle_acp_request(
            {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}},
            st,
        )
        handle_acp_request(
            {"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {}},
            st,
        )
        resp = handle_acp_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/prompt",
                "params": {
                    "sessionId": next(iter(st.sessions)),
                    "prompt": [{"type": "text", "text": "hello"}],
                },
            },
            st,
        )
        assert resp is not None
        assert resp["_async"] == "prompt"
        assert resp["prompt"] == "hello"

    def test_unknown_method(self) -> None:
        st = AcpSessionState()
        err = handle_acp_request(
            {"jsonrpc": "2.0", "id": 9, "method": "nope/x", "params": {}},
            st,
        )
        assert err is not None
        assert err["error"]["code"] == -32601

    def test_cancel_is_notification(self) -> None:
        st = AcpSessionState()
        assert handle_acp_request(
            {"jsonrpc": "2.0", "method": "session/cancel", "params": {}},
            st,
        ) is None

    def test_cancel_sets_session_event(self) -> None:
        st = AcpSessionState()
        ev = st.reset_cancel("sess-1")
        handle_acp_request(
            {
                "jsonrpc": "2.0",
                "method": "session/cancel",
                "params": {"sessionId": "sess-1"},
            },
            st,
        )
        assert ev.is_set()

    def test_patch_set_emits_acp_diffs(self) -> None:
        blocks = acp_tool_call_content(
            "file_apply_patch_set",
            {
                "patches": [
                    {
                        "path": "app.py",
                        "old_string": "return a + b + 1",
                        "new_string": "return a + b",
                    }
                ]
            },
            workspace="/tmp/ws",
        )
        assert len(blocks) == 1
        assert blocks[0]["type"] == "diff"
        assert blocks[0]["path"].endswith("app.py")
        assert "a + b + 1" in (blocks[0].get("oldText") or "")
        assert blocks[0]["newText"] == "return a + b"

    def test_file_write_diff_old_text_null(self) -> None:
        blocks = acp_tool_call_content(
            "file_write", {"path": "new.py", "content": "print(1)\n"}, workspace="/tmp"
        )
        assert blocks[0]["oldText"] is None
        assert "print(1)" in blocks[0]["newText"]


class TestRunAsk:
    @pytest.mark.asyncio
    async def test_empty_prompt(self) -> None:
        r = await run_ask("")
        assert r.ok is False
        assert "Empty" in r.error

    @pytest.mark.asyncio
    async def test_invoke_monkeypatch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def fake(prompt: str, *, thread_id: str, **kwargs: object) -> str:
            assert "hello" in prompt
            return "world"

        monkeypatch.setattr("kazma_core.cli.ask._invoke_supervisor", fake)
        monkeypatch.setattr("kazma_core.cli.ask._boot_env", lambda **k: None)
        r = await run_ask("hello", AskOptions(prompt="hello"))
        assert r.ok is True
        assert r.text == "world"
        assert r.thread_id.startswith("cli-")

    @pytest.mark.asyncio
    async def test_on_event_tokens_and_done(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        events: list[dict] = []

        async def fake(
            prompt: str,
            *,
            thread_id: str,
            on_event=None,
            **kwargs: object,
        ) -> str:
            if on_event:
                on_event({"event": "token", "text": "hi"})
            return "hi there"

        monkeypatch.setattr("kazma_core.cli.ask._invoke_supervisor", fake)
        monkeypatch.setattr("kazma_core.cli.ask._boot_env", lambda **k: None)
        r = await run_ask(
            "x",
            AskOptions(prompt="x", stream=True),
            on_event=events.append,
        )
        assert r.ok is True
        assert r.streamed is True
        kinds = [e["event"] for e in events]
        assert "token" in kinds
        assert "done" in kinds

    @pytest.mark.asyncio
    async def test_no_stream_skips_streamed_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fake(prompt: str, *, thread_id: str, **kwargs: object) -> str:
            return "full"

        monkeypatch.setattr("kazma_core.cli.ask._invoke_supervisor", fake)
        monkeypatch.setattr("kazma_core.cli.ask._boot_env", lambda **k: None)
        r = await run_ask("x", AskOptions(stream=False), on_event=lambda e: None)
        assert r.ok is True
        assert r.streamed is False


@pytest.mark.parametrize("surface", ["json", "editor"])
def test_running_calls_match_their_cards(monkeypatch, capsys, tmp_path, surface):
    from kazma_cli.ask import run
    from kazma_core import agent_runner
    from kazma_core.agent import graph_builder, turn
    from kazma_core.cli import ask
    from kazma_core.safety import hitl

    path = r"C:\work\قائمة.txt"
    url = "https://demo:sample-pass@example.test"
    bearer = "Bearer mock-credential-123456789"
    patch = {"path": "ملاحظات.txt", "old_string": url, "new_string": "نص\u202e" + bearer}
    calls = [
        ("file_write", {"path": path, "content": "سطر\r\n" + url}),
        ("file_apply_patch", patch),
        ("file_apply_patch_set", {"patches": [patch, {"path": bearer, "patch": "+سطر\n"}]}),
        ("shell_exec", {"command": f"echo '{bearer}'"}),
        ("read_url", {"url": url, "headers": {"X-Api-Key": "sample-header"}}),
        ("mcp__demo__read", {"client_secret": "sample-named", "id": url}),
        ("file_write", {"path": path, "content": "حليب، خبز\n"}),
        ("mcp__demo__list", {"limit": 3, "terms": ["سلام", "hello", 2, True, None]}),
    ]
    original = deepcopy(calls)
    pending = iter(calls)
    ran = []
    result = {"content": "echo " + bearer}
    agent = Mock()

    async def execute(name, args):
        ran.append((name, args))
        return result

    async def step(*, graph, thread_id, state, **kwargs):
        if hasattr(state, "resume"):
            assert state.resume["approved"]
            assert await graph.execute(*calls[len(ran)]) is result
        call = next(pending, None)
        card = {"tool": call[0], "args": call[1]} if call else None
        return turn.TurnResult(thread_id, interrupt_payload=card)

    agent.tools.execute = execute
    monkeypatch.setattr(ask, "_boot_env", lambda **kw: None)
    monkeypatch.setattr(agent_runner, "load_config", dict)
    monkeypatch.setattr(agent_runner, "KazmaAgent", lambda config: agent)
    monkeypatch.setattr(hitl, "get_hitl_config", lambda raw: {"enabled": False})
    monkeypatch.setattr(graph_builder, "build_supervisor_graph", lambda **kw: kw["tool_executor"])
    monkeypatch.setattr(turn, "run_agent_turn", step)
    monkeypatch.setattr("kazma_core.tools.code_exec.jail_note_for_tool", lambda name: "")
    if surface == "json":
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdin.readline", lambda: "y\n")
        assert run(["--json", "hello"]) == 0
        wire = capsys.readouterr().out
        events = list(map(json.loads, wire.splitlines()))
        shown = [e["args"] for e in events if e["event"] == "tool_start"]
        cards = [e["args"] for e in events if e["event"] == "hitl"]
        answers = [e["text"] for e in events if e["event"] == "tool_end"]
    else:
        out = io.StringIO()
        rpc = ask._JsonRpcStdio(io.StringIO(), out)
        rpc.call = AsyncMock(return_value={"optionId": "allow-once"})
        asyncio.run(ask._acp_run_prompt(rpc, AcpSessionState(), sid="s", prompt="hello",
                                        msg_id=1, yolo=False, workspace=str(tmp_path)))
        wire = out.getvalue()
        updates = [m["params"]["update"] for m in map(json.loads, wire.splitlines()) if "params" in m]
        running = [u for u in updates if u["status"] == "in_progress"]
        approvals = [u for u in updates if u["status"] == "pending"]
        shown = [u["rawInput"] for u in running]
        cards = [u["rawInput"] for u in approvals]
        answers = [u["content"][0]["content"]["text"] for u in updates if u["status"] == "completed"]
        for live, card in zip(running, approvals, strict=True):
            assert live["locations"] == card["locations"]
            if live["kind"] == "edit":
                assert live["content"] == card["content"]
        assert running[-2]["content"] == acp_tool_call_content(*calls[-2], workspace=str(tmp_path))
        assert running[-2]["locations"] == [{"path": running[-2]["content"][0]["path"]}]
    assert ran == original
    assert all(real is args for (_, real), (_, args) in zip(ran, calls, strict=True))
    assert shown == [ask._approval_args(*call) for call in original] == cards
    assert shown[-2:] == [args for _, args in original[-2:]]
    assert "⟨U+202E⟩" in wire
    assert len(answers) == len(calls) and all(text.startswith("echo ") for text in answers)
    for secret in ("sample-pass", "sample-header", "mock-credential-123456789", "sample-named"):
        assert secret not in wire
    assert result["content"] == "echo " + bearer


@pytest.mark.asyncio
async def test_unreadable_arguments_still_run():
    from kazma_core.cli import ask

    events = []
    inner = Mock(execute=AsyncMock(return_value={"content": "done"}))

    class Unreadable(dict):
        def items(self):
            raise RuntimeError("private details")

    for args in ({"id": object()}, {"nested": Unreadable(value="private")}):
        events.clear()
        await ask._EmittingExecutor(inner, events.append).execute("example", args)
        assert inner.execute.await_args.args[1] is args
        start, end = events
        assert start["tool"] == "example" and start["args"] == {}
        assert start["tool_id"] == end["tool_id"] and end["text"] == "done"

    await ask._EmittingExecutor(inner, events.append).execute("example", ["not named"])
    assert events[-2]["args"] == {"arguments": ["not named"]} and inner.execute.await_args.args[1] == ["not named"]


@pytest.mark.asyncio
async def test_a_long_answer_is_masked_before_it_is_cut():
    from kazma_core.cli import ask

    events = []
    password = "x7" * 5000
    inner = Mock(execute=AsyncMock(return_value={"content": f"https://demo:{password}@example.test ok"}))
    await ask._EmittingExecutor(inner, events.append).execute("example", {})
    assert "x7x7" not in events[-1]["text"] and events[-1]["text"].endswith("example.test ok")


class TestCliWrapper:
    def test_json_ndjson_tokens(self, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
        from kazma_core.cli.ask import AskResult

        async def fake_run_ask(prompt, opts, *, on_event=None, hitl_decide=None):
            assert prompt == "hello"
            if on_event:
                on_event({"event": "token", "text": "hi"})
                on_event({"event": "tool_start", "tool": "file_read"})
                on_event({"event": "done", "ok": True, "text": "hi", "thread_id": "t"})
            return AskResult(ok=True, text="hi", thread_id="t", streamed=True)

        monkeypatch.setattr("kazma_cli.ask.run_ask", fake_run_ask)
        from kazma_cli.ask import run

        code = run(["--json", "hello"])
        assert code == 0
        lines = [
            json.loads(line)
            for line in capsys.readouterr().out.strip().splitlines()
            if line.strip()
        ]
        assert any(row.get("event") == "token" for row in lines)
        assert any(row.get("event") == "done" for row in lines)

    def test_no_stream_json_blob(self, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
        from kazma_core.cli.ask import AskResult

        async def fake_run_ask(prompt, opts, *, on_event=None, hitl_decide=None):
            assert on_event is None
            return AskResult(ok=True, text="full", thread_id="t", streamed=False)

        monkeypatch.setattr("kazma_cli.ask.run_ask", fake_run_ask)
        from kazma_cli.ask import run

        code = run(["--json", "--no-stream", "hello"])
        assert code == 0
        blob = json.loads(capsys.readouterr().out)
        assert blob["ok"] is True
        assert blob["text"] == "full"

    def test_tty_hitl_yes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kazma_cli.ask import _hitl_decide_tty

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("sys.stdin.readline", lambda: "y\n")
        r = _hitl_decide_tty(
            {"tool": "shell_exec", "message": "run echo"},
            stdin_consumed=False,
        )
        assert r == {"approved": True}

    def test_hitl_deny_when_stdin_consumed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kazma_cli.ask import _hitl_decide_tty

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        r = _hitl_decide_tty({"tool": "shell_exec"}, stdin_consumed=True)
        assert r["approved"] is False
