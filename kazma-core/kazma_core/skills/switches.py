"""Which skills are switched off on the Skills page.

The page wrote ``skills.enabled.<skill id>`` and nothing read it: a built-in
skill switched off kept every one of its tools, and the page -- which listed
every built-in skill as enabled whatever was saved -- showed it switched on
again after a reload (found on the live install 2026-09-28). The switch is
now real: a switched-off skill's tools are not offered to the model
(``LocalToolRegistry.get_tool_definitions``) and are refused if called
(``_execute_inner``).

Read once per process, then kept in memory and updated by
:func:`set_skill_enabled` (the page's toggle): the tool list is built for
every model call, and a settings read there would be one per call.
Agent Skills (``agent-skill:<name>``) keep their own switch in
``agent_skills.enabled.<name>``, read by their discovery.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections.abc import Callable, Iterator
from time import monotonic
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["is_skill_enabled", "load_switches", "note_skill_tool", "offered",
           "load_tool_switches", "set_skill_enabled", "set_tool_enabled", "switched_off_reason",
           "switches_due", "tool_key"]

_PREFIX = "skills.enabled."
_CATEGORY = "skills"
_TOOL_CATEGORY = "tools"
# One retry per category per outage interval, even for a list of hundreds of tools.
_RETRY_SECONDS = 5
_lock = threading.Lock()
_writes = threading.Lock()


class _Switches:
    def __init__(self) -> None:
        self.off: frozenset[str] | None = None
        self.retry_at: float | None = None
        self.reading = False
        # A save wins even if a concurrent read returns an older snapshot.
        self.saved: dict[str, bool] = {}

    def due(self) -> bool:
        if self.reading:
            return False
        return self.off is None if self.retry_at is None else monotonic() >= self.retry_at

    def enabled(self, name: str) -> bool | None:
        with _lock:
            if self.off is None:
                return self.saved.get(name)
            return name not in self.off

    def apply(self, name: str, enabled: bool) -> None:
        if self.reading or self.off is None:
            self.saved[name] = enabled
        if self.off is not None:
            self.off = self.off - {name} if enabled else self.off | {name}


# Both categories belong to one store. A late reader only updates its own object.
_tools_source: Callable[[], Any] | None = None
_tools_off: _Switches | None = None
_skills_off: _Switches | None = None
_skill_of: dict[str, str] = {}


def _reference(store) -> Callable[[], Any]:
    try:
        return weakref.ref(store)
    except TypeError:  # a store that takes no weak reference
        return lambda: store


def _state(store, category: str) -> _Switches:
    global _tools_source, _tools_off, _skills_off
    if _tools_source is None or _tools_source() is not store or _tools_off is None:
        _tools_source = _reference(store)
        _tools_off, _skills_off = _Switches(), _Switches()
    assert _skills_off is not None
    return _tools_off if category == _TOOL_CATEGORY else _skills_off


def _rows(node: dict[str, Any], prefix: str) -> Iterator[tuple[str, Any]]:
    """A category's settings by their whole key: the store answers them so, the
    read-only start's copy nested at every dot."""
    for key, value in node.items():
        if isinstance(value, dict):
            yield from _rows(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def _refresh(category: str) -> _Switches:
    from kazma_core.config_store import get_config_store
    from kazma_core.db.pg_helpers import store_errors

    store = get_config_store()
    with _lock:
        state = _state(store, category)
        if not state.due():
            return state
        state.reading = True
        recovering = state.retry_at is not None
    try:
        saved = store.get_category(category)
        saved = {k.removeprefix(f"{category}."): v for k, v in saved.items()}
        prefix, suffix = (_PREFIX, "") if category == _CATEGORY else ("tools.", ".enabled")
        off = {k.removeprefix(prefix).removesuffix(suffix) for k, v in _rows(saved, f"{category}.")
               if k.startswith(prefix) and k.endswith(suffix) and v is False}
    except store_errors() as exc:
        with _lock:
            state.retry_at = monotonic() + _RETRY_SECONDS
        logger.warning("[%s] cannot read switches (%s), will retry", category, type(exc).__name__)
    else:
        with _lock:
            for name, enabled in state.saved.items():
                (off.discard if enabled else off.add)(name)
            state.off = frozenset(off)
            state.saved.clear()
            state.retry_at = None
        if recovering:
            logger.info("[%s] switches readable again", category)
    finally:
        with _lock:
            state.reading = False
    return state


def _cached(category: str, *, retry: bool = True) -> _Switches | None:
    """What this process knows; None when a read is due (*retry* False: only
    when it never tried one)."""
    from kazma_core.config_store import peek_config_store

    store = peek_config_store()
    with _lock:
        if store is None or _tools_source is None or _tools_source() is not store:
            return None
        state = _tools_off if category == _TOOL_CATEGORY else _skills_off
        if state and state.due() and (retry or state.retry_at is None):
            return None
        return state


def _read(category: str) -> _Switches:
    from kazma_core.eventloop import run_where_no_loop

    try:
        asyncio.get_running_loop()
        retry = False  # a database that is away must not hold the loop every few seconds
    except RuntimeError:
        retry = True
    return _cached(category, retry=retry) or run_where_no_loop(_refresh, category)


def switches_due(name: str, skill_id: str | None) -> bool:
    """Only a cold store or a due retry needs a worker on the call path."""
    return _cached(_TOOL_CATEGORY) is None or (
        bool(skill_id or _skill_of.get(name)) and _cached(_CATEGORY) is None
    )


def _skill_key(skill_id: str) -> str:
    """The settings key of a skill's switch (as the Skills page writes it)."""
    return f"{_PREFIX}{skill_id}"


def load_switches() -> frozenset[str] | None:
    """The ids switched off, or None until the first successful read."""
    return _read(_CATEGORY).off


def is_skill_enabled(skill_id: str | None) -> bool | None:
    """None for a switch we have neither read nor saved."""
    return not skill_id or _read(_CATEGORY).enabled(skill_id)


def set_skill_enabled(skill_id: str, enabled: bool) -> None:
    """Save the switch and apply it to this process at once."""
    from kazma_core.config_store import get_config_store

    store = get_config_store()
    with _writes:
        store.set(_skill_key(skill_id), bool(enabled), category=_CATEGORY)
        if store is get_config_store():  # not one that was replaced meanwhile
            with _lock:
                _state(store, _CATEGORY).apply(skill_id, enabled)


def tool_key(name: str) -> str:
    """The settings key of a tool's switch (as Settings -> Tools writes it)."""
    return f"tools.{name}.enabled"


def load_tool_switches() -> frozenset[str] | None:
    """Read the tool switches now (at boot), or None if still unknown."""
    from kazma_core.division_runtime import prime_division

    prime_division()
    return _read(_TOOL_CATEGORY).off


def _is_tool_enabled(name: str | None) -> bool | None:
    return not name or _read(_TOOL_CATEGORY).enabled(name)


def set_tool_enabled(name: str, enabled: bool, *, store: Any = None) -> None:
    """Save a tool's switch and update this process if it uses that store."""
    from kazma_core.config_store import get_config_store, peek_config_store

    store = store if store is not None else get_config_store()
    with _writes:
        store.set(tool_key(name), bool(enabled), category=_TOOL_CATEGORY)
        with _lock:
            if store is peek_config_store() or (_tools_source and _tools_source() is store):
                _state(store, _TOOL_CATEGORY).apply(name, enabled)


def note_skill_tool(name: str, skill_id: str) -> None:
    """Record which skill provides the tool *name* (the native loader)."""
    with _lock:
        _skill_of[name] = skill_id


def switched_off_reason(name: str, skill_id: str | None = None, *, calling: bool = False) -> str | None:
    """Keep unknown tools in the graph, but only let read-tier calls through."""
    skill = skill_id or _skill_of.get(name)
    skill_on = is_skill_enabled(skill)
    if skill_on is False:
        return (f"Tool '{name}' belongs to a skill that is switched off ({skill}). "
                "The operator can switch it on in Skills.")
    tool_on = _is_tool_enabled(name)
    if tool_on is False:
        return (f"Tool '{name}' is switched off. The operator can switch it on in "
                "Settings > Tools.")
    if calling and (skill_on is None or tool_on is None):
        from kazma_core.language_lock import operator_message
        from kazma_core.safety.hitl import TOOL_TIERS
        from kazma_core.safety.side_effects import READ_ONLY_ARGUMENTS

        if TOOL_TIERS.get(name) != "read" or name in READ_ONLY_ARGUMENTS:  # crawl_site can save pages
            return operator_message("skills.switches_refusal")
    return None


def offered(definitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*definitions* without the tools switched off now, by their skill or
    their own switch: the list a model call is given. The graph holds the
    list it was built with, so a switch applies at the next model call
    (blocking on a store's first read: callers on the loop use a thread).

    Host tools the bound space may not have are left out too (Spaces S1-20,
    ``spaces.tools.offered_here``)."""
    from kazma_core.spaces.tools import offered_here

    return offered_here([
        d for d in definitions or []
        if switched_off_reason(str(((d or {}).get("function") or {}).get("name") or "")) is None
    ])
