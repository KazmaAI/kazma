"""Keep delayed reads of a wholly local turn on the owner's network."""
from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar, Token
from typing import Any

import httpx

from kazma_core.llm_provider import LLMError
from kazma_core.model_refs import format_ref
from kazma_core.observability.llm_ledger import provider_of
from kazma_core.runtime.live_llm import url_is_local

logger = logging.getLogger(__name__)

WAIT_REASON = "a local model"

#: The route of the turn whose tools run now (:func:`turn_route`).
_ROUTE: ContextVar[dict[str, str] | None] = ContextVar("kazma_memory_route", default=None)


def bind_route(state: dict) -> Token[dict[str, str] | None]:
    """The tools about to run belong to *state*'s turn: what they store is marked as its row will be."""
    return _ROUTE.set(turn_route(state))


def reset_route(token: Token[dict[str, str] | None]) -> None:
    _ROUTE.reset(token)


def running_local_model(uid: str) -> str:
    """The local model of the running turn *uid*, "" for a turn that a cloud model saw or that runs no tool now."""
    route = _ROUTE.get() or {}
    return str(route.get("local_model") or "") if uid and route.get("uid") == uid else ""


class WaitForLocal(Exception):
    """The turn can be read when a local model is available."""


def _local_ref(client: Any, model: str = "") -> str:
    config = getattr(client, "config", None)
    base = str(getattr(config, "base_url", "") or "")
    # A cloud provider reached through a LiteLLM proxy on this computer is a cloud model.
    if not url_is_local(base) or not url_is_local(str(getattr(client, "_direct_base_url", "") or base)):
        return ""
    provider = provider_of(client)
    name = model or getattr(config, "model", "")
    return format_ref(provider, str(name or "").removeprefix(provider + ":")) or provider + ":"


def turn_route(state: dict) -> dict:
    route = state.get("memory_route") or {}
    uid = state.get("turn_uid", "")
    if route.get("uid") == uid:
        return dict(route)
    return {"uid": uid, **({"after_local": "yes"} if route.get("local_model") else {})}


def begin_turn(state: dict) -> None:
    """Name the local model a new turn is about to ask, in the input the checkpoint keeps
    before the first call: a turn stopped in that call has no other record of it."""
    from kazma_core.agent.turn_input import extract_latest_user_text
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.models.selection import resolve_supervisor_route
    from kazma_core.runtime.live_llm import turn_registry_client

    try:
        chosen, _, _ = resolve_supervisor_route(extract_latest_user_text(state["messages"], image_marker=False))
        client, _, model = turn_registry_client(state=state, model=chosen)
        if local := _local_ref(client, model or ""):
            state["memory_route"] = {**turn_route(state), "local_model": local}
    except (*store_errors(), LookupError, AttributeError, LLMError):  # the turn runs all the same
        logger.warning("The model of a new turn could not be read", exc_info=True)


def saw_turn(route: dict, client: Any, model: str = "") -> None:
    # An empty reference stays empty through later calls and approval resumes.
    if route.get("local_model") != "":
        route["local_model"] = _local_ref(client, model)


def _memory_client(local_model: str, ordinary: Any = None, failed: Any = None) -> Any:
    """Resolve afresh in the person's scope. Check even a substituted client's address."""
    from kazma_core.model_registry import get_model_registry
    from kazma_core.spaces.person_models import model_for_work

    if not local_model:
        return ordinary() if ordinary else get_model_registry().get_client()
    for ref in ([local_model, None] if failed is None else [None]):
        try:
            registry = get_model_registry()
            if ref and model_for_work(ref) != ref:
                continue
            client = registry.get_client_by_provider(*ref.split(":", 1)) if ref else registry.get_client()
            if (actual := _local_ref(client)) and actual != _local_ref(failed):
                return client
        except (LookupError, ValueError, OSError, RuntimeError, LLMError):
            logger.debug("Local model unavailable", exc_info=True)
    raise WaitForLocal(WAIT_REASON)


def _not_there(exc: BaseException) -> bool:
    """No server answered, or it does not hold the model or still loads it."""
    cause = exc.__cause__ or exc
    status = getattr(getattr(cause, "response", None), "status_code", None)
    return isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout)) or status in (404, 502, 503)


async def read_turn(local_model: str, send: Any, ordinary: Any = None) -> Any:
    """Ask the model that may read the turn. A local turn is asked of a second local model too.

    Only a model that is not there makes the work wait. One that is there and
    fails is a failure like any other: the queue counts it and gives up.
    """
    from kazma_core.model_registry import get_model_registry

    client, refusal = None, None
    for _ in range(2):
        try:
            client = await asyncio.to_thread(_memory_client, local_model, ordinary, client)
        except WaitForLocal:
            break
        if client is None:
            raise LookupError("no active model")
        try:
            return await send(client)
        except (LLMError, OSError, RuntimeError) as exc:
            if not local_model:
                raise
            refusal = refusal if _not_there(exc) else exc
        finally:
            if local_model:  # built for this call alone; it would keep its connection open
                await get_model_registry().release_client(client)
    raise refusal or WaitForLocal(WAIT_REASON)
