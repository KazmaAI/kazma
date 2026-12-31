"""One memory connection lists a person's chats."""
from __future__ import annotations

import sqlite3

import pytest


def _chats(names: list[str], *, fail: bool = False):
    from kazma_ui.session_manager import ChatSession

    row = {"role": "user", "content": "x", "ts": "2026-01-01T00:00:00+00:00"}
    sessions = [ChatSession(session_id=n, thread_id=n, tenant_id="space-a", title=n, messages=[row]) for n in names]

    class _Manager:
        def list_all(self, **_kwargs):
            if fail:
                raise RuntimeError("stop")
            return sessions

        def chat_deleted(self, *_args, **_kwargs) -> bool:
            return False

    return _Manager()


def _bind():
    from kazma_core.tenant_context import set_current_tenant_id
    return set_current_tenant_id("space-a")


def test_one_connection_lists_every_chat(monkeypatch) -> None:
    from kazma_core.memory import forget
    from kazma_core.tenant_context import reset_current_tenant_id
    from kazma_core.tools import own_chats

    seen: list = []
    real = forget.chat_remembered

    def spy(key: str, *, tenant_id: str, conn=None):
        seen.append(conn)
        return real(key, tenant_id=tenant_id, conn=conn)

    monkeypatch.setattr(forget, "chat_remembered", spy)
    token = _bind()
    try:
        listed = [row["id"] for row in own_chats.list_chats(_chats(["s0", "s1", "s2", "s3"]))]
    finally:
        reset_current_tenant_id(token)
    assert listed == ["s0", "s1", "s2", "s3"]
    assert seen and all(conn is seen[0] and conn is not None for conn in seen)


def test_a_closed_ledger_leaves_every_chat_out(monkeypatch, caplog) -> None:
    from kazma_core.memory import forget
    from kazma_core.tenant_context import reset_current_tenant_id
    from kazma_core.tools import own_chats

    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        raise sqlite3.OperationalError("unread")

    monkeypatch.setattr(forget, "_open", boom)
    token = _bind()
    try:
        listed = own_chats.list_chats(_chats(["s0", "s1", "s2"]))
    finally:
        reset_current_tenant_id(token)
    assert listed == [] and calls["n"] == 1
    assert caplog.text.count("the forget ledger could not be read") == 1


def test_the_connection_is_closed_when_listing_stops(monkeypatch) -> None:
    from kazma_core.memory import forget
    from kazma_core.tenant_context import reset_current_tenant_id
    from kazma_core.tools import own_chats

    opened: list = []
    real = forget._open

    def spy():
        opened.append(real())
        return opened[-1]

    monkeypatch.setattr(forget, "_open", spy)
    token = _bind()
    try:
        with pytest.raises(RuntimeError, match="stop"):
            own_chats.list_chats(_chats(["s0"], fail=True))
    finally:
        reset_current_tenant_id(token)
    assert opened
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("select 1")
