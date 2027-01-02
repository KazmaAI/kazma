"""Keep delayed reads of a wholly local turn on the owner's network."""
from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar, Token
from functools import wraps
from typing import Any

import httpx

from kazma_core.llm_provider import LLMError
from kazma_core.model_refs import format_ref
from kazma_core.observability.llm_ledger import provider_of
from kazma_core.runtime.live_llm import url_is_local

logger = logging.getLogger(__name__)

WAIT_REASON = "a local model"
SHARED = "shared"  # Cloud saw the memory with permission. Other chats still need their own permission.

#: The route of the turn whose tools run now (:func:`turn_route`).
_ROUTE: ContextVar[dict[str, str] | None] = ContextVar("kazma_memory_route", default=None)
_FACT_MODEL: ContextVar[str | None] = ContextVar("kazma_fact_model", default=None)
PENDING_ROUTE: ContextVar[dict | None] = ContextVar("pending_memory_route", default=None)
LOCAL_MARK = "CASE WHEN json_valid(metadata_json) THEN json_extract(metadata_json, '$.local_model') END"
UPGRADE_MARK = (f"COALESCE(episodes.local_model, '') IN ('', '{SHARED}') AND excluded.local_model != '' "
                f"AND (COALESCE(episodes.local_model, '') = '' OR excluded.local_model != '{SHARED}')")


def needs_local(mark: Any) -> bool:
    return bool(mark) and mark != SHARED


def strongest(*marks: str | None) -> str:
    """A local source constrains the entire result, even alongside a permitted cloud copy."""
    return next((m for m in marks if needs_local(m)), SHARED if SHARED in marks else "")


def mark_used(route: dict, used: bool) -> dict:
    if used and route.get("local_model") == "":
        route["local_model"] = SHARED
        if (pending := PENDING_ROUTE.get()) is not None:
            pending.update(route)
    return route


def bind_route(state: dict) -> Token[dict[str, str] | None]:
    """The tools about to run belong to *state*'s turn: what they store is marked as its row will be."""
    return _ROUTE.set(mark_used(turn_route(state), state.get("local_memory_used", False)))


def reset_route(token: Token[dict[str, str] | None]) -> None:
    _ROUTE.reset(token)


def running_local_model(uid: str) -> str:
    """The mark for a tool write belonging to the running turn *uid*."""
    route = _ROUTE.get() or {}
    return str(route.get("local_model") or "") if uid and route.get("uid") == uid else ""


class WaitForLocal(Exception):
    """The turn can be read when a local model is available."""


def may_embed(local_model: Any, embedder: Any = ...) -> bool:
    """Check the actual encoder before its cache or request sees a memory."""
    if not needs_local(local_model):
        return True
    from kazma_core.memory import embedder as enc

    # SQL filters and counts must not load a model just to inspect its address.
    emb = enc.get_embedder() if embedder is ... else embedder or enc.held_embedder()
    if emb is None:
        address = enc._plan_embedder(enc._read_embedding_config()).get("base_url")
    else:
        address = emb._base_url if isinstance(emb, enc.OpenAICompatibleEmbedder) else None
    if address is None or url_is_local(address):
        return True
    from kazma_core.voice.stt import _cloud_allowed
    return _cloud_allowed()


def embedding_filter(kind: str, emb: Any = None) -> str:
    """Exclude ineligible rows before ordering, limiting or counting them."""
    if may_embed(True, emb):
        return ""
    if kind == "episodes":
        return f" AND COALESCE(local_model, '') IN ('', '{SHARED}')"
    unmarked = f" AND COALESCE({LOCAL_MARK}, '') IN ('', '{SHARED}')"
    if kind != "beliefs":
        return unmarked
    return unmarked + ordinary_source("beliefs", embedding=True)


def ordinary_source(table: str, *, embedding: bool = False) -> str:
    """Even before a row had its own mark, its source turn can have one."""
    from kazma_core.memory.forget import _EPISODE_TURN_UID

    # Both lookups are indexed ("+": SQLite would take the tenant-only prefix).
    uid = (_EPISODE_TURN_UID.replace("metadata_json", "beliefs.metadata_json")
           if table == "beliefs" else "+memory_changes.source_turn_uid")
    restricted = f"e.local_model NOT IN ('', '{SHARED}')" if embedding else "e.local_model!=''"
    return (
        f" AND CASE WHEN {uid} != '' THEN NOT EXISTS (SELECT 1 FROM main.episodes e "
        f"WHERE e.tenant_id={table}.tenant_id AND {_EPISODE_TURN_UID}={uid} AND {restricted}) "
        f"ELSE NOT EXISTS (SELECT 1 FROM main.episodes e WHERE e.session_id={table}.source_session "
        f"AND e.turn_number={table}.source_turn AND +e.tenant_id={table}.tenant_id AND {restricted}) END")


def fact_model(conn: Any, tenant: str, session: str | None, turn: int | None, uid: str) -> str:
    """One indexed lookup for a delayed extraction, including its names and hub links."""
    if (held := _FACT_MODEL.get()) is not None:
        return held
    if uid and (_ROUTE.get() or {}).get("uid") == uid:
        return running_local_model(uid)
    if not uid and not (session and turn):
        return ""
    from kazma_core.memory.forget import _EPISODE_TURN_UID
    if uid:
        clause, params = f"tenant_id=? AND {_EPISODE_TURN_UID}=?", (tenant, uid)
    else:
        clause, params = "+tenant_id=? AND session_id=? AND turn_number=?", (tenant, session, turn)
    row = conn.execute(f"SELECT local_model FROM episodes WHERE {clause} AND local_model!='' "
                       f"ORDER BY local_model='{SHARED}' LIMIT 1", params).fetchone()
    return row[0] if row else ""


def with_fact_model(apply: Any) -> Any:
    @wraps(apply)
    def extract(raw_beliefs: Any, primary_conn: Any, ops_conn: Any, **kw: Any) -> Any:
        from kazma_core.spaces.scope import space_named_or_bound
        mark = fact_model(primary_conn, space_named_or_bound(kw.get("tenant_id")), kw.get("session_id"),
                          kw.get("turn"), kw.get("turn_uid", ""))
        token = _FACT_MODEL.set(mark)
        try:
            return apply(raw_beliefs, primary_conn, ops_conn, **kw)
        finally:
            _FACT_MODEL.reset(token)

    return extract


def _local_ref(client: Any, model: str = "", *, next_call: bool = False) -> str:
    config = getattr(client, "config", None)
    base = str(getattr(config, "base_url", "") or "")
    if next_call and (target := getattr(client, "_egress_target", None)) and (destination := target()):
        base = destination[0]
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

    state["local_memory_used"] = False
    try:
        chosen, _, _ = resolve_supervisor_route(extract_latest_user_text(state["messages"], image_marker=False))
        client, _, model = turn_registry_client(state=state, model=chosen)
        if local := _local_ref(client, model or ""):
            state["memory_route"] = {**turn_route(state), "local_model": local}
    except (*store_errors(), LookupError, AttributeError, LLMError):  # the turn runs all the same
        logger.warning("The model of a new turn could not be read", exc_info=True)


def saw_turn(route: dict, client: Any, model: str = "") -> None:
    # An empty reference stays empty through later calls and approval resumes.
    if (mark := route.get("local_model")) not in ("", SHARED):
        route["local_model"] = _local_ref(client, model)
        mark_used(route, bool(mark))  # a cloud model goes on with what was read for a local one


def _memory_client(local_model: str, ordinary: Any = None, failed: Any = None) -> Any:
    """Resolve afresh in the person's scope. Check even a substituted client's address."""
    from kazma_core.model_registry import get_model_registry
    from kazma_core.spaces.person_models import model_for_work

    if not needs_local(local_model):
        return ordinary() if ordinary else get_model_registry().get_client()
    for ref in ([local_model, None] if failed is None else [None]):
        try:
            registry = get_model_registry()
            if ref and model_for_work(ref) != ref:
                continue
            client = registry.get_client_by_provider(*ref.split(":", 1)) if ref else registry.get_client()
            if (actual := _local_ref(client, next_call=True)) and actual != _local_ref(failed):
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
            if not needs_local(local_model):
                raise
            refusal = refusal if _not_there(exc) else exc
        finally:
            if needs_local(local_model):  # built for this call alone; it would keep its connection open
                await get_model_registry().release_client(client)
    raise refusal or WaitForLocal(WAIT_REASON)
