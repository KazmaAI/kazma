"""Resilient LLM chat for non-graph paths (swarm workers, research tools).

The supervisor graph has its own retry+failover in ``graph_builder``; swarm
workers (``swarm/worker.py``) and the research tools (``tools/research_*.py``)
previously called ``provider.chat()`` with either a small local retry loop or
no resilience at all. This module gives those paths the same guarantees:

* transient-only retries with exponential backoff (permanent 4xx fails fast);
* optional model failover via ``agent.nonstop.failover.chain`` — one-off
  clients from the registry, active profile never mutated, per-model
  cooldowns so a failing provider isn't hammered;
* a per-call ledger record (``observability.llm_ledger``) for every
  success and terminal failure.

Best-effort by contract: ledger/config failures never break the call.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Any

from kazma_core.agent.content_refusal import is_content_refused, other_vendor
from kazma_core.observability.llm_ledger import (
    answered_with_own_key,
    generation_ms_of,
    generation_tokens_of,
    provider_of,
)
from kazma_core.observability.log_words import error_for_log

__all__ = ["Failover", "backup_name", "backup_shown", "reset_failover_cache", "resilient_chat"]

logger = logging.getLogger(__name__)

# Failover client cache + cooldowns for non-graph paths (the graph keeps its
# own in graph_supervisor; keyed identically by model id). Good for one
# registry generation (FA-106): a provider's new key or base URL reaches the
# next failover, not the next restart.
_clients: dict[str, Any] = {}
_cooldowns: dict[str, float] = {}
_built_for: int | None = None


def reset_failover_cache() -> None:
    """Forget the cached failover clients and cooldowns (a model or provider
    changed). ``KazmaAgent.sync_active_model`` calls it beside the graph's."""
    global _built_for
    _clients.clear()
    _cooldowns.clear()
    _built_for = None


def _follow(registry: Any) -> None:
    """Drop the cache when the registry changed since it was built."""
    global _built_for
    generation = getattr(registry, "generation", None)
    if isinstance(generation, int) and generation != _built_for:
        reset_failover_cache()
        _built_for = generation


def _retryable() -> tuple[type[Exception], ...]:
    exc: tuple[type[Exception], ...] = (ConnectionError, TimeoutError, asyncio.TimeoutError)
    try:
        import httpx

        exc = exc + (
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
            httpx.ReadError,
        )
    except ImportError:
        pass
    return exc


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, _retryable()):
        return True
    return bool(getattr(exc, "transient", False))


def _chaos_error() -> type[BaseException]:
    """The injected-failure type, or a class nothing ever raises."""
    try:
        from kazma_core.chaos import ChaosInjectionError

        return ChaosInjectionError
    except Exception:  # noqa: BLE001

        class _UnraisableError(Exception):
            pass

        return _UnraisableError


def _chaos_gate() -> Any:
    """Return the chaos hook for LLM calls, or None when chaos is off.

    Injected here rather than around ``resilient_chat`` as a whole,
    because the point of an experiment is to exercise the retry and
    failover this function performs. A failure injected on the outside
    would bypass both and prove only that an exception propagates.
    """
    try:
        from kazma_core.chaos import InjectionTarget, get_injector

        injector = get_injector()
        if not injector.has_injections(InjectionTarget.LLM_PROVIDER):
            return None
        return (injector, InjectionTarget.LLM_PROVIDER)
    except Exception:  # noqa: BLE001 -- chaos must never break a real call
        return None


async def _maybe_inject(gate: Any) -> None:
    if not gate:
        return
    injector, target = gate
    try:
        injection = await injector.should_inject(target)
    except Exception:  # noqa: BLE001
        return
    if injection is None:
        return
    from kazma_core import chaos as _chaos

    logger.warning("[Chaos] Injecting %s into LLM_PROVIDER (%s)",
                   injection.failure_type.value, injection.injection_id)
    await _chaos._apply_injection(injection)


async def _record(**kwargs: Any) -> None:
    """The call's ledger row, written off the loop and awaited (the ledger is
    SQLite, and the switch that turns it on a settings read). It was written
    on the loop until 2026-10-15, once per worker and research model call.
    Never raises but the caller's own cancellation (``arecord_llm_call``)."""
    from kazma_core.observability.llm_ledger import arecord_llm_call

    await arecord_llm_call(**kwargs)


def _primary_name(client: Any, model: str | None) -> str:
    """The model the primary call asked for: the override, else the client's own."""
    return str(model or getattr(getattr(client, "config", None), "model", "") or "")


def _kwargs_for(client: Any, chat_kwargs: dict[str, Any]) -> dict[str, Any]:
    """*chat_kwargs* for *client*: ``reasoning`` only where it is a switch.

    ``LLMProvider.chat`` takes ``reasoning="off"`` (DeepSeek's own API turns
    hidden reasoning off; elsewhere it is ignored), but the providers with a
    ``chat`` of their own (Anthropic, Gemini, Azure, Bedrock) take no such
    argument, and a failover can reach one of them.
    """
    if "reasoning" not in chat_kwargs:
        return chat_kwargs
    can_switch = getattr(client, "can_turn_off_reasoning", None)
    if callable(can_switch) and can_switch() is True:
        return chat_kwargs
    return {key: value for key, value in chat_kwargs.items() if key != "reasoning"}


def _failed(exc: BaseException, model: str, until: float, refused: BaseException | None) -> None:
    """A backup failed: it rests until *until*, unless its own content filter
    refused the message (it is not down). *refused*: the refusal it was asked
    over, which then says a backup was tried."""
    if refused is not None:
        refused.backup_tried = True  # type: ignore[attr-defined]
    if not is_content_refused(exc):
        _cooldowns[model] = until


def _names(written: str) -> tuple[str, str]:
    """A backup as Settings holds it, and without the provider before it."""
    return written, written.partition(":")[2].strip()


def _spellings(client: Any, name: str) -> tuple[str, str]:
    """*name*, and as the config of *client* holds it: a server on this
    network's behind a tag of Kazma's own (``openai/qwen3-8b``)."""
    from kazma_core.url_utils import normalize_model_name

    address = getattr(client, "_direct_base_url", "") or getattr(getattr(client, "config", None), "base_url", "")
    return name, normalize_model_name(name, str(address or ""))


def backup_name(client: Any, written: str) -> str:
    """The name *client*, a backup's, asks its provider for. Settings writes
    a backup with its provider (``openrouter:google/gemini-3.8-flash``),
    which the provider does not know: the model alone, without the tag a
    local server's client holds (:func:`_spellings`). A client the registry
    built for another provider (the named one has no key) asks for its own
    model. *written* for a client that does not say."""
    model = getattr(getattr(client, "config", None), "model", None)
    if not isinstance(model, str) or not model:
        return written
    return next((name for name in _names(written) if name and model in _spellings(client, name)), model)


def backup_shown(client: Any, written: str) -> str:
    """The backup as a notice names it: *written*, unless another provider's
    client stood in for it (:func:`backup_name`)."""
    from kazma_core.model_refs import format_ref

    asked = backup_name(client, written)
    return written if asked in _names(written) else format_ref(provider_of(client), asked)


def _is_the_primary(client: Any, model: str, backup: Any, written: str) -> bool:
    """Whether the backup *written* is *model* of *client*, the call that
    just failed: the same provider of Settings asked for the same model."""
    named = getattr(client, "provider_name", "")
    return bool(named) and named == getattr(backup, "provider_name", "") and model in _spellings(
        backup, backup_name(backup, written))


def _backups(ns: Any, frozen: Any) -> tuple[tuple[str, ...], float]:
    """The backup models of a call and how long a failed one rests: the ones
    frozen for it, else the settings'."""
    if frozen is not None:
        return tuple(name for name, _ in frozen.clients), frozen.cooldown_seconds
    if not ns:
        return (), 0
    return (tuple(ns.failover.chain) if ns.failover.enabled else ()), ns.failover.cooldown_seconds


@dataclass
class Failover:
    """Per primary call. The graph and workers keep separate registry caches."""

    client: Any
    model: str | None
    clients: dict[str, Any]
    cooldowns: dict[str, float]
    follow: Callable[[Any], None]
    frozen: Any = None
    shortened: bool | None = None

    async def route(self) -> tuple[tuple[str, ...], float, Any]:
        """Optional settings and registry reads must never replace the primary error."""
        with suppress(Exception):
            from kazma_core.agent.nonstop import get_nonstop_config
            from kazma_core.model_registry import get_model_registry

            ns = await asyncio.to_thread(get_nonstop_config) if self.frozen is None else None
            chain, seconds = _backups(ns, self.frozen)
            registry = await asyncio.to_thread(get_model_registry) if chain and ns else None
            if not chain or (registry is None and self.frozen is None):
                return (), 0, None
            if registry is not None:
                self.follow(registry)
            now = time.monotonic()
            ready = tuple(n for n in chain if n and n != self.model and now >= self.cooldowns.get(n, 0))
            return ready, float(seconds), registry
        logger.debug("Could not read the failover chain or registry")
        return (), 0, None

    async def candidate(self, registry: Any, name: str) -> Any:
        backup = dict(self.frozen.clients)[name] if self.frozen is not None else self.clients.get(name)
        if backup is None:
            built_for = getattr(registry, "generation", None)
            backup = await asyncio.to_thread(registry.get_client, name)
            if getattr(registry, "generation", None) == built_for:  # else Settings changed meanwhile
                self.clients[name] = backup
        if _is_the_primary(self.client, _primary_name(self.client, self.model), backup, name):
            return None
        return backup

    async def backup_ready(self) -> bool | None:
        """One wait if eligible, zero if spent, None for ordinary provider retries."""
        from kazma_core.llm_provider import LLMProvider

        if self.shortened is not None:
            return False if self.shortened else None
        self.shortened = False
        chain, _, registry = await self.route()
        for name in chain:
            with suppress(Exception):
                backup = await self.candidate(registry, name)
                if backup is None:
                    continue
                if isinstance(backup, LLMProvider):
                    await backup._person_call(backup_name(backup, name))
                self.shortened = True
                return True
            logger.debug("Could not confirm access to a backup model")
        return None

    @contextmanager
    def primary_call(self):
        from kazma_core.llm_provider import _rate_backup

        token = _rate_backup.set(self.backup_ready)
        try:
            yield
        finally:
            _rate_backup.reset(token)


async def resilient_chat(
    client: Any,
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    model: str | None = None,
    max_attempts: int = 3,
    backoff_base: float = 2.0,
    thread_id: str = "",
    iteration: int = 0,
    label: str = "",
    frozen_failover: Any = None,
    before_call: Callable[[], Awaitable[None]] | None = None,
    **chat_kwargs: Any,
) -> Any:
    """Call ``client.chat`` with transient retries, then failover chain.

    Args:
        client:       Primary LLMProvider-like object (``async chat``).
        messages:     Conversation messages.
        tools:        Optional tool schemas.
        model:        Model override passed to the primary client.
        max_attempts: Primary-model attempts before failover (min 1).
        backoff_base: First retry wait in seconds (doubles per attempt, cap 30s).
        thread_id:    Ledger correlation id (swarm task id / turn id).
        iteration:    Ledger iteration counter.
        label:        Log prefix (e.g. worker name) for diagnostics.
        before_call:  Asked before every attempt and every backup. What it
                      raises ends the call: no retry, no failover.
        chat_kwargs:  Extra kwargs forwarded to ``client.chat`` (e.g.
                      ``max_tokens``). ``reasoning="off"`` reaches only a
                      client whose ``can_turn_off_reasoning()`` is True.

    Returns the first successful response. Raises the last error when the
    primary and all failover models fail.
    """
    from kazma_core.llm_provider import LLMError
    from kazma_core.spaces import daily_limits

    if daily_limits.may_apply():
        # The person this work is for has a daily limit (Spaces S2-02): a
        # call they reached it before is refused here, before any provider.
        refused = await asyncio.to_thread(daily_limits.call_refusal)
        if refused:
            raise LLMError(f"Not sent: {refused}.", transient=False, kind="daily_limit")

    retryable = _retryable()
    _ChaosInjectionError = _chaos_error()
    attempts = max(1, int(max_attempts))
    last_exc: BaseException | None = None
    start = time.monotonic()

    gate = _chaos_gate()
    failover = Failover(client, model, _clients, _cooldowns, _follow, frozen_failover)

    for attempt in range(1, attempts + 1):
        if before_call is not None:
            await before_call()
        try:
            await _maybe_inject(gate)
            with failover.primary_call():
                response = await client.chat(messages, tools=tools or None, model=model,
                                             **_kwargs_for(client, chat_kwargs))
            usage = getattr(response, "usage", {}) or {}
            await _record(
                thread_id=thread_id,
                iteration=iteration,
                provider=provider_of(client),
                model=str(getattr(response, "model", "") or model or ""),
                usage=usage,
                cost_usd=float(getattr(response, "cost_usd", 0.0) or 0.0),
                duration_ms=(time.monotonic() - start) * 1000,
                status="ok",
                priced=bool(getattr(response, "cost_known", True)),
                own_key=answered_with_own_key(response),
                generation_ms=generation_ms_of(response),
                generation_tokens=generation_tokens_of(response),
            )
            # The primary answered: a failover it was under is over.
            from kazma_core.observability.model_fallback import report_model_served

            report_model_served(_primary_name(client, model))
            return response
        except retryable as exc:
            last_exc = exc
        except LLMError as exc:
            last_exc = exc
            if failover.shortened and exc.kind == "rate_limit_exhausted":
                break
            if is_content_refused(exc):
                break  # another vendor's backup may answer, this one never will
            if not getattr(exc, "transient", False):
                raise  # permanent — fail fast, no retry, no failover
        except _ChaosInjectionError as exc:
            # Same rule as a real provider error, deliberately: an
            # injected 503 must take the retry path, or the experiment
            # measures nothing but exception propagation.
            last_exc = exc
            if not getattr(exc, "transient", False):
                raise
        if attempt < attempts:
            wait = min(backoff_base * (2 ** (attempt - 1)), 30.0)
            logger.warning(
                "[%s] LLM call attempt %d/%d failed transiently — retrying in %.0fs",
                label or "resilient-chat",
                attempt,
                attempts,
                wait,
            )
            await asyncio.sleep(wait)

    async def try_backups():
        refused = last_exc is not None and is_content_refused(last_exc)
        chain, cooldown_seconds, registry = await failover.route()
        if chain:
            for fb_model in chain:
                if before_call is not None:
                    await before_call()
                now = time.monotonic()
                try:
                    fb_client = await failover.candidate(registry, fb_model)
                    if fb_client is None or (refused and not other_vendor(client, fb_client)):
                        continue
                    logger.warning(
                        "[%s] primary model %s — failover to '%s'",
                        label or "resilient-chat",
                        "was refused by its provider's content filter" if refused else "failed transiently",
                        fb_model,
                    )
                    asked = backup_name(fb_client, fb_model)
                    response = await fb_client.chat(
                        messages,
                        tools=tools if tools else None,
                        model=asked,
                        **_kwargs_for(fb_client, chat_kwargs),
                    )
                    usage = getattr(response, "usage", {}) or {}
                    await _record(
                        thread_id=thread_id,
                        iteration=iteration,
                        provider=provider_of(fb_client),
                        model=asked,
                        usage=usage,
                        cost_usd=float(getattr(response, "cost_usd", 0.0) or 0.0),
                        duration_ms=(time.monotonic() - start) * 1000,
                        status="ok",
                        failover_from=str(model or ""),
                        priced=bool(getattr(response, "cost_known", True)),
                        own_key=answered_with_own_key(response),
                        generation_ms=generation_ms_of(response),
                        generation_tokens=generation_tokens_of(response),
                    )
                    if refused:
                        return response  # nothing is broken: the log says it
                    from kazma_core.observability.model_fallback import report_failover

                    report_failover(
                        model=_primary_name(client, model), used_model=backup_shown(fb_client, fb_model),
                        reason=str(getattr(last_exc, "kind", "") or type(last_exc).__name__),
                    )
                    return response
                except Exception as fb_exc:
                    _failed(fb_exc, fb_model, now + cooldown_seconds, last_exc if refused else None)
                    logger.warning(
                        "[%s] failover model '%s' failed: %s (cooldown %.0fs)",
                        label or "resilient-chat",
                        fb_model,
                        error_for_log(fb_exc),
                        cooldown_seconds,
                    )

    backup = await try_backups()
    if backup is not None:
        return backup

    await _record(
        thread_id=thread_id,
        iteration=iteration,
        provider=provider_of(client),
        model=str(model or ""),
        duration_ms=(time.monotonic() - start) * 1000,
        status="error",
        error_kind=str(getattr(last_exc, "kind", "") or type(last_exc).__name__),
    )
    assert last_exc is not None
    raise last_exc
