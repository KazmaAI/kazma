"""Daily, read-only checks of public release lists."""
from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime

import httpx

from kazma_core import config_store
from kazma_core.observability.alert_catalog import UPDATE_WORDS
from kazma_core.settings_manager import SettingsManager, fetch_release
from kazma_core.version import get_base_version
from kazma_core.web_acquire.result import AcquisitionError

logger = logging.getLogger(__name__)
MODE = "notifications.update_watch"
_STATE = "system.update_watch"
_DAY = 86400


def _postgres():
    from kazma_core.db.backend import is_postgres
    from kazma_core.db.postgres_pool import get_postgres_pool

    if not is_postgres():
        return None
    pool = get_postgres_pool()
    if pool is None:
        raise RuntimeError("PostgreSQL pool unavailable")
    import psycopg

    try:
        with pool.connection(timeout=5) as conn:
            number = conn.info.server_version
    except psycopg.Error as exc:
        raise RuntimeError("PostgreSQL version unavailable") from exc
    return f"{number // 10000}.{number % 10000}"


def _number(value):
    if type(value) not in (str, int) or len(str(value)) > 4 or not str(value).isascii() or not str(value).isdigit():
        raise ValueError
    return int(value)


def _pg_release(current, fetch):
    response = fetch("https://www.postgresql.org/versions.json")
    if response.status_code != 200:
        raise ValueError
    rows = response.json()
    major, minor = map(int, current.split("."))
    if not isinstance(rows, list):
        raise ValueError
    row, = [r for r in rows if isinstance(r, dict) and str(r.get("major")) == str(major)]
    supported = row["supported"]
    date.fromisoformat(row["eolDate"])
    if type(supported) is not bool:
        raise ValueError
    value = row["latestMinor"]
    if isinstance(value, str):
        value = value.removeprefix(f"{major}.")
    latest = _number(value)
    if not supported:
        return "eol"
    return f"{major}.{latest}" if latest > minor else ""


def _kazma(fetch):
    result = SettingsManager.check_updates(fetch=fetch)
    if result.get("error"):
        raise ValueError
    latest = result["latest_version"] if result["update_available"] else ""
    return result["current_version"], latest


def _database(fetch):
    current = _postgres()
    return (current, _pg_release(current, fetch)) if current else ("", "")


_PARTS = (
    ("Kazma", _kazma, "kazma update"),
    ("PostgreSQL", _database, UPDATE_WORDS["postgres_help"]),
)


def last_check(store=None):
    state = (store or config_store.get_config_store()).get(_STATE)
    if not isinstance(state, dict):
        return {"items": [], "checked": ""}
    items = [state[name]["item"] for name, _, _ in _PARTS if state.get(name, {}).get("item")]
    # Kazma restarts after its own update: that line goes at once, not at the next check.
    items = [i for i in items if i["name"] != "Kazma" or i["current"].split("+")[0] == get_base_version()]
    return {"items": items, "checked": state.get("checked", "")}


def update_sweep(*, now=None, fetch=fetch_release):
    from kazma_core.observability import ops_alerts
    from kazma_core.observability.alert_catalog import entry_for

    store = config_store.get_config_store()
    if store.get(MODE, "all") == "off":
        return
    now = time.time() if now is None else now
    state = store.get(_STATE) or {}
    # A time further away than a day was written while the clock was wrong.
    due = [name for name, _, _ in _PARTS if not now < state.get(name, {}).get("next", 0) <= now + _DAY]
    if not due:
        return
    changes = {}
    for name, probe, how in _PARTS:
        if name not in due:
            continue
        prior = state.get(name, {})
        try:
            current, latest = probe(fetch)
        except (AcquisitionError, httpx.HTTPError, OSError, RuntimeError, ValueError, TypeError, KeyError, RecursionError):
            logger.debug("No release answer for %s", name)
            changes[name] = dict(prior, next=now + 3600, failed=True)
            continue
        part = changes[name] = {"next": now + _DAY}
        if latest:
            part["item"] = dict(name=name, current=current, latest=latest, how=how)
            part["told"] = prior.get("told") if prior.get("item", {}).get("latest") == latest else None

    lines = []

    def merge(saved):
        merged = dict(saved or {})
        for name, part in changes.items():
            if now < merged.get(name, {}).get("next", 0) <= now + _DAY:
                continue
            merged[name] = part
            item = part.get("item")
            if part.get("failed") or not item or part["told"] is not None:
                continue
            part["told"] = now
            target = UPDATE_WORDS["eol"] if item["latest"] == "eol" else item["latest"]
            label = UPDATE_WORDS.get(name, name)
            lines.append(f"{label} {item['current']} → {target} · {item['how']}")
        failed = any(merged[name].get("failed") for name, _, _ in _PARTS)
        merged["checked"] = "" if failed else datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M UTC")
        return merged

    if store.get(MODE, "all") == "off":
        return
    store.atomic_update(_STATE, merge, category="system")
    if lines:
        ops_alerts.alert("install.updates", entry_for("install.updates").title, "\n".join(lines), severity="info")
