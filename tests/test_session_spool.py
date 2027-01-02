"""A reply the database refused must survive a restart.

2026-09-24: a NUL character in one tool result made Postgres refuse every
save of one chat. The reply lived only in the process's memory, and the
restart that picked up the fix discarded a finished 2,882-char answer. The
NUL is fixed separately; these tests are about the CLASS -- whatever makes
the primary store refuse a save, the reply is kept in the local spool,
served on every load, and written to the primary once it accepts it.

"Restart" here is a new SessionManager on the same files, which is exactly
what a new process does. The primary store is whatever the test run
selects (SQLite by default; Postgres in the CI Postgres job).
"""

from __future__ import annotations

import errno
import json
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from contextvars import copy_context
from collections.abc import Iterator
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_ui import session_manager
from kazma_ui.session_manager import ChatSession, SessionManager
from kazma_ui.session_spool import SessionSpool, merge_spooled, spool_path_for

from tests._as_request import as_owner

# Verified against a real Postgres; the CI Postgres job runs every test
# carrying this marker (scripts/postgres_suite.py).
pytestmark = pytest.mark.postgres


@pytest.fixture(autouse=True)
def _the_owners_request() -> Iterator[None]:
    """Each test is the owner's chat, saved and read as the chat page does: in
    the owner's space, as the tenant middleware binds it (S4-01 step 5)."""
    with as_owner():
        yield

ANSWER = "the finished answer the user must not lose"


def _refuse(monkeypatch):
    def boom(self, session):
        raise RuntimeError("database refused the write")

    monkeypatch.setattr(SessionManager, "_upsert_db", boom)


def _accept(monkeypatch):
    monkeypatch.undo()


@pytest.fixture
def alerts(monkeypatch):
    seen: list[str] = []
    import kazma_core.observability.ops_alerts as ops

    monkeypatch.setattr(ops, "alert", lambda key, *a, **k: seen.append(key))
    return seen


def _primary_text(sm: SessionManager, sid: str) -> str:
    """What the PRIMARY store holds, read raw (no spool overlay)."""
    if sm._pg:
        from kazma_core.db.pg_helpers import get_pool

        row = get_pool().execute_one(
            "SELECT messages::text AS m FROM kazma_chat_sessions "
            "WHERE tenant_id = %s AND session_id = %s",
            ("default", sid),
        )
        return row["m"] if row else ""
    conn = sqlite3.connect(sm.db_path)
    try:
        row = conn.execute(
            "SELECT messages FROM sessions WHERE tenant_id = ? AND session_id = ?",
            ("default", sid),
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else ""


def _texts(sess) -> str:
    return " | ".join(str(m.get("content") or "") for m in (sess.messages if sess else []))


def _new(db) -> SessionManager:
    return SessionManager(db_path=str(db))


@pytest.mark.parametrize("kind,lang", [("new", "en"), ("existing", "ar"), ("voice", "en")])
@pytest.mark.asyncio
async def test_disk_full_send(tmp_path, monkeypatch, alerts, kind, lang):
    from kazma_ui import i18n, reply_sink, session_manager, sse_chat, voice_turn

    new = kind == "new"
    sm = _new(tmp_path / "chat_sessions.db")
    sid = f"spool-{uuid.uuid4().hex}"
    monkeypatch.setattr(session_manager, "_session_manager", sm)
    monkeypatch.setitem(sse_chat._module_graph_holder, "getter", None)
    monkeypatch.setattr(reply_sink, "open_reply_turn", opened := Mock())
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    routes = sse_chat.create_sse_chat_router().routes
    send = next(r.endpoint for r in routes if r.path == "/api/chat/stream")
    request = AsyncMock()
    request.body.return_value = json.dumps({"session_id": sid, "message": "question"})
    full = OSError(errno.ENOSPC, "private", "Z:/private/db")
    try:
        if not new:
            sm.get_or_create(sid, thread_id=sid)
        with monkeypatch.context() as failures:
            failures.setattr(sm, "_upsert_db", Mock(side_effect=full if new else RuntimeError()))
            failures.setattr(sm._spool, "save", Mock(side_effect=OSError("offline") if new else full))
            if kind == "voice":
                opened.side_effect = AssertionError("voice proceeded after a failed save")
                result = await voice_turn.run_voice_user_turn(
                    graph=object(), session=sm.get(sid), session_id=sid, thread_id=sid, user_text="question")
                assert result.error == i18n.t("chat.disk_full", lang)
                assert "question" not in _texts(sm.get(sid))
                return
            response = await send(request)
        assert response.status_code == 507
        data = json.loads(response.body)
        assert data["code"] == "disk_full" and "private" not in str(data)
        assert data["message"] == i18n.t("chat.disk_full", lang)
        assert ("was not saved" if lang == "en" else "لم تُحفظ") in data["message"]
        opened.assert_not_called()
        assert "question" not in _texts(sm.get(sid))
        # Retry with space in the spool alone. One durable copy, no warning to the sender.
        monkeypatch.setattr(sm, "_upsert_db", Mock(side_effect=full))
        assert (await send(request)).status_code == 200
        assert len(sm._spool.get("default", sid)["messages"]) == 1
        opened.assert_called_once()
    finally:
        sm.close()


@pytest.mark.parametrize("text,lang", [("hello", "en"), ("مرحبا", "ar")])
@pytest.mark.asyncio
async def test_disk_full_before_chat_app_turn(monkeypatch, text, lang):
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.gateway import IncomingMessage
    from kazma_ui.i18n import t

    monkeypatch.setattr("kazma_core.tools.send_message._message_backends", {})
    monkeypatch.setattr("kazma_ui.hitl_timeout.register_chat_app_resumer", Mock())
    monkeypatch.setattr("kazma_ui.turn_resume.register_chat_app_continuer", Mock())
    manager, store = Mock(adapters=[], send=AsyncMock(return_value=True)), AsyncMock()
    store.update.side_effect = store.put.side_effect = sqlite3.OperationalError("database or disk is full")
    handler = create_graph_handler(manager=manager, store=store)
    await handler(IncomingMessage("telegram", "telegram:123", text, context_metadata={"chat_id": 456}))
    manager.send.assert_awaited_once()
    answer = manager.send.await_args.args[0]
    assert answer.target_id == "telegram:456" and answer.text == t("chat.disk_full", lang)


def test_a_refused_save_survives_a_restart_and_heals(tmp_path, monkeypatch, alerts):
    db = tmp_path / "chat_sessions.db"
    sid = f"spool-{uuid.uuid4().hex[:8]}"

    sm = _new(db)
    with _Create(sm, sid) as sess:
        sess.messages.append({"role": "user", "content": "draft the posts", "ts": "t0"})

    _refuse(monkeypatch)
    with sm.transact(sid) as sess:  # must not raise: the spool took it
        sess.messages.append({"role": "assistant", "content": ANSWER, "turn_id": "t1"})
    assert "session.persist_spooled" in alerts
    assert ANSWER not in _primary_text(sm, sid)
    sm.close()

    # Restart while the database still refuses: the reply is still there.
    sm2 = _new(db)
    assert ANSWER in _texts(sm2.get(sid))
    sm2.close()

    # The database accepts writes again: the boot drain writes it through.
    _accept(monkeypatch)
    sm3 = _new(db)
    assert ANSWER in _primary_text(sm3, sid)
    assert sm3._spool is not None and sm3._spool.keys() == set()
    sm3.close()


class _Create:
    """``get_or_create`` + ``put`` as a context, so the first write is a save."""

    def __init__(self, sm: SessionManager, sid: str) -> None:
        self.sm, self.sid = sm, sid

    def __enter__(self):
        self.sess = self.sm.get_or_create(self.sid)
        return self.sess

    def __exit__(self, *exc):
        self.sm.put(self.sess)
        return False


def test_refresh_from_the_database_keeps_a_spooled_reply(tmp_path, monkeypatch, alerts):
    """The Web UI refreshes gateway sessions from the DB; that used to drop it."""
    sid = f"gw-telegram-{uuid.uuid4().hex[:8]}"
    sm = _new(tmp_path / "chat_sessions.db")
    with _Create(sm, sid) as sess:
        sess.messages.append({"role": "user", "content": "q", "ts": "t0"})
    _refuse(monkeypatch)
    with sm.transact(sid) as sess:
        sess.messages.append({"role": "assistant", "content": ANSWER, "turn_id": "t1"})
    sm._refresh_from_db(sid)
    assert ANSWER in _texts(sm.get(sid))
    sm.close()


def test_the_next_accepted_save_clears_the_spool(tmp_path, monkeypatch, alerts):
    sid = f"spool-{uuid.uuid4().hex[:8]}"
    sm = _new(tmp_path / "chat_sessions.db")
    with _Create(sm, sid) as sess:
        sess.messages.append({"role": "user", "content": "q", "ts": "t0"})
    _refuse(monkeypatch)
    with sm.transact(sid) as sess:
        sess.messages.append({"role": "assistant", "content": ANSWER, "turn_id": "t1"})
    assert sm._spool.keys()
    _accept(monkeypatch)
    with sm.transact(sid) as sess:
        sess.messages.append({"role": "user", "content": "next", "ts": "t2"})
    assert sm._spool.keys() == set()
    assert ANSWER in _primary_text(sm, sid)
    sm.close()


def test_a_chat_whose_every_save_was_refused_is_still_listed(tmp_path, monkeypatch, alerts):
    db = tmp_path / "chat_sessions.db"
    sid = f"spool-{uuid.uuid4().hex[:8]}"
    sm = _new(db)
    _refuse(monkeypatch)
    with _Create(sm, sid) as sess:
        sess.thread_id = f"thread-{sid}"
        sess.messages.append({"role": "user", "content": "q", "ts": "t0"})
        sess.messages.append({"role": "assistant", "content": ANSWER, "turn_id": "t1"})
    sm.close()

    sm2 = _new(db)
    assert sid in {s.session_id for s in sm2.list_all(prune_empty=False)}
    sm2._sessions.clear()  # force the database path of the thread lookup
    assert ANSWER in _texts(sm2.get_by_thread_id(f"thread-{sid}"))
    sm2.close()


def test_deleting_a_chat_also_drops_its_spooled_copy(tmp_path, monkeypatch, alerts):
    db = tmp_path / "chat_sessions.db"
    sid = f"spool-{uuid.uuid4().hex[:8]}"
    sm = _new(db)
    with _Create(sm, sid) as sess:
        sess.messages.append({"role": "user", "content": "q", "ts": "t0"})
    _refuse(monkeypatch)
    with sm.transact(sid) as sess:
        sess.messages.append({"role": "assistant", "content": ANSWER, "turn_id": "t1"})
    _accept(monkeypatch)
    sm.delete(sid)
    sm.close()
    sm2 = _new(db)
    assert sm2.get(sid) is None, "a deleted chat came back from the spool"
    sm2.close()


def test_when_the_spool_also_refuses_the_save_still_fails_loudly(tmp_path, monkeypatch):
    """Both stores refusing must reach the caller, whose alert says NOT saved."""
    sid = f"spool-{uuid.uuid4().hex[:8]}"
    sm = _new(tmp_path / "chat_sessions.db")
    with _Create(sm, sid) as sess:
        sess.messages.append({"role": "user", "content": "q", "ts": "t0"})
    _refuse(monkeypatch)

    def spool_boom(self, *a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(SessionSpool, "save", spool_boom)
    with pytest.raises(RuntimeError, match="database refused"):
        with sm.transact(sid) as sess:
            sess.messages.append({"role": "assistant", "content": ANSWER, "turn_id": "t1"})
    sm.close()


def test_a_genuine_postgres_refusal_is_spooled(tmp_path, monkeypatch, alerts):
    """Today's actual failure, not a patched one: Postgres rejecting a NUL.

    The NUL-stripping encoder is switched off so the database refuses for
    real (UntranslatableCharacter), exactly as it did live.
    """
    import json

    import kazma_core.db.pg_helpers as pg_helpers
    import kazma_core.db.postgres_pool as postgres_pool

    db = tmp_path / "chat_sessions.db"
    sid = f"spool-{uuid.uuid4().hex[:8]}"
    sm = _new(db)
    if not sm._pg:
        sm.close()
        pytest.skip("needs the Postgres backend (CI Postgres job)")
    with _Create(sm, sid) as sess:
        sess.messages.append({"role": "user", "content": "q", "ts": "t0"})

    monkeypatch.setattr(pg_helpers, "json_dumps", lambda v: json.dumps(v))
    monkeypatch.setattr(postgres_pool, "_without_nul", lambda p: p)
    with sm.transact(sid) as sess:
        sess.messages.append(
            {"role": "assistant", "content": ANSWER + chr(0), "turn_id": "t1"}
        )
    assert "session.persist_spooled" in alerts, "Postgres accepted the NUL?"
    assert ANSWER not in _primary_text(sm, sid)
    sm.close()

    monkeypatch.undo()  # the fix is back: the restart heals it
    sm2 = _new(db)
    assert ANSWER in _primary_text(sm2, sid)
    assert sm2._spool.keys() == set()
    sm2.close()


def test_the_spool_sits_next_to_its_database():
    assert spool_path_for(":memory:") == ":memory:"
    assert spool_path_for("/d/chat_sessions.db").replace("\\", "/") == "/d/chat_sessions_spool.db"


def test_a_row_another_writer_added_after_the_spool_is_kept():
    spooled = {
        "updated_at": "2026-09-24T10:01:00+00:00",
        "messages": [
            {"role": "user", "content": "q1", "ts": "2026-09-24T10:00:00+00:00"},
            {"role": "assistant", "content": ANSWER, "turn_id": "t1",
             "ts": "2026-09-24T10:01:00+00:00"},
        ],
    }
    primary = {
        "updated_at": "2026-09-24T10:30:00+00:00",
        "messages": [
            {"role": "user", "content": "q1", "ts": "2026-09-24T10:00:00+00:00"},
            {"role": "user", "content": "q2", "ts": "2026-09-24T10:30:00+00:00"},
        ],
    }
    merged = merge_spooled(primary, spooled)
    assert [m["content"] for m in merged["messages"]] == ["q1", ANSWER, "q2"]
    # ...and when the spool is the newer side, it is the answer as written.
    assert merge_spooled({**primary, "updated_at": "2026-09-24T09:00:00+00:00"}, spooled)[
        "messages"
    ] == spooled["messages"]


@pytest.mark.parametrize("pg", [False, True])
def test_six_chats_in_three_slots(tmp_path, monkeypatch, pg):
    from kazma_core.db import pg_helpers

    db = str(tmp_path / "six.db")
    with closing(SessionManager()) as stand_in:
        # Execute the Postgres statements locally on the same schema.
        def execute(sql, params=None):
            conn = stand_in._conn
            conn.row_factory = sqlite3.Row
            sql = sql.replace("kazma_chat_sessions", "sessions").replace("%s", "?").replace("::jsonb", "")
            with conn:
                return [dict(row) for row in conn.execute(sql, params or ())]

        pool = Mock(execute=execute, execute_one=lambda *a: next(iter(execute(*a)), None))
        monkeypatch.setattr(pg_helpers, "get_pool", lambda: pool)
        monkeypatch.setattr(pg_helpers, "use_postgres", lambda: pg)
        ids = "abcdef"
        with closing(SessionManager(3, db)) as sm:
            assert sm._pg is pg
            for sid in ids:
                sm.put(ChatSession(sid, thread_id="t" + sid, messages=[{"role": "user", "content": sid}]))
            assert len(sm._sessions) == 3
        with closing(SessionManager(3, db)) as sm:
            for lookup in (sm.get, lambda sid: sm.get_by_thread_id("t" + sid)):
                for sid in ids:
                    assert lookup(sid).messages[0]["content"] == sid
                    assert len(sm._sessions) == 3
            assert len(sm.list_all(prune_empty=False)) == len(sm._sessions) == 3


def test_busy_chat_writes(tmp_path, alerts, monkeypatch):
    with closing(SessionManager(1, str(tmp_path / "busy.db"), backend="sqlite")) as sm:
        other = sm.get_or_create("other")
        stale = dict(vars(other), updated_at="2000", title="old", messages=[{"content": "kept"}])
        started = threading.Event()
        sm._conn.set_trace_callback(lambda sql: started.set() if "INSERT INTO sessions" in sql else None)
        with closing(sqlite3.connect(sm.db_path)) as lock, ThreadPoolExecutor(4) as pool:
            lock.execute("BEGIN IMMEDIATE")
            until = time.monotonic() + 8
            save = pool.submit(copy_context().run, sm.put, ChatSession("a", title="first"))
            assert started.wait(3)
            read = pool.submit(copy_context().run, sm.get, "other")
            listing = pool.submit(copy_context().run, sm.list_all, prune_empty=False)
            second = pool.submit(copy_context().run, sm.put, ChatSession("b", title="second"))
            assert not wait([read, listing], timeout=1.5).not_done
            assert read.result() is other and "a" in {s.session_id for s in listing.result()}
            assert not wait([save, second], timeout=0.5).not_done
            assert save.result() is second.result() is None
            assert len(sm._spool.keys()) == 2 and not alerts
            time.sleep(max(0, until - time.monotonic()))
        with sm._conn:
            sm._conn.execute("UPDATE sessions SET title='newer', updated_at='2099' WHERE session_id='other'")
        sm._spool.save(other.tenant_id, other.session_id, stale)
        monkeypatch.setattr(session_manager, "time", Mock(monotonic=lambda: until + 10))
        sm.list_all(prune_empty=False)
        assert not sm._spool.keys() and not alerts
        assert sm.held("other") == other and other.title == "newer" and other.messages == stale["messages"]
        assert (sm.held("a").title, sm.held("b").title) == ("first", "second")


def test_busy_grace_and_other_failures(monkeypatch, alerts):
    clock = Mock()
    monkeypatch.setattr(session_manager, "time", clock)
    with closing(SessionManager(backend="sqlite")) as sm:
        busy = sqlite3.OperationalError("locked")
        busy.sqlite_errorcode = sqlite3.SQLITE_LOCKED | 256
        with monkeypatch.context() as blocked:
            blocked.setattr(sm, "_upsert_db", Mock(side_effect=busy))
            for now in (0, 59, 61):
                clock.monotonic.return_value = now
                sm.put(ChatSession("a"))
                assert len(alerts) == int(now > 60)
        sm.put(ChatSession("b"))
        assert not sm._spool.keys() and sm.held("a")
        monkeypatch.setattr(sm, "_upsert_db", Mock(side_effect=sqlite3.OperationalError("database or disk is full")))
        sm.put(ChatSession("c"))
        assert alerts == ["session.persist_spooled"] * 2


@pytest.mark.parametrize("back", ["before the save", "a full disk", "after it", "after a restart"])
def test_a_chat_that_could_not_be_read_is_never_replaced(tmp_path, alerts, monkeypatch, back):
    """Its row was out of reach when a message arrived: the chat goes on, and
    the save joins both. It was made anew, empty, and that replaced the row."""
    path = str(tmp_path / "away.db")
    first, new = ({"role": "user", "content": text, "ts": f"2027-01-0{i}"} for i, text in enumerate(("kept", "new"), 1))
    with closing(SessionManager(10, path, backend="sqlite")) as sm:
        sm.put(ChatSession("p", messages=[first], thread_id="t-real", title="Mine", total_tokens=7))
    with closing(SessionManager(10, path, backend="sqlite")) as sm:
        sm._sessions.clear()
        sm._conn.set_authorizer(lambda action, table, *_: int(action == sqlite3.SQLITE_READ and table == "sessions"))
        chat = sm.get_or_create("p", durable=False, thread_id="t-new")
        assert not chat.messages and sm.get("p") is chat
        if back == "a full disk":
            sm._conn.set_authorizer(None)
            with pytest.raises(session_manager.ChatDiskFull), monkeypatch.context() as full:
                full.setattr(sm, "_upsert_db", Mock(side_effect=OSError(errno.ENOSPC, "full")))
                full.setattr(sm, "_spool_session", Mock(return_value=False))
                with sm.transact("p", sending=True) as chat:
                    chat.messages.append(new)
            assert chat.unread and not chat.messages
        if back == "before the save":
            sm._conn.set_authorizer(None)
            assert sm.get("p") is chat and chat.messages == [first], "read again as soon as it can be"
        chat.messages.append(new)
        sm.put(chat)
        assert bool(chat.unread) is (back in ("after it", "after a restart")) and chat.messages[-1] is new
        sm._conn.set_authorizer(None)
        if back == "after it":
            sm._next_drain = 0
            sm.list_all(prune_empty=False)
        if back != "after a restart":
            assert not sm._spool.keys()
            held = sm.held("p")
    if back == "after a restart":
        with closing(SessionManager(10, path, backend="sqlite")) as sm:
            held = sm.held("p")
    assert held.messages == [first, new] and not held.unread
    assert (held.thread_id, held.title, held.total_tokens) == ("t-real", "Mine", 7)


def test_a_newer_row_never_takes_what_a_turn_just_added(tmp_path):
    with closing(SessionManager(10, str(tmp_path / "turn.db"), backend="sqlite")) as sm:
        sm.get_or_create("p")
        with sm.transact("p") as chat:
            chat.messages.append({"role": "user", "content": "from the turn"})
            with sm._conn:
                sm._conn.execute("UPDATE sessions SET updated_at='2099', title='newer' WHERE session_id='p'")
            sm._refresh_from_db("p")
        assert [m["content"] for m in sm.held("p").messages] == ["from the turn"]
        with sm._conn:
            sm._conn.execute("UPDATE sessions SET updated_at='2099', title='newer' WHERE session_id='p'")
        sm._refresh_from_db("p")
        assert sm.get("p").title == "newer", "between turns the newer row is shown"


def test_a_deleted_chats_spooled_copy_goes(tmp_path):
    path = str(tmp_path / "gone.db")
    with closing(SessionManager(10, path, backend="sqlite")) as sm:
        chat = sm.get_or_create("p")
        sm.delete("p")
        sm._spool.save("default", "p", dict(vars(chat), title="ghost"))
        sm._next_drain = 0
        sm.list_all(prune_empty=False)
        assert not sm._spool.keys()
    with closing(SessionManager(10, path, backend="sqlite")) as sm:
        assert sm.get("p") is None
