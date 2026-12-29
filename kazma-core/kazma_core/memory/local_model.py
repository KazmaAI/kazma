"""Keep delayed reads of a wholly local turn on the owner's network."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from kazma_core.llm_provider import LLMError
from kazma_core.model_refs import format_ref
from kazma_core.observability.llm_ledger import provider_of
from kazma_core.runtime.live_llm import url_is_local

logger = logging.getLogger(__name__)

WAIT_REASON = "a local model"


class WaitForLocal(Exception):
    """The turn can be read when a local model is available."""


def _local_ref(client: Any, model: str = "") -> str:
    config = getattr(client, "config", None)
    if not url_is_local(str(getattr(config, "base_url", "") or "")):
        return ""
    provider = provider_of(client)
    name = model or getattr(config, "model", "")
    return format_ref(provider, str(name or "").removeprefix(provider + ":")) or provider + ":"


def turn_route(state: dict) -> dict:
    route = state.get("memory_route") or {}
    uid = state.get("turn_uid", "")
    return dict(route) if route.get("uid") == uid else {"uid": uid}


def saw_turn(route: dict, client: Any, model: str = "") -> None:
    # An empty reference stays empty through later calls and approval resumes.
    if route.get("local_model") != "":
        route["local_model"] = _local_ref(client, model)


def memory_client(local_model: str, ordinary: Any = None, failed: Any = None) -> Any:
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


async def read_turn(local_model: str, send: Any, ordinary: Any = None) -> Any:
    client = None
    for retry in (False, True):
        client = await asyncio.to_thread(memory_client, local_model, ordinary, client)
        if client is None:
            raise LookupError("no active model")
        try:
            return await send(client)
        except (LLMError, OSError, RuntimeError) as exc:
            if not local_model:
                raise
            if retry:
                raise WaitForLocal(WAIT_REASON) from exc
