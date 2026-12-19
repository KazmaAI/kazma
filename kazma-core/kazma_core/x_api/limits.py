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
            "cooldown_per_thread_s": (0, 86400), "min_target_followers": (0, 1_000_000),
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


def capacity(cfg: Any, account: Any, summoner: str = "") -> dict[str, dict]:
    from kazma_core.x_api.ai_budget import budget_status
    from kazma_core.x_api.ownership import x_tenant_id
    from kazma_core.x_api.publication_store import get_publication_store

    now = time.time()
    data = get_publication_store().capacity(
        tenant_id=x_tenant_id(), account_id=account.account_id, now=now, day=account.max_posts_per_day,
        month=account.max_posts_per_month, daily=cfg.max_replies_per_day,
        person=summoner, target=cfg.max_replies_per_target_per_day)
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
