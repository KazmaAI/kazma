"""A streaming 429 waits and retries, bounded, as the blocking call does (FA-214).

The 2026-11 functional audit: one 429 on the stream path ended the turn. The
blocking ``chat()`` honoured ``Retry-After`` with three bounded retries; the
stream raised ``rate_limit_exhausted`` at once, which the supervisor does not
retry on the same provider (the provider "already backed off"), so a single
rate limit was the turn's answer -- worded "I lost the connection to the
model mid-turn".

The provider is real (``LLMProvider``) on a scripted transport; the call
goes through ``invoke_llm_chat``, the supervisor's own call. The waits are
recorded, not slept.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from kazma_core import llm_provider
from kazma_core.llm_provider import LLMConfig, LLMError, LLMProvider
from kazma_core.llm_stream import invoke_llm_chat
from kazma_core.retry import friendly_llm_error

ANSWER = "Three pull requests are open."
_SSE = (
    f'data: {json.dumps({"choices": [{"delta": {"content": ANSWER}}]})}\n\n'
    f'data: {json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]})}\n\n'
    "data: [DONE]\n\n"
).encode("utf-8")


@pytest.fixture()
def waits(monkeypatch):
    """The provider's backoff sleeps, recorded instead of slept."""
    recorded: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(seconds, *a, **k):
        recorded.append(float(seconds))
        await real_sleep(0)

    monkeypatch.setattr(llm_provider.asyncio, "sleep", fake_sleep)
    return recorded


def _provider(monkeypatch, refusals: int, *, body: str = '{"error":"rate limited"}', delay="2"):
    """A provider whose first *refusals* stream requests answer 429."""
    prov = LLMProvider(LLMConfig(base_url="http://test", api_key="k", model="stub"))
    seen = {"requests": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["requests"] += 1
        seen["policy"] = llm_provider._rate_backup.get()
        if seen["requests"] <= refusals:
            return httpx.Response(429, headers={"Retry-After": delay}, text=body)
        if not json.loads(request.content).get("stream"):
            return httpx.Response(200, json={"choices": [{"message": {"content": ANSWER}}], "model": prov.config.model})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_SSE)

    transport = httpx.MockTransport(handler)

    async def get_client():
        return httpx.AsyncClient(transport=transport, base_url="http://test")

    monkeypatch.setattr(prov, "_get_client", get_client)
    monkeypatch.setattr(prov, "_sync_gateway_async", _no_gateway)
    return prov, seen


async def _no_gateway():
    return None


def _ask(prov):
    return asyncio.run(invoke_llm_chat(prov, [{"role": "user", "content": "which PRs are open?"}]))


def test_a_429_then_an_answer_answers_the_turn(monkeypatch, waits):
    prov, seen = _provider(monkeypatch, refusals=1)
    response = _ask(prov)
    assert response.content == ANSWER
    assert seen["requests"] == 2
    assert waits == [2.0]  # the provider's Retry-After


def test_three_429s_then_an_answer_still_answer(monkeypatch, waits):
    prov, seen = _provider(monkeypatch, refusals=3)
    assert _ask(prov).content == ANSWER
    assert waits == [2.0, 3.0, 4.5]  # bounded, growing, as chat() waits


def test_a_provider_that_keeps_refusing_says_how_many_attempts(monkeypatch, waits):
    prov, seen = _provider(monkeypatch, refusals=10)
    with pytest.raises(LLMError) as raised:
        _ask(prov)
    exc = raised.value
    assert seen["requests"] == 4 and exc.attempts == 4
    assert exc.kind == "rate_limit_exhausted" and exc.transient  # failover may still try another
    assert exc.waited_s == pytest.approx(9.5)
    text = friendly_llm_error(exc, model="stub")
    assert text.startswith("⚠️") and "429" in text
    assert "refused 4 requests in a row, over 10 seconds" in text
    assert "lost the connection" not in text


def test_an_empty_balance_is_not_retried(monkeypatch, waits):
    """A 429 that says the account has no credit is permanent: no wait."""
    prov, seen = _provider(
        monkeypatch, refusals=10,
        body='{"error":{"code":"1113","message":"Insufficient balance or no resource package"}}',
    )
    with pytest.raises(LLMError) as raised:
        _ask(prov)
    assert seen["requests"] == 1 and waits == []
    assert raised.value.transient is False


def test_the_old_stream_path_ended_the_turn_on_one_429(monkeypatch, waits):
    """Negative control: with no retry on the stream (the code before the
    fix), one 429 is the turn's answer, worded as a lost connection."""
    monkeypatch.setattr(llm_provider, "_RATE_LIMIT_RETRIES", 0)
    prov, seen = _provider(monkeypatch, refusals=1)
    with pytest.raises(LLMError) as raised:
        _ask(prov)
    assert seen["requests"] == 1 and waits == []
    assert "429" in friendly_llm_error(raised.value)
    assert "lost the connection" not in friendly_llm_error(LLMError("x", transient=True))


def test_the_blocking_path_counts_its_attempts_too(monkeypatch, waits):
    """chat() had the backoff; its error now carries what it tried."""
    monkeypatch.setenv("KAZMA_LLM_STREAM", "0")
    prov, seen = _provider(monkeypatch, refusals=10)
    with pytest.raises(LLMError) as raised:
        _ask(prov)
    assert raised.value.attempts == 4 and waits == [2.0, 3.0, 4.5]


@pytest.mark.parametrize(("delay", "expected"), [("300", 10), ("2", 2), ("0.5", 0.5)])
async def test_only_an_available_backup_shortens_backoff(monkeypatch, waits, delay, expected):
    from kazma_core.agent import resilient_chat as rc
    from kazma_core.web_acquire.research_llm import FrozenFailover

    primary, seen = _provider(monkeypatch, refusals=100, delay=delay)
    spare, _ = _provider(monkeypatch, refusals=0)
    spare.config.model = "spare"
    spare.chat = AsyncMock(return_value=llm_provider.LLMResponse(content=ANSWER))
    monkeypatch.setattr(rc, "_record", AsyncMock())
    monkeypatch.setattr(rc, "_cooldowns", {})
    monkeypatch.setattr("kazma_core.observability.model_fallback.report_failover", lambda **kw: None)
    route = FrozenFailover((("spare", spare),), 0)
    for available in (False, True):
        rc._cooldowns["spare"] = 0 if available else float("inf")
        waits.clear()
        call = rc.resilient_chat(primary, messages=[], frozen_failover=route, max_attempts=2)
        if available:
            assert (await call).content == ANSWER
            assert waits == [expected] and seen["requests"] == 10
            spare.chat.assert_awaited_once()
        else:
            with pytest.raises(LLMError, match="rate-limited"):
                await call
            base = min(60, max(1, float(delay)))
            assert waits == [base, 1.5 * base, 2.25 * base, 2, base, 1.5 * base, 2.25 * base]
            spare.chat.assert_not_awaited()


@pytest.mark.parametrize("stream", ["0", "1"])
async def test_chat_waits_once_only_with_a_ready_personal_backup(monkeypatch, waits, stream):
    from kazma_core.agent import graph_supervisor as gs, nonstop
    from tests._no_models import keep_models_out

    keep_models_out(monkeypatch, llm=False)
    primary, first = _provider(monkeypatch, refusals=100, delay="300")
    spare, second = _provider(monkeypatch, refusals=0)
    spare.config.model = "spare"
    cfg = nonstop.NonStopConfig(failover=nonstop.FailoverConfig(True, ["spare"], 0))
    monkeypatch.setenv("KAZMA_LLM_STREAM", stream)
    monkeypatch.setattr(nonstop, "get_nonstop_config", lambda: cfg)
    monkeypatch.setattr(gs, "_turn_client", AsyncMock(return_value=(primary, "stub")))
    monkeypatch.setattr(gs, "_failover_clients", {"spare": spare})
    monkeypatch.setattr(gs, "_failover_cooldowns", {})
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: SimpleNamespace())
    monkeypatch.setattr("kazma_core.observability.model_fallback.report_failover", lambda **kw: None)
    fake = Mock()
    fake.should_halt.return_value = fake.counter.should_compact.return_value = False
    for status in ("resting", "denied", "ready"):
        gs._failover_cooldowns["spare"] = float("inf") if status == "resting" else 0
        denied = LLMError("not allowed", kind="model_not_allowed") if status == "denied" else None
        monkeypatch.setattr(spare, "_person_call", AsyncMock(side_effect=denied, return_value=None))
        waits.clear()
        out = await gs.supervisor_node(
            dict(messages=[dict(role="user", content="Which requests are open?")], iteration=0, max_iterations=5),
            llm=primary, system_prompt="base", tool_definitions=[], tool_executor=None,
            cost_breaker=fake, authority=fake, tracer=fake)
        assert llm_provider._rate_backup.get() is None
        if status == "ready":
            assert waits == [10] and first["requests"] == 10
            assert first["policy"] and second == {"requests": 1, "policy": None}
            assert out["last_model"] == "spare" and out["messages"][-1]["content"] == ANSWER
        else:
            assert waits == [60, 90, 135] and second["requests"] == 0


@pytest.mark.parametrize("broken", ["settings", "registry", "entry", "chain"])
async def test_bad_failover_lookup_preserves_the_primary_error(monkeypatch, broken):
    from kazma_core.agent import nonstop, resilient_chat as rc

    class Broken(str):
        def __hash__(self):
            raise KeyError("bad name")

    cfg = nonstop.NonStopConfig(failover=nonstop.FailoverConfig(True, [Broken("spare") if broken == "chain" else "spare"]))
    settings = Mock(return_value=cfg, side_effect=AttributeError("missing chain") if broken == "settings" else None)
    registry = Mock(side_effect=ArithmeticError("bad registry") if broken == "registry" else None)
    registry.return_value.get_client.side_effect = AttributeError("missing entry")
    monkeypatch.setattr(nonstop, "get_nonstop_config", settings)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", registry)
    monkeypatch.setattr(rc, "_clients", {})
    monkeypatch.setattr(rc, "_cooldowns", {})
    monkeypatch.setattr(rc, "_record", AsyncMock())
    primary = LLMError("primary limited", transient=True, kind="rate_limit_exhausted")

    async def limited(*args, **kwargs):
        assert await llm_provider._rate_limit_wait({}, 0) == 30
        raise primary

    with pytest.raises(LLMError) as raised:
        await rc.resilient_chat(SimpleNamespace(chat=limited), messages=[], max_attempts=1)
    assert raised.value is primary and llm_provider._rate_backup.get() is None


async def test_a_client_of_before_a_settings_change_is_not_kept():
    from kazma_core.agent.resilient_chat import Failover

    registry = SimpleNamespace(generation=1)

    def get_client(name):
        registry.generation += registry.changes
        return SimpleNamespace(provider_name=name, config=SimpleNamespace(model=name, base_url="http://127.0.0.1"))

    registry.get_client = get_client
    for registry.changes, kept in ((1, False), (0, True)):
        failover = Failover(SimpleNamespace(), "first", {}, {}, lambda _registry: None)
        assert await failover.candidate(registry, "backup") is not None
        assert ("backup" in failover.clients) is kept
