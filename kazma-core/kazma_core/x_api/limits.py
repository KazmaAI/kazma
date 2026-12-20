"""Ranges and current reservation pressure for X settings and reply admission."""
from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

CONFIRMED = "connectors.x.reply.confirmed_limits"
LEGACY = {"max_posts_per_day": 50, "max_posts_per_month": 500, "max_replies_per_target_per_day": 10}


def ranges(unrestricted: bool) -> dict[str, tuple[int, int]]:
    daily = 500 if unrestricted else 50
    return {"max_posts_per_day": (1, daily), "max_posts_per_month": (1, 15000 if unrestricted else 500),
            "max_replies_per_day": (0, daily), "max_replies_per_target_per_day": (0, daily),
            "max_replies_per_thread": (0, daily), "cooldown_per_thread_s": (0, 86400), "min_target_followers": (0, 1_000_000),
            "poll_interval_s": (60, 3600)}


def confirmed() -> dict[str, int]:
    from kazma_core.config_store import get_config_store
    from kazma_core.x_api.ownership import x_config_key

    raw = get_config_store().get(x_config_key(CONFIRMED))
    return raw if isinstance(raw, dict) else {}


def ceiling(field: str, maximum: int, saved: dict[str, int]) -> int:
    # Values an old client silently clamped must never take effect merely on upgrade.
    allowed = saved.get(field)
    legacy = LEGACY[field]
    return min(maximum, max(legacy, allowed if type(allowed) is int else legacy))


PINS = "connectors.x.reply.summoner_ids"
THREAD_LIMIT = "connectors.x.reply.max_replies_per_thread"


def _pins() -> dict:
    from kazma_core.config_store import get_config_store
    from kazma_core.x_api.ownership import x_config_key

    pins = get_config_store().get(x_config_key(PINS), {})
    if not isinstance(pins, dict):
        raise ValueError("Invalid trusted X identities")
    return pins


def mismatches(cfg: Any, account_id: str) -> list[str]:
    saved = _pins().get(account_id, {})
    return [name for name in cfg.summoners if saved.get(name, {}).get("changed")]


def listed(cfg: Any, handle: str, facts: dict, *, observe: bool = False) -> bool:
    """Only an inbound X observation may pin the account-specific recipient digest."""
    from kazma_core.config_store import get_config_store
    from kazma_core.x_api.ownership import x_config_key

    if not cfg.is_trusted_summoner(handle):
        return False
    account, recipient = facts.get("account_id"), facts.get("recipient")
    if not account or not recipient:
        return False
    name = handle.lower().lstrip("@")
    old = _pins().get(account, {}).get(name, {})
    if observe and (not old or (old.get("recipient") != recipient) != bool(old.get("changed"))):
        def bind(current):
            current = current or {}
            handles = current.get(account, {})
            original = handles.get(name, {}).get("recipient", recipient)
            pin = {"recipient": original, "changed": original != recipient}
            return {**current, account: {**handles, name: pin}}

        saved = get_config_store().atomic_update(x_config_key(PINS), bind, category="connectors")
        old = saved[account][name]
    return old.get("recipient") == recipient and not old.get("changed")


def capacity(cfg: Any, account: Any, summoner: str = "", *, exempt: bool = False) -> dict[str, dict]:
    from kazma_core.x_api.ai_budget import budget_status
    from kazma_core.x_api.ownership import x_tenant_id
    from kazma_core.x_api.publication_store import get_publication_store

    now = time.time()
    data = get_publication_store().capacity(
        tenant_id=x_tenant_id(), account_id=account.account_id, now=now, day=account.max_posts_per_day,
        month=account.max_posts_per_month, daily=0 if exempt else cfg.max_replies_per_day,
        person=summoner, target=0 if exempt else cfg.max_replies_per_target_per_day)
    budget = budget_status()
    for code, scope, name, key, needed in (
        ("models", "usage", "calls", "max_daily_calls", 1),
        ("tokens", "usage", "reserved_output_tokens", "max_daily_output_tokens", 1800),
        ("reads", "read_usage", "calls", "max_daily_reads", 1),
    ):
        used, limit = budget[scope].get(name, 0), budget["limits"][key]
        data[code] = {"used": used, "reserved": 0, "limit": limit,
                      "next": (now // 86400 + 1) * 86400 if used + needed > limit else 0}
    return data
