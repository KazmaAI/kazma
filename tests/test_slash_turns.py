"""Work slashes rewrite into graph turns; control slashes stay instant."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from tests.test_attached_text_fenced import _model_user_text, _send
from tests.test_attached_text_fenced import _sessions  # noqa: F401 -- isolated session fixture

from kazma_core.agent.slash_turns import is_control_slash, rewrite_work_slash


def test_research_topic_rewrites():
    out = rewrite_work_slash("/research deep climate change in Kuwait")
    assert out is not None
    assert "climate change in Kuwait" in out
    assert "research" in out.lower()


def test_research_bare_is_control():
    assert rewrite_work_slash("/research") is None
    assert rewrite_work_slash("/research status") is None
    assert is_control_slash("/research")
    assert is_control_slash("/research help")


def test_swarm_task_rewrites_status_does_not():
    assert rewrite_work_slash("/swarm status") is None
    assert rewrite_work_slash("/swarm list") is None
    assert is_control_slash("/swarm status")
    out = rewrite_work_slash("/swarm analyze competitor pricing")
    assert out is not None
    assert "competitor pricing" in out
    assert "Dispatch" in out


def test_bare_swarm_mention_rewrites():
    out = rewrite_work_slash("use the swarm to review this PR")
    assert out is not None
    assert "review this PR" in out
    assert rewrite_work_slash("I saw a swarm of bees") is None


def test_kb_and_skill_work_vs_list():
    assert rewrite_work_slash("/kb list") is None
    assert is_control_slash("/kb list")
    # Re-pointed (Knowledge KB-S07): /kb is never rewritten into a model
    # turn -- the gateway's _try_kb_command handles every subcommand,
    # admin-gated where it changes a library (tests/test_kb_gateway_commands.py).
    for text in ("/kb crawl docs https://example.com", "/kb add docs https://x.test",
                 "/kb refresh docs", "/kb delete docs"):
        assert rewrite_work_slash(text) is None and is_control_slash(text)
    assert rewrite_work_slash("/skill list") is None
    assert rewrite_work_slash("/skill install owner/repo") is not None


_REPORTED = (
    "Let the swarm of bees settle on the branch.", "Let swarm intelligence guide the design.",
    "Use the swarm to translate, she said.", "use swarm to translate، قالت لي.",
    "use swarm to to", "let swarm to to...", "let swarm to…", "let the swarm to.", "Let swarm to،",
)
_PROSE = (
    "Do not use swarm to translate", "ترجم use swarm to analyse",
    "Swarm intelligence is fascinating", "Swarm intelligence تعني ذكاء السرب",
    "Swarm review this PR", "use swarm intelligence in this example",
    "I said use the swarm to review this PR", "قالت let the swarm analyse",
    "“ask swarm to review this PR”", "`tell the swarm to run tests`", "> swarm: راجعي النص",
    "Could I use swarm to translate?", "هل يمكنني قول use swarm to analyse؟",
    "use swarm to translate?", "ask the swarm to summarise؟", "swarm: ترجمة؟",
    "let swarm review this?  ", "use swarm to", "ask the swarm to  ", "tell swarm to...",
    *_REPORTED, "let the swarm", "let swarm to", "swarm:  ", "swarm: ...", "swarm: -> telegram:42",
)
_DIRECT = (
    ("use the swarm to review this PR", "review this PR"),
    ("USE swarm TO paint", "paint"), ("ask the swarm to راجعي النص", "راجعي النص"),
    ("tell swarm to compare A and B", "compare A and B"),
    ("let the swarm review this", "review this"), ("let swarm to analyse this", "analyse this"),
    ("let the swarm راجعي هذا", "راجعي هذا"), ("let the swarm check this", "check this"), ("let swarm اقرئي النص", "اقرئي النص"),
    ("Swarm: اعرضي النتائج", "اعرضي النتائج"),
    ("  swarm : review this\nand preserve the layout  ", "review this\nand preserve the layout"),
    ("swarm: عد", "عد"), ("Swarm: go", "go"),
)


@pytest.mark.parametrize("text", _PROSE)
def test_conversation_stays_in_the_persons_words(text):
    assert rewrite_work_slash(text) is None


@pytest.mark.parametrize("text,task", _DIRECT)
def test_direct_request_keeps_the_whole_task(text, task):
    assert rewrite_work_slash(text).startswith(f"Dispatch the swarm on this task: {task}. ")


def test_explicit_work_slashes():
    for text in ("/swarm review this PR", "/swarm broadcast راجعي النص", "/ide swarm fix the tests"):
        assert rewrite_work_slash(text).startswith("Dispatch")
    for text in ("/swarm", "/swarm broadcast", "/ide swarm"):
        assert rewrite_work_slash(text) is None


@pytest.fixture()
def gateway(monkeypatch):
    from kazma_core.swarm import engine, registry
    from kazma_gateway.agent_handler import commands, swarm_dispatch
    from kazma_gateway.gateway import IncomingMessage

    dispatch = AsyncMock(return_value=True)
    lookup = Mock(return_value=SimpleNamespace(worker_names=["reader"], get_worker=lambda _: SimpleNamespace()))
    monkeypatch.setattr(engine, "get_swarm_engine", lookup)
    monkeypatch.setattr(registry, "saved_workers", lambda: [])
    monkeypatch.setattr(registry, "worker_refusal", lambda *_: None)
    monkeypatch.setattr("kazma_core.swarm.UnifiedRouter", lambda: SimpleNamespace(route=AsyncMock(return_value=["reader"])))
    for module in (commands, swarm_dispatch):
        monkeypatch.setattr(module, "_send_swarm_reply", AsyncMock())
        monkeypatch.setattr(module, "_dispatch_swarm_from_chat", dispatch)

    async def send(text):
        msg = IncomingMessage("telegram", "telegram:1", text)
        handled = await commands._try_swarm_command(msg, {}, None, None, "t")
        assert msg.text == text
        return handled

    return send, lookup, dispatch


async def test_gateway_leaves_prose_to_the_graph(gateway):
    send, lookup, dispatch = gateway
    for text in _PROSE:
        assert not await send(text), text
    lookup.assert_not_called()
    dispatch.assert_not_awaited()


async def test_gateway_routes_only_the_task(gateway):
    send, _, dispatch = gateway
    for text, task in _DIRECT:
        assert await send(text)
        dispatch.assert_awaited_once()
        assert dispatch.await_args.kwargs["task"] == task
        dispatch.reset_mock()


@pytest.mark.parametrize("text", ["/swarm help", "/swarm ls", "/swarm", "/swarm broadcast"])
async def test_gateway_controls_have_no_task(gateway, text):
    send, _, dispatch = gateway
    if text != "/swarm broadcast":
        assert is_control_slash(text)
    assert await send(text)
    dispatch.assert_not_awaited()


async def test_message_at_the_gateway_and_terminal():
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.agent_handler.store import _InMemoryStore
    from kazma_gateway.gateway import IncomingMessage
    from kazma_tui.chat import ChatPanel

    # Stop at the budget check immediately after the gateway reads the command.
    budget = Mock()
    budget.should_halt.return_value = True
    manager = SimpleNamespace(send=AsyncMock(return_value=True), adapters=[])
    handler = create_graph_handler(graph=SimpleNamespace(checkpointer=None), manager=manager,
                                   store=_InMemoryStore(), cost_breaker=budget)
    for text in (*_PROSE[:3], *_REPORTED, _DIRECT[0][0], _DIRECT[6][0]):
        expected = rewrite_work_slash(text) if text not in _PROSE else text
        msg = IncomingMessage("telegram", "telegram:1", text, context_metadata={"chat_id": 42})
        await handler(msg)
        budget.should_halt.assert_called_once()
        budget.should_halt.reset_mock()
        assert msg.text == expected
        panel = ChatPanel()
        panel.write = Mock()
        panel.run_worker = Mock()
        panel._generate_response = Mock()
        panel.on_input_submitted(SimpleNamespace(value=text, input=Mock()))
        panel._generate_response.assert_called_once_with(expected, text)


def test_chat_route_keeps_conversation_intact(_sessions, monkeypatch):
    for index, text in enumerate((*_PROSE[:3], *_REPORTED, _DIRECT[0][0], _DIRECT[6][0])):
        state, rows = _send(monkeypatch, f"swarm-words-{index}", {"message": text})
        if text in _PROSE:
            assert _model_user_text(state) == text
            assert [r["content"] for r in rows if r["role"] == "user"] == [text]
        else:
            assert _model_user_text(state) == rewrite_work_slash(text)
