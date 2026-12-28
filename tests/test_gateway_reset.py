"""A failed reset must be safe to repeat on the same chat."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import DEFAULT, AsyncMock, Mock, call

import pytest
from kazma_core.config_store import get_config_store
from kazma_core.sessions import directory
from kazma_gateway.agent_handler import graph
from kazma_gateway.agent_handler.store import _InMemoryStore
from kazma_gateway.gateway import IncomingMessage
from kazma_ui import i18n, sse_chat

from tests.test_chat_gone_ends_runs import _waiting_chat, store, web  # noqa: F401

FRESH = {"en": "🔄 Conversation cleared. Starting fresh.", "ar": "🔄 مسحتُ المحادثة. لنبدأ من جديد."}
PARTIAL = {"en": "I couldn't clear the chat completely. I may still remember earlier messages. Send /reset again.",
           "ar": "لم أتمكن من مسح المحادثة بالكامل. قد أظلّ متذكّرةً رسائلك السابقة. أرسل \u200e/reset مجددًا."}
#: What still holds the chat's words when it fails; a pointer and the platform's store hold none.
KEPT = {"checkpoint", "page"}


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("fault", ["none", "checkpoint", "settings", "cache", "page", "platform", "cancel"])
def test_reset(monkeypatch, caplog, fault, lang):
    i18n.set_install_language(lang)
    thread = "gw-telegram-named"
    pointer = {"active_thread.telegram:123": thread}
    monkeypatch.setattr(directory, "find_mouth_thread", lambda sender, **kw: pointer.get(f"active_thread.{sender}"))
    monkeypatch.setattr(directory, "remember_sender_thread", lambda *args: None)
    cache = OrderedDict()
    monkeypatch.setattr(graph, "OrderedDict", lambda: cache)
    platform = _InMemoryStore()
    platform.delete = AsyncMock()
    saved = AsyncMock()
    page = Mock()
    forget = Mock(wraps=lambda key: pointer.pop(key, None))
    monkeypatch.setattr(get_config_store(), "delete", forget)
    monkeypatch.setattr(graph, "_clear_web_chat", page)
    manager = SimpleNamespace(send=AsyncMock(return_value=True))
    handler = graph.create_graph_handler(SimpleNamespace(checkpointer=saved), manager, store=platform)
    failure = RuntimeError("private chat text")
    if fault == "cancel":
        saved.adelete_thread.side_effect = asyncio.CancelledError()
    elif fault != "none":
        step = {"checkpoint": saved.adelete_thread, "settings": forget, "cache": Mock(wraps=cache.pop),
                "page": page, "platform": platform.delete}[fault]
        if fault == "cache":
            monkeypatch.setattr(cache, "pop", step)
        step.side_effect = [failure, DEFAULT]

    def reset():
        return handler(IncomingMessage("telegram", "telegram:123", "/reset", context_metadata={"chat_id": 123}))

    async def run():
        if fault == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await reset()
            manager.send.assert_not_called()
            return
        await reset()
        assert manager.send.call_args.args[0].text == (PARTIAL if fault in KEPT else FRESH)[lang]
        if fault != "none":
            assert "private chat text" not in caplog.text
            assert any(r.levelname == "WARNING" and "RuntimeError" in r.message and thread in r.message
                       for r in caplog.records)
            await reset()
            assert manager.send.call_args.args[0].text == FRESH[lang]
            assert manager.send.await_count == 2
            assert step.call_count == 2
            if fault in KEPT:
                assert saved.adelete_thread.await_args_list == [call(thread), call(thread)]
        assert not pointer and not cache
    asyncio.run(run())


def test_a_second_reset_clears_what_a_failed_save_left(store, monkeypatch):
    """A web chat continued in a chat app, with a twin on its thread: the real chat store."""
    chat = _waiting_chat(store)
    twin = _waiting_chat(store, thread=chat.thread_id, gate=False)
    store.list_all()  # archives one of the two
    write = Mock(wraps=store._write_durably, side_effect=[OSError("disk full"), DEFAULT, DEFAULT])
    with monkeypatch.context() as once:
        once.setattr(store, "_write_durably", write)
        with pytest.raises(OSError):
            graph._clear_web_chat(chat.thread_id)
        graph._clear_web_chat(chat.thread_id)
    for sid in (chat.session_id, twin.session_id):
        store._refresh_from_db(sid)
        assert not store.get_or_create(sid).messages


@pytest.mark.parametrize("fault", ["checkpoint", "page"])
def test_web_reset(web, store, monkeypatch, fault):
    chat = _waiting_chat(store)
    web.graph.checkpointer = AsyncMock()
    error = RuntimeError("private chat text")
    if fault == "checkpoint":
        web.graph.checkpointer.adelete_thread.side_effect = error
    else:
        monkeypatch.setattr(sse_chat, "_mutate_session", Mock(side_effect=error))
    reply = web.client.post("/api/chat/stream", json={"session_id": chat.session_id, "message": "/reset"})
    assert PARTIAL["en"] in reply.text and "Starting fresh" not in reply.text
