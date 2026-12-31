"""What the person hears after the checkpoint changed but a store refused a write."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from kazma_core import time_travel
from kazma_ui import delivery, thread_ownership
from kazma_ui.i18n import t
from kazma_ui.replay_routes import create_replay_router
from kazma_ui.session_manager import ChatSession, get_session_manager
from tests import _tt_graph as tt

logger = logging.getLogger(__name__)


@pytest.fixture()
def chat(tmp_path, monkeypatch):
    rec = time_travel.SnapshotRecorder(db_path=str(tmp_path / "steps.db"))
    time_travel.set_process_recorder(rec)
    graph = tt.build_graph(rec, [], InMemorySaver())
    thread = f"gw-discord-{uuid.uuid4().hex[:8]}"
    store = get_session_manager()
    broker = SimpleNamespace(emit=AsyncMock())
    monkeypatch.setattr(delivery, "get_turn_broker", lambda: broker)
    monkeypatch.setattr(thread_ownership, "require_thread_owned", AsyncMock(return_value=None))
    app = FastAPI()
    app.include_router(create_replay_router(recorder=rec, graph=graph))
    try:
        tt.run(tt.run_turn(graph, thread, "tea"))
        tt.run(tt.run_turn(graph, thread, "coffee"))
        step = rec.list_snapshots(thread)[0].id
        rows = [{"role": "user", "content": s} for s in ("tea", "coffee")]
        store.put(ChatSession(session_id=thread, thread_id=thread, title="Drinks", messages=rows))
        yield SimpleNamespace(graph=graph, rec=rec, store=store, thread=thread, step=step, broker=broker,
                              client=TestClient(app), body={"thread_id": thread, "snapshot_id": step})
    finally:
        time_travel.set_process_recorder(None)
        rec.close()


def _fail(*args, **kwargs):
    raise OSError("fixture store refused the write")


def _app(chat, monkeypatch, command):
    from kazma_core.sessions import directory
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.agent_handler.store import _InMemoryStore
    from kazma_gateway.gateway import IncomingMessage

    monkeypatch.setattr(directory, "find_mouth_thread", lambda *a, **k: chat.thread)
    manager = SimpleNamespace(send=AsyncMock(), adapters=[])
    handler = create_graph_handler(graph=chat.graph, manager=manager, store=_InMemoryStore())
    text = command if command == "/abort" else command + " " + chat.step[:8]
    tt.run(handler(IncomingMessage("discord", "discord:4242", text,
                                   context_metadata={"channel_id": "c1", "user_id": "4242"})))
    return manager.send.await_args.args[0].text


def _terminal(chat, monkeypatch, command, out, lang):
    from kazma_tui import i18n
    from kazma_tui.chat import ChatPanel
    from kazma_tui.client import TerminalClient

    client = TerminalClient()
    client.http = httpx.AsyncClient(base_url="http://test", transport=httpx.MockTransport(lambda asked: httpx.Response(
        200 if out["ok"] or asked.method == "GET" else 503, json={**out, "snapshots": [{"id": chat.step}]})))
    monkeypatch.setattr(i18n, "language", lambda: lang)
    panel = ChatPanel()
    panel._thread_id = panel._session_id = chat.thread
    panel.write = Mock()
    panel._api = client.json
    panel._load_season_messages = AsyncMock(return_value=2)
    panel._replay_season_log = Mock()
    run = panel._cmd_replay if command == "/replay" else panel._cmd_fork
    tt.run(run(command + " " + chat.step[:8]))
    assert panel._thread_id == chat.thread
    return panel.write.call_args.args[1]


UNKNOWN = "replay.transcript_kept"
CUT = "replay.transcript_failed"
STEPS = "replay.steps_failed"


def _web_abort(chat, path="/api/chat/abort"):
    from kazma_ui.sse_chat import create_sse_chat_router

    app = FastAPI()
    app.include_router(create_sse_chat_router(graph=chat.graph, checkpointer=chat.graph.checkpointer))
    return TestClient(app).post(path, json={"session_id": chat.thread}).json()


@pytest.mark.parametrize("key", ["replay.memory_failed", "replay.memory_pending"])
@pytest.mark.parametrize("surface", ["web_restore", "app_restore", "web_abort", "app_abort", "cancel"])
def test_memory_notice(chat, monkeypatch, key, surface):
    from kazma_core import time_travel_audit
    from kazma_ui import runs_chat_turn

    rewind = Mock(return_value={"ok": False, "pending": True})
    if key == "replay.memory_failed":
        rewind.side_effect = sqlite3.OperationalError("journal unavailable")
    monkeypatch.setattr("kazma_core.memory.forget._forget_rewound_turns", rewind)
    restore = surface.endswith("restore")
    if not restore:
        tt.run(tt.run_turn(chat.graph, chat.thread, "read:tea"))
        assert tt.run(chat.graph.aget_state(tt.config(chat.thread))).next
    if surface.startswith("app"):
        answer = _app(chat, monkeypatch, "/replay" if restore else "/abort")
        assert ("Restored this chat" if restore else "Task aborted") in answer
        assert "from what Kazma remembered of them" not in answer, answer
        for lang in ("en", "ar"):
            assert t(key, lang) in answer, answer
    elif surface == "web_restore":
        out = chat.client.post("/api/replay/restore", json=chat.body).json()
        assert out["ok"] and out["restore_notices"] == [key]
        for lang in ("en", "ar"):
            assert t(key, lang) in _terminal(chat, monkeypatch, "/replay", out, lang)
    elif surface == "web_abort":
        out = _web_abort(chat)
        assert out["ok"] and out.get("memory_notice") == key, out
    else:
        monkeypatch.setattr(runs_chat_turn, "_graph", lambda: chat.graph)
        result = tt.run(runs_chat_turn.ADAPTER.act(chat.thread, "cancel", actor="test"))
        assert result.ok and t(key, "en") in result.message, result
    rewind.assert_called_once()
    assert t(key, "ar") != t(key, "en") != key
    if restore:
        row = time_travel_audit._recent_audit_rows(chat.thread)[0]
        assert row["outcome"] == "ok" and row["detail"]["memory_notice"] == key
        state = tt.run(chat.graph.aget_state(tt.config(chat.thread)))
        assert key not in str(state.values) and "memory_notice" not in state.values


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_terminal_abort_warnings(monkeypatch, lang):
    from kazma_tui import i18n
    from kazma_tui.chat import ChatPanel

    monkeypatch.setattr(i18n, "language", lambda: lang)
    panel = ChatPanel()
    panel._turn = SimpleNamespace(session="chat")
    for fields, key in [({"warning": "The stop could not be written into the chat's history."}, "chat.abort_marker_failed"),
                        ({"memory_notice": "replay.memory_pending"}, "replay.memory_pending")]:
        panel.write = Mock()
        panel._api = AsyncMock(return_value={"ok": True, "cancelled": True, **fields})
        tt.run(panel._stop_turn(panel._turn))
        assert t(key, lang) in panel.write.call_args.args[1]


@pytest.mark.parametrize("answer", [None, {"ok": True, "turns": 1}, {"ok": False, "error": "chat required"}])
def test_ordinary_abort_replies(chat, monkeypatch, answer):
    rewind = Mock(return_value=answer)
    monkeypatch.setattr("kazma_core.memory.forget._forget_rewound_turns", rewind)
    if answer:
        tt.run(tt.run_turn(chat.graph, chat.thread, "read:tea"))
    assert _web_abort(chat) == {"ok": True, "cancelled": False}
    if answer:
        tt.run(tt.run_turn(chat.graph, chat.thread, "read:coffee"))
    assert _app(chat, monkeypatch, "/abort") == "⛔ Task aborted — I won't continue it unless you ask me to redo it."
    assert rewind.call_count == (2 if answer else 0)


@pytest.mark.parametrize("step,written", [("kazma_ui.turn_abort._write_abandoned", False),
                                          ("kazma_core.agent.task_ledger.scrub_ledger_for_forget", True)])
def test_an_abort_blames_the_history_only_when_it_was_not_written(chat, monkeypatch, step, written):
    monkeypatch.setattr(step, Mock(side_effect=OSError("away")))
    answer = _web_abort(chat)
    assert answer["ok"] is written
    assert answer.get("warning") == (None if written else t("chat.abort_marker_failed", "en"))


def test_stop_keeps_memory(chat, monkeypatch):
    rewind = Mock()
    monkeypatch.setattr("kazma_core.memory.forget._forget_rewound_turns", rewind)
    tt.run(tt.run_turn(chat.graph, chat.thread, "read:tea"))
    assert _web_abort(chat, "/api/chat/stop") == {"cancelled": False}
    rewind.assert_not_called()


def test_memory_notice_is_only_for_a_rewind(chat, monkeypatch):
    rewind = Mock(return_value={"ok": False, "pending": True})
    monkeypatch.setattr("kazma_core.memory.forget._forget_rewound_turns", rewind)
    fork = chat.client.post("/api/replay/fork", json=chat.body).json()
    assert fork["ok"] and "restore_notices" not in fork and "memory_notice" not in fork
    rewind.return_value = {"ok": False, "error": "chat required"}
    assert chat.client.post("/api/replay/restore", json=chat.body).json()["restore_notices"] == []


def _break_stores(chat, monkeypatch, notices):
    if UNKNOWN in notices:
        with chat.store.transact(chat.thread) as row:
            row.messages[0]["content"] = "unrelated question"
    if CUT in notices:
        monkeypatch.setattr(chat.store, "transact", _fail)
    if STEPS in notices:
        monkeypatch.setattr(chat.rec._get_store(), "delete_after", _fail)


def test_both_writes_failed(chat, monkeypatch):
    _break_stores(chat, monkeypatch, [CUT, STEPS])
    out = chat.client.post("/api/replay/restore", json=chat.body).json()
    assert out["ok"] and out["transcript_kept"]
    assert out["later_steps_removed"] == out["transcript_rows_removed"] == -1
    assert out["restore_notices"] == ["replay.transcript_failed", "replay.steps_failed"]


@pytest.mark.parametrize("notices", [[], [UNKNOWN], [CUT], [STEPS], [CUT, STEPS], [UNKNOWN, STEPS]])
@pytest.mark.parametrize("surface", ["web", "app"])
def test_restore_says_only_what_remains(chat, monkeypatch, notices, surface):
    _break_stores(chat, monkeypatch, notices)
    if surface == "web":
        out = chat.client.post("/api/replay/restore", json=chat.body).json()
        assert out["ok"] and out["restore_notices"] == notices
        assert out["transcript_kept"] == (UNKNOWN in notices or CUT in notices)
        assert out["transcript_rows_removed"] == (-1 if CUT in notices else 0 if UNKNOWN in notices else 1)
        assert out["later_steps_removed"] == (-1 if STEPS in notices else 1)
    else:
        answer = _app(chat, monkeypatch, "/replay")
        assert "Restored this chat to step" in answer
        assert ("from its saved steps" in answer) == (not notices)
    frame = chat.broker.emit.await_args.args[1]
    assert frame["type"] == "thread_rewound" and frame["data"]["snapshot_id"] == chat.step
    assert len(chat.rec.list_snapshots(chat.thread)) == (2 if STEPS in notices else 1)
    assert len(chat.store.get(chat.thread).messages) == (2 if CUT in notices or UNKNOWN in notices else 1)
    state = tt.run(chat.graph.aget_state(tt.config(chat.thread)))
    assert [m["content"] for m in state.values["messages"] if m["role"] == "user"] == ["tea"]
    for lang in ("en", "ar"):
        if surface == "web":
            answer = _terminal(chat, monkeypatch, "/replay", out, lang)
        for key in (UNKNOWN, CUT, STEPS):
            assert t(key, lang) != key
            assert (t(key, lang) in answer) == (key in notices), answer


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("surface", ["web", "app"])
def test_fork_save_failure(chat, monkeypatch, cached, surface):
    attempted = []
    original = chat.store.put

    def save(row):
        if row.thread_id == chat.thread:
            return original(row)
        attempted.append(row.thread_id)
        if cached:
            return original(row)
        raise OSError("no chat row")

    monkeypatch.setattr(chat.store, "put", save)
    if cached:
        monkeypatch.setattr(chat.store, "_write_durably", _fail)
    if surface == "web":
        reply = chat.client.post("/api/replay/fork", json=chat.body)
        out = reply.json()
        assert reply.status_code == (200 if cached else 503) and out["ok"] == cached and out["chat_saved"] is False
    else:
        answer = _app(chat, monkeypatch, "/fork")
        assert ("Forked step" in answer) == cached and "Web UI sidebar" not in answer
        assert (attempted[0] in answer) == cached
    new_id, = attempted
    assert chat.store.held(new_id) is None
    assert (chat.store.get(new_id) is not None) == cached
    assert (new_id in {row.session_id for row in chat.store.list_all()}) == cached
    if surface == "web":
        from kazma_ui.sse_chat import create_sse_chat_router

        app = FastAPI()
        app.include_router(create_sse_chat_router(graph=chat.graph, checkpointer=chat.graph.checkpointer))
        rows = TestClient(app).get(f"/api/chat/sessions/{new_id}/messages").json()
        assert [row["content"] for row in rows] == (["tea", "Answer to tea"] if cached else [])
    assert bool(tt.run(chat.graph.aget_state(tt.config(new_id))).values) == cached
    assert len(tt.run(chat.graph.aget_state(tt.config(chat.thread))).values["messages"]) == 4
    for lang in ("en", "ar"):
        if surface == "web":
            answer = _terminal(chat, monkeypatch, "/fork", out, lang)
        key = "replay.fork_temporary" if cached else "replay.fork_unsaved"
        assert t(key, lang) != key
        assert (new_id if surface == "web" and cached else t(key, lang)) in answer


def test_messages_not_removed_for_good_come_back(chat, monkeypatch):
    """Refused after the cut, the web page hides the later messages until a restart: the store holds them."""
    with monkeypatch.context() as broken:
        broken.setattr(chat.store, "_write_durably", _fail)
        assert chat.client.post("/api/replay/restore", json=chat.body).json()["restore_notices"] == [CUT]
    assert [len(read(chat.thread).messages) for read in (chat.store.get, chat.store.held)] == [1, 2]
    assert "you still see" not in t(CUT, "en") and "after Kazma restarts" in t(CUT, "en")
    assert chat.client.post("/api/replay/restore", json=chat.body).json()["restore_notices"] == []
    assert len(chat.store.held(chat.thread).messages) == 1


def test_fork_leaves_the_checkpoint_when_the_chat_store_cannot_confirm_absence(chat, monkeypatch):
    save = Mock(side_effect=_fail)
    monkeypatch.setattr(chat.store, "put", save)
    monkeypatch.setattr(chat.store, "held", _fail)
    out = chat.client.post("/api/replay/fork", json=chat.body).json()
    assert not out["ok"] and "session_id" not in out
    new_id = save.call_args.args[0].thread_id
    assert tt.run(chat.graph.aget_state(tt.config(new_id))).values


def test_ordinary_app_replies_are_unchanged(chat, monkeypatch):
    step = chat.step[:8]
    assert _app(chat, monkeypatch, "/replay") == (
        f"🕰️ *Restored this chat to step `{step}` (turn 1).*\n\n"
        "The later turns were taken back: from this chat, from what Kazma remembered of "
        "them, and from its saved steps. Files written, commands run and messages sent "
        "are not undone.\n\nYour next message continues from here."
    )
    reply = _app(chat, monkeypatch, "/fork")
    new_id = next(m.session_id for m in chat.store.list_all() if m.title == "Fork of Drinks (turn 1)")
    assert reply == (
        f"🌿 *Forked step `{step}` into a new chat.*\n\n  New thread: `{new_id}`\n"
        "  Title: Fork of Drinks (turn 1)\n\nThe original chat is unchanged. The fork is in the Web UI sidebar."
    )


def test_a_screen_reader_hears_the_notices():
    """The region is there before the first notice is put into it."""
    page = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/templates/components/toast.html"
    region = page.read_text(encoding="utf-8").split('<div class="toast-container"', 1)[1].split(">", 1)[0]
    assert 'aria-live="polite"' in region


@pytest.mark.parametrize("command", ["/replay", "/fork"])
def test_web_chat_links_to_the_page_that_performs_the_action(chat, command):
    from kazma_ui.sse_chat._time_travel import time_travel_reply

    for lang in ("en", "ar"):
        answer = time_travel_reply(f"{command} {chat.step}", chat.thread, chat.rec, lang)
        assert f"/replay?thread={chat.thread}" in answer
        assert t("replay.chat_page_note", lang, command=command[1:]) in answer
        assert len(chat.rec.list_snapshots(chat.thread)) == 2
