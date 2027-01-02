"""End-to-end regression for the 2026-08-28 incident, at the streamer level.

The sequence that broke, verbatim from the live logs and the Postgres
transcript:

    23:59:00  user: "why not sending them now?"
    00:00:21  turn pauses on a 4-tool approval card
              -> detached callback persists 125 chars   (00:00:21.405)
              -> HITL interrupt detected                (00:00:21.413)   <- 8 ms
              -> live final persist appends the SAME 125 chars again
    00:00:58  user approves; 4 tweets post (HTTP 201 x4)
    00:01:15  server produces the 1,781-char final answer
              -> POST /api/approve streams it and persists NOTHING

Stored result: two identical narration rows, no final answer. What the user
saw after refreshing: their question answered by a stub, twice.

This test drives the real ``_stream_langgraph_events`` through both halves —
the interrupted prompt turn and the approve-resume turn — against a fake
graph and a fake store, and asserts the transcript a reload would render.
"""

from __future__ import annotations

# Patch the seam at its definition site: these helpers moved into
# kazma_ui.sse_chat._helpers when the module was split (audit O5),
# and the callers resolve them through that module object.
from kazma_ui.sse_chat import _helpers as _sse_helpers

import asyncio
from types import SimpleNamespace

import pytest
from kazma_ui import reply_sink
from kazma_ui.reply_sink import resolve_reply_turn
from kazma_ui.sse_chat import _stream_langgraph_events
from kazma_ui.sse_chat._streaming import mark_thread_unpaused
from langgraph.types import Command

NARRATION = "The state is now clear from the DBs - let me pull the exact texts."
FINAL = "Posted all 4 Arabic tweets. " * 60  # a long real answer


class _Session:
    def __init__(self):
        self.session_id = "sess-1"
        self.thread_id = "thread-1"
        self.messages = [{"role": "user", "content": "why not sending them now?"}]


class _Transact:
    def __init__(self, store):
        self._store = store

    def __enter__(self):
        return self._store.session

    def __exit__(self, *exc):
        return False


class _Store:
    def __init__(self):
        self.session = _Session()

    def transact(self, session_id):
        return _Transact(self)

    def get(self, session_id):
        return self.session

    def add_usage(self, session_id, tokens, cost):
        return tokens, cost


class _Snap:
    """Graph snapshot: paused on an approval, or finished."""

    def __init__(self, text, paused):
        self.values = {
            "messages": [
                {"role": "user", "content": "why not sending them now?"},
                {"role": "assistant", "content": text},
            ]
        }
        if paused:
            interrupt = SimpleNamespace(
                value={
                    "type": "hitl_approval",
                    "kind": "security",
                    "tool": "4 tools",
                    "args": {},
                }
            )
            self.tasks = [SimpleNamespace(interrupts=[interrupt])]
            self.next = ("ToolWorker",)
        else:
            self.tasks = []
            self.next = ()


class _Graph:
    """Pauses on the first run, completes on the resume."""

    def __init__(self):
        self.snap = _Snap(NARRATION, paused=True)

    def astream_events(self, *a, **k):
        # Model the graph's durable state merge, including the execution
        # workspace captured by the turn entry wrapper.
        self.snap.values["workspace_root"] = a[0]["workspace_root"]
        async def _gen():
            return
            yield  # pragma: no cover - empty async generator

        return _gen()

    async def ainvoke(self, *a, **k):
        workspace_root = self.snap.values["workspace_root"]
        self.snap = _Snap(FINAL, paused=False)
        self.snap.values["workspace_root"] = workspace_root
        return {}

    async def aget_state(self, config):
        return self.snap


@pytest.fixture
def store(monkeypatch):
    st = _Store()
    monkeypatch.setattr(reply_sink, "_store", lambda: st)
    from kazma_ui import sse_chat

    monkeypatch.setattr(_sse_helpers, "_module_store", lambda: st)
    reply_sink.reset_reply_turns()
    yield st
    reply_sink.reset_reply_turns()


async def _drain(gen):
    async for _ in gen:
        pass


@pytest.mark.parametrize("surface", ["pause", "decision", "start", "resume"])
async def test_browser_card_text(store, surface):
    import json

    from kazma_core.llm_stream import emit_tool_activity
    from kazma_core.safety.hitl_gates import gate_for
    from kazma_core.security.approval_args import arguments_digest
    from kazma_ui.delivery import get_turn_broker
    from kazma_ui.sse_chat._streaming import stamp_hitl_part_state

    tid = "mask-" + surface
    args = {"code": 'api_key = load_key("abc123")'}
    patch = {"name": "file_apply_patch", "args": {"patch": "+مرحبا\n"}}
    long = {"name": "shell_exec", "args": {"command": "echo " + "x" * 5000}}
    card = dict(type="hitl_approval", tool="python_exec", args=args, interrupt_id=tid,
                tools=[dict(name="python_exec", args=args), patch, long], items=[{"arguments": args}])

    class Graph(_Graph):
        async def astream_events(self, state, *a, **kw):
            self.snap.values["workspace_root"] = state["workspace_root"]
            if surface == "start":
                yield dict(event="on_tool_start", name="python_exec", run_id="c", data={"input": args})

        async def ainvoke(self, *a, **kw):
            emit_tool_activity("start", "python_exec", call_id="c", inputs=args, thread_id=tid)
            return await super().ainvoke(*a, **kw)

    graph = Graph()
    graph.snap.tasks[0].interrupts[0].value = card
    turn = reply_sink.open_reply_turn(tid)
    config = {"configurable": {"thread_id": tid}}
    params = dict(thread_id=tid, session_id="sess-1", reply_turn_id=turn)
    try:
        frames = [f async for f in _stream_langgraph_events(graph, {"messages": []}, config, **params)]
        if surface == "decision":
            stamp_hitl_part_state("sess-1", turn, state="denied", thread_id=tid, payload=card)
        if surface == "resume":
            frames = [f async for f in _stream_langgraph_events(graph, Command(resume=True), config, **params)]
    finally:
        mark_thread_unpaused(tid)
    parts = _assistant_rows(store)[0]["parts"]
    if surface in ("start", "resume"):
        tool, = [p for p in parts if p["type"] == "tool"]
        wire, = [f for f in frames if "event: tool_call" in f]
        assert "abc123" not in wire + str(tool) and "****" in wire
    else:
        row = gate_for(tid)
        assert "abc123" in args["code"] and row.args_digest == arguments_digest(json.dumps(args))
        saved = next(p["payload"] for p in parts if p["type"] == "hitl")
        assert saved["tools"][1:] == [patch, long]
        live, = [json.loads(f.split("data: ", 1)[1]) for f in frames if "event: approval_required" in f]
        journal = get_turn_broker().resume(tid, 0)[0]
        replay, = [f["data"] for f in journal if f["type"] == "approval_required"]
        for key in ("args", "tools", "items"):
            assert saved[key] == live[key] == replay[key] == row.payload()[key]
        assert "abc123" not in str((saved, frames, journal))


def _assistant_rows(store):
    return [m for m in store.session.messages if m.get("role") == "assistant"]


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize(("words", "answer"), [
    ("Checking the folder.", "Your note is ready."),
    ("أفحص المجلد الآن.", "الملاحظة جاهزة."),
])
async def test_resume_drains_the_last_batch_before_closing(store, split, words, answer):
    """The graph can finish while delivery is yielding the first tool result."""
    import json

    from kazma_core.llm_stream import emit_token_delta, emit_tool_activity

    tid = "thread-batch"
    release = asyncio.Event()

    class Graph(_Graph):
        async def ainvoke(self, *args, **kwargs):
            self.producer = asyncio.current_task()
            for tool in ("file_write", "file_list"):
                if tool == "file_list":
                    if split:
                        await asyncio.wait_for(release.wait(), 5)
                    emit_token_delta(words, thread_id=tid)
                emit_tool_activity("start", tool, call_id=tool, inputs={"path": "x"}, thread_id=tid)
                emit_tool_activity("end", tool, call_id=tool, result="ok", thread_id=tid)
            emit_token_delta(answer, thread_id=tid)
            result = await super().ainvoke(*args, **kwargs)
            self.snap.values["messages"][-1]["content"] = answer
            return result

    graph = Graph()
    config = {"configurable": {"thread_id": tid, "checkpoint_ns": ""}}
    params = dict(thread_id=tid, session_id="sess-1", reply_turn_id=reply_sink.open_reply_turn(tid))
    frames = []
    try:
        await _drain(_stream_langgraph_events(graph, {"messages": []}, config, **params))
        async for frame in _stream_langgraph_events(graph, Command(resume={"approved": True}), config, **params):
            frames.append(frame)
            if "event: tool_result" in frame and not release.is_set():
                release.set()
                await asyncio.wait_for(asyncio.shield(graph.producer), 5)
    finally:
        mark_thread_unpaused(tid)

    assert release.is_set()

    def data(event):
        return [json.loads(f.split("data: ", 1)[1]) for f in frames if f"event: {event}\n" in f]

    for event in ("tool_call", "tool_result"):
        assert [d["tool_name"] for d in data(event)] == ["file_write", "file_list"]
    assert [d["content"].strip() for d in data("token") if d["content"].strip()] == [words, answer]
    parts = _assistant_rows(store)[0]["parts"]
    assert [p["name"] for p in parts if p["type"] == "tool"] == ["file_write", "file_list"]
    assert [p["text"].strip() for p in parts if p["type"] == "text"] == [NARRATION, words, answer]


def test_pause_then_approve_leaves_one_bubble_holding_the_final_answer(store):
    config = {"configurable": {"thread_id": "thread-1", "checkpoint_ns": ""}}
    graph = _Graph()

    async def _run():
        # ── half 1: the prompt turn, which pauses for approval ──
        prompt_turn = reply_sink.open_reply_turn("thread-1")
        pause_frames: list[str] = []
        async for frame in _stream_langgraph_events(
            graph,
            {"messages": []},
            config,
            thread_id="thread-1",
            session_id="sess-1",
            reply_turn_id=prompt_turn,
        ):
            pause_frames.append(frame)
        assert any("approval_required" in f for f in pause_frames)
        assert not any("event: done" in f for f in pause_frames)
        assert not any("event: turn_complete" in f for f in pause_frames)

        rows = _assistant_rows(store)
        assert len(rows) == 1, f"pause must not duplicate: {rows}"
        assert rows[0]["content"] == NARRATION
        assert not any(p.get("settled") for p in rows[0]["parts"])
        assert rows[0]["open"] is True, "a paused turn stays open for its resume"
        hitl_parts = [
            p for p in (rows[0].get("parts") or [])
            if isinstance(p, dict) and p.get("type") == "hitl"
        ]
        assert hitl_parts and hitl_parts[0].get("state") == "pending"

        # ── half 2: POST /api/approve resumes the SAME turn ──
        # This is what the endpoint now does; before, it passed neither a
        # session nor a turn and wrote nothing at all.
        resume_turn = resolve_reply_turn("thread-1", "sess-1")
        assert resume_turn == prompt_turn, "the resume must continue the turn"

        await _drain(
            _stream_langgraph_events(
                graph,
                Command(resume={"approved": True}),
                config,
                thread_id="thread-1",
                session_id="sess-1",
                reply_turn_id=resume_turn,
            )
        )

    try:
        asyncio.run(_run())
    finally:
        mark_thread_unpaused("thread-1")

    rows = _assistant_rows(store)
    assert len(rows) == 1, f"one question must leave one bubble, got {len(rows)}"
    assert rows[0]["content"] == FINAL.strip(), "the reload must show the FINAL answer"
    assert any(p.get("settled") and p.get("text") == FINAL.strip() for p in rows[0]["parts"])
    assert "open" not in rows[0], "a completed turn must not stay open"
    assert "pending" not in rows[0]


@pytest.mark.parametrize("before", ["", "Checking the folder.", "One file"])
def test_replaced_claim_is_not_saved_as_thoughts(store, before, monkeypatch):
    _run_stream(store, monkeypatch, before=before)
    said = [p["text"] for p in _assistant_rows(store)[0]["parts"] if p["type"] in ("text", "reasoning")]
    assert said == ([before] if before else []) + ["One file remains."]

PARTIAL = "Still working. " * 41
def _run_stream(store, monkeypatch, before="", tool=True, failure="", fallback=False, disconnect=None, task=""):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock
    from kazma_core.agent import turn_budget
    from kazma_ui.sse_chat import _streaming as stream
    closed, closer = asyncio.Event(), stream._persist_detached_reply
    async def finish(*args, **kw):
        await closer(*args, **kw)
        closed.set()
    @asynccontextmanager
    async def budget(*args, **kw):
        yield turn_budget.TurnSegment(expired=failure == "timeout", text="Limit reached.")
    monkeypatch.setattr(stream, "_persist_detached_reply", finish)
    monkeypatch.setattr(turn_budget, "turn_segment_budget", budget)
    if fallback:
        monkeypatch.setattr(stream.DurablePresentation, "commit", AsyncMock(return_value=False))
    class Corrected(_Graph):
        async def aget_state(self, config):
            await asyncio.sleep(0.05)
            return self.snap
        async def astream_events(self, state, *args, **kwargs):
            final = task or ("Limit reached." if failure else "One file remains.") if disconnect is None else disconnect
            self.snap = _Snap(final, False)
            self.snap.values.update(workspace_root=state.get("workspace_root", ""), turn_failed=bool(failure))
            if task:
                from kazma_core.agent.graph_respond import _say_task
                led = SimpleNamespace(task_state="stopped", stop_reason="no_progress", steps=[], spend={})
                await _say_task(led, self.snap.values["messages"], task)
            if before:
                yield {"event": "on_chat_model_stream", "name": "llm", "data": {"chunk": {"content": before}}}
            if tool:
                yield {"event": "on_tool_start", "name": "file_list", "run_id": "a", "data": {}}
                yield {"event": "on_tool_end", "name": "file_list", "run_id": "a", "data": {"output": "ok"}}
            yield {"event": "on_chat_model_stream", "name": "llm", "data": {"chunk": {"content": task or (PARTIAL if failure else "All finished.\n\nI checked everything.")}}}
            if failure in ("stop", "error"):
                self.snap = _Snap("", False)
                if failure == "error":
                    raise RuntimeError("Stream broke")
                from kazma_ui.active_turns import cancel_turn
                assert cancel_turn("thread-1") is not None
                await asyncio.sleep(0)
    if failure == "stop":
        monkeypatch.setattr("kazma_ui.turn_runtime.astream_events", Corrected.astream_events)
    async def run():
        events = _stream_langgraph_events(Corrected(), {"messages": []}, {"configurable": {"thread_id": "thread-1"}},
                                          thread_id="thread-1", session_id="sess-1", reply_turn_id=reply_sink.open_reply_turn("thread-1"))
        frames = []
        async for frame in events:
            frames.append(frame)
            if disconnect is not None and "event: token" in frame:
                await events.aclose()
                break
        await asyncio.wait_for(closed.wait(), 5)
        return frames
    return asyncio.run(run())

@pytest.mark.parametrize("answer", ["It is **Tuesday**.", "اليوم **الثلاثاء**."])
def test_task_summary_keeps_answer(store, monkeypatch, answer):
    frames = _run_stream(store, monkeypatch, task=answer)
    row = _assistant_rows(store)[0]
    assert [p["text"] for p in row["parts"] if p["type"] == "text"] == [answer, row["content"]]
    assert row["parts"][-1].get("notice") and any("event: done" in f for f in frames)

@pytest.mark.parametrize("tool", [True, False])
@pytest.mark.parametrize("failure", ["timeout", "provider"])
def test_cut_keeps_words(store, monkeypatch, tool, failure):
    frames = _run_stream(store, monkeypatch, tool=tool, failure=failure)
    parts = _assistant_rows(store)[0]["parts"]
    assert [p["text"] for p in parts if p["type"] == "text"] == [PARTIAL.strip(), "Limit reached."]
    assert not any(p.get("settled") or p["type"] == "reasoning" for p in parts) and any('"notice"' in f for f in frames if "event: done" in f)

@pytest.mark.parametrize("failure", ["stop", "error"])
def test_unfinished_stream(store, monkeypatch, failure):
    _run_stream(store, monkeypatch, failure=failure, before="Checking the folder.")
    words = [p["text"] for p in _assistant_rows(store)[0]["parts"] if p["type"] == "text" and not p.get("settled")]
    assert words[:2] == ["Checking the folder.", PARTIAL.strip()] and len(words) == (3 if failure == "error" else 2)

@pytest.mark.parametrize("closer", [None, "One file remains."])
@pytest.mark.parametrize("added", ["[KAZMA STEER] More", "[KAZMA STEER!] More", "[KAZMA_TASK_CHECK] Go on", "More"])
def test_answer_before_an_added_message(store, monkeypatch, added, closer):
    def snap(text, paused, make=_Snap):
        made = make(text, paused)
        made.values["messages"][1:1] = [{"role": "assistant", "content": "It is Tuesday."}, {"role": "user", "content": added}]
        return made
    monkeypatch.setitem(globals(), "_Snap", snap)
    _run_stream(store, monkeypatch, before="It is Tuesday.", tool=False, disconnect=closer)
    first = "It is Tuesday.\n\n" if "STEER" in added else ""
    assert [p["text"] for p in _assistant_rows(store)[0]["parts"]] == [first + "One file remains."]

@pytest.mark.parametrize("words", ["", "Let me look."])
def test_a_tool_closes_the_answer_before_an_added_message(words):
    from kazma_ui.sse_chat._helpers import _this_turn_assistant_text as said
    rows = [{"role": "user", "content": "Q"}, {"role": "assistant", "content": "A"}, {"role": "user", "content": "[KAZMA STEER] More"}]
    call, last = {"role": "assistant", "content": words, "tool_calls": [{"id": "a"}]}, {"role": "assistant", "content": "B"}
    assert said([*rows, last]) == "A\n\nB" and said([*rows, call, {"role": "tool", "content": "ok"}, last]) == "B"

def test_missing_checkpoint_keeps_fallback(store, monkeypatch):
    _run_stream(store, monkeypatch, fallback=True)
    assert any(p["type"] == "reasoning" for p in _assistant_rows(store)[0]["parts"])

@pytest.mark.parametrize("answer", ["", "Corrected."])
def test_closer_alone(store, answer, monkeypatch):
    assert "event: token" in _run_stream(store, monkeypatch, tool=False, disconnect=answer)[-1]
    assert [p["text"] for p in _assistant_rows(store)[0]["parts"]] == [answer or "All finished.\n\nI checked everything."]


def test_resume_without_a_session_is_loud_not_silent(store):
    """A resume that cannot persist must not look like a success.

    The endpoint logs a warning when it cannot resolve a session; the sink
    refuses the write rather than inventing a row.
    """
    from kazma_ui.reply_sink import upsert_reply

    assert upsert_reply("", "turn-1", "text") is False
    assert _assistant_rows(store) == []


def test_paused_turn_row_stays_open_for_a_restarted_process(store):
    """The pause marker must survive every writer in the turn.

    The streamer keeps the row open when it detects the interrupt, but the
    caller's final stamp (activity/usage/model) runs afterwards — if that
    write closes the row, a server restart during the approval pause leaves
    the resume with nothing to adopt, and the answer lands in a second
    bubble. Both writers must agree the turn is still open.
    """
    config = {"configurable": {"thread_id": "thread-1", "checkpoint_ns": ""}}
    graph = _Graph()  # pauses on the first run

    async def _run():
        turn = reply_sink.open_reply_turn("thread-1")
        await _drain(
            _stream_langgraph_events(
                graph,
                {"messages": []},
                config,
                thread_id="thread-1",
                session_id="sess-1",
                reply_turn_id=turn,
            )
        )
        # Caller's post-stream stamp, as _event_generator performs it for an
        # interrupted turn.
        reply_sink.upsert_reply(
            "sess-1", turn, NARRATION, open_turn=True, model="deepseek-v4-flash"
        )

    try:
        asyncio.run(_run())
    finally:
        mark_thread_unpaused("thread-1")

    row = _assistant_rows(store)[-1]
    assert row["open"] is True

    # Process restart: in-memory identity is gone, the row carries it.
    reply_sink.reset_reply_turns()
    assert reply_sink.resolve_reply_turn("thread-1", "sess-1") == row["turn_id"]
