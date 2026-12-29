"""Daily release notices. Keep network calls and delivery outside the settings lock."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from packaging.version import Version

from kazma_core import config_store, paths, version
from kazma_core.install_requirements import _install_python
from kazma_core.language_lock import operator_message
from kazma_core.settings_manager import SettingsManager
from kazma_core.spaces.row_work import install_statements

logger = logging.getLogger(__name__)
MODE = "notifications.update_watch"
_STATE = "system.update_watch"
_DAY = 86400


def _message(current, latest):
    news = f"\nhttps://github.com/KazmaAI/kazma/releases/tag/v{latest}"
    if os.environ.get("KUBERNETES_SERVICE_HOST") or any(Path(p).is_file() for p in ("/.dockerenv", "/run/.containerenv")):
        return operator_message("settings.update_image", current=current, latest=latest) + news
    # PowerShell never runs a quoted path: a space goes in the folder's line.
    here, name = os.path.split(sys.executable)
    folder = paths.installed_project_root() or here
    python = _install_python(folder)
    if os.path.isabs(python) or not re.fullmatch(r"[\w.\\/-]+", python):
        folder, python = here, name
    return (operator_message("settings.update_command", current=current, latest=latest)
            + f"{news}\n{folder}\n{os.path.join('.', python)} -m kazma_cli update")


@install_statements("The server version is shared by every space")
def _postgres():
    from kazma_core.db.availability import is_away
    from kazma_core.db.backend import is_postgres
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.db.postgres_pool import get_postgres_pool

    if not is_postgres() or is_away():
        return None
    try:
        pool = get_postgres_pool()
        if pool is None:
            return None
        with pool.connection(timeout=5) as conn:
            value = conn.execute("SHOW server_version_num").fetchone()["server_version_num"]
        if re.fullmatch(r"[1-9][0-9]{5}", str(value)):
            major, minor = divmod(int(value), 10000)
            return f"{major}.{minor}"
    except (*store_errors(), ImportError, KeyError):
        logger.debug("PostgreSQL version unavailable")
    return None


async def _versions():
    from kazma_core.http_tls import shared_ssl_context

    async with asyncio.timeout(10), httpx.AsyncClient(
        timeout=10, follow_redirects=False, verify=await asyncio.to_thread(shared_ssl_context)
    ) as client, client.stream("GET", "https://www.postgresql.org/versions.json") as response:
        if response.status_code != 200:
            raise ValueError
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > 524288:
                raise ValueError
            body.extend(chunk)
        return body


def _pg_newer(current, latest):
    major, minor = current.split(".")
    return (isinstance(latest, str) and latest.startswith(major + ".")
            and bool(re.fullmatch(r"[1-9][0-9]?[.][0-9]{1,4}", latest))
            and int(latest.split(".")[1]) > int(minor))


def _database():
    from kazma_core.eventloop import run_coroutine_sync

    current = _postgres()
    if not current:
        return None
    major = current.split(".")[0]
    try:
        rows = json.loads(run_coroutine_sync(_versions()))
        if not isinstance(rows, list):
            raise ValueError
        row, = [r for r in rows if isinstance(r, dict) and str(r.get("major")) == major]
        minor = str(row["latestMinor"]).removeprefix(major + ".")
        if type(row["supported"]) is not bool or not re.fullmatch(r"0|[1-9][0-9]{0,3}", minor):
            raise ValueError
        latest = f"{major}.{minor}"
        return dict(current_version=current, latest_version=latest,
                    update_available=_pg_newer(current, latest), ended=not row["supported"])
    except (httpx.HTTPError, ImportError, OSError, RuntimeError, KeyError, ValueError, TypeError):
        logger.debug("PostgreSQL release list unavailable")
        return None


def _pg_action(major):
    from kazma_core import guard_dependencies, postgres_service
    from kazma_core.db.backend import get_database_url

    address = get_database_url() or ""
    port = guard_dependencies._loopback_port(address)
    if port:
        record = postgres_service.read_record().get("postgres")
        if isinstance(record, dict) and record.get("port") == port and str(record.get("major")) == major:
            return "settings.pg_service"
        path = guard_dependencies._record_path()
        if path and any("database" in row.get("for", []) and port in row.get("ports", [])
                        for row in guard_dependencies._read_record(path)):
            return "settings.pg_compose"
    elif "://" in address:
        target = urlsplit(address)
        if target.hostname == "db" and target.port == 5432 and target.path == "/kazma":
            return "settings.pg_compose"
    return "settings.pg_external"


def _pg_message(current, latest):
    major = current.split(".")[0]
    if latest == major:
        return operator_message("settings.pg_ended", major=major)
    try:
        action = _pg_action(major)
    except (ValueError, TypeError, RuntimeError, OSError):
        action = "settings.pg_external"
    return operator_message("settings.pg_release", current=current, latest=latest) + "\n" + operator_message(action)


_PARTS = (
    ("Kazma", SettingsManager.check_updates, lambda: version.get_version(), SettingsManager.newer, _message),
    ("PostgreSQL", _database, _postgres, _pg_newer, _pg_message),
)


def _sound(part):
    if not isinstance(part, dict) or type(part.get("next", 0)) not in (int, float):
        return False
    deadline = part.get("next")
    if isinstance(deadline, float) and not math.isfinite(deadline):
        return False
    if "latest" not in part:
        return True  # a failed first check has only a retry time
    try:
        Version(part["latest"])
    except (ValueError, TypeError):
        return False
    return True


def _saved(state):
    """The saved state, without what isn't in the shape this file writes."""
    clean = dict(state) if isinstance(state, dict) else {}
    for name, *_ in _PARTS:
        if name not in clean or _sound(clean[name]):
            continue
        # A broken result needs a fresh check, not a second copy of the same notice.
        part = clean[name] if isinstance(clean[name], dict) else {}
        clean[name] = {k: part[k] for k in ("told", "told_end") if isinstance(part.get(k), str)}
    return clean


def _date(checked):
    if type(checked) is int:
        try:
            return datetime.fromtimestamp(checked, UTC).strftime("%Y-%m-%d %H:%M UTC")
        except (ValueError, OverflowError, OSError):
            return ""
    return ""


def last_check(store=None):
    store = store or config_store.get_config_store()
    state = {} if store.get(MODE, "all") == "off" else _saved(store.get(_STATE))
    items = []
    for name, _, installed, newer, _ in _PARTS:
        part = state.get(name, {})
        if not (latest := part.get("latest")) or not (current := installed()):
            continue
        if newer(current, latest):
            items.append(dict(name=name, current=current, latest=latest))
        if part.get("ended") == current.split(".")[0]:
            items.append(dict(name=name, ended=part["ended"]))
    # A date without a Kazma result would tell Settings the install is current.
    checked = _date(state.get("checked")) if state.get("failed") or state.get("Kazma", {}).get("latest") else ""
    return {"items": items, "failed": state.get("failed"),
            "checked": checked, "pg_checked": _date(state.get("PostgreSQL", {}).get("checked"))}


def update_sweep(*, now=None):
    from kazma_core.db.backend import is_postgres
    from kazma_core.observability import ops_alerts
    from kazma_core.observability.alert_catalog import entry_for

    store = config_store.get_config_store()
    if store.get(MODE, "all") == "off":
        return
    now = time.time() if now is None else now
    before = _saved(store.get(_STATE))
    # A deadline more than a day away came from a wrong clock.
    results = {name: check() for name, check, *_ in _PARTS
               if (name != "PostgreSQL" or is_postgres())
               and not now < before.get(name, {}).get("next", 0) <= now + _DAY}
    if not results or store.get(MODE, "all") == "off":
        return
    pending = {}

    def merge(saved):
        state = _saved(saved)
        for name, result in results.items():
            prior = state.get(name, {})
            if prior.get("next") != before.get(name, {}).get("next"):
                continue  # Another process completed this check.
            if result is None:
                state[name] = dict(prior, next=now + 3600)
                continue
            if name == "Kazma":
                state["checked"] = int(now)
                state["failed"] = bool(result.get("error"))
            if result.get("error"):
                state[name] = dict(prior, next=now + 3600)
                continue
            latest = result["latest_version"]
            ended = latest.split(".")[0] if result.get("ended") else None
            state[name] = dict(prior, latest=latest, next=now + _DAY, checked=int(now), ended=ended)
            if result["update_available"] and prior.get("told") != latest:
                pending[name, "latest"] = latest
            if ended and prior.get("told_end") != ended:
                pending[name, "ended"] = ended
        return state

    def handed_over(saved):
        state = _saved(saved)
        for (name, field), value in pending.items():
            if state.get(name, {}).get(field) == value:
                key = "told" if field == "latest" else "told_end"
                state[name] = {**state[name], key: value}
        return state

    store.atomic_update(_STATE, merge, category="system")
    if pending:
        # Kazma's part comes last: it ends with the command to run.
        lines = [msg(results[n]["current_version"], pending[n, field]) for n, *_, msg in reversed(_PARTS)
                 for field in ("ended", "latest") if (n, field) in pending]
        if ops_alerts.alert("install.updates", entry_for("install.updates").title, "\n".join(lines),
                            severity="info", cooldown_s=0, max_detail=1500):
            store.atomic_update(_STATE, handed_over, category="system")
