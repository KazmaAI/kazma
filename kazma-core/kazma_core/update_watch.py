"""Daily release notices. Keep network calls and delivery outside the settings lock."""
from __future__ import annotations

import logging
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from kazma_core import config_store, paths, version
from kazma_core.install_requirements import _install_python
from kazma_core.language_lock import operator_message
from kazma_core.settings_manager import SettingsManager

logger = logging.getLogger(__name__)
MODE = "notifications.update_watch"
_STATE = "system.update_watch"
_DAY = 86400


def _message(current, latest):
    container = (os.environ.get("KUBERNETES_SERVICE_HOST") or Path("/.dockerenv").is_file()
                 or Path("/run/.containerenv").is_file())
    news = f"\nhttps://github.com/KazmaAI/kazma/releases/tag/v{latest}"
    if container:
        return operator_message("settings.update_image", current=current, latest=latest) + news
    # PowerShell never runs a quoted path: a space goes in the folder's line.
    here, name = os.path.split(sys.executable)
    folder = paths.installed_project_root() or here
    python = _install_python(folder)
    if os.path.isabs(python) or not re.fullmatch(r"[\w.\\/-]+", python):
        folder, python = here, name
    return (operator_message("settings.update_command", current=current, latest=latest)
            + f"{news}\n{folder}\n{os.path.join('.', python)} -m kazma_cli update")


_PARTS = (("Kazma", SettingsManager.check_updates, lambda: version.get_version(), SettingsManager.newer, _message),)


def last_check(store=None):
    store = store or config_store.get_config_store()
    state = {} if store.get(MODE, "all") == "off" else store.get(_STATE) or {}
    items = []
    for name, _, installed, newer, _ in _PARTS:
        part = state.get(name, {})
        if part.get("latest") and newer(current := installed(), part["latest"]):
            items.append(dict(name=name, current=current, latest=part["latest"]))
    return {"items": items, "checked": state.get("checked", ""), "failed": state.get("failed")}


def update_sweep(*, now=None):
    from kazma_core.observability import ops_alerts
    from kazma_core.observability.alert_catalog import entry_for

    store = config_store.get_config_store()
    if store.get(MODE, "all") == "off":
        return
    now = time.time() if now is None else now
    before = store.get(_STATE) or {}
    # A deadline more than a day away came from a wrong clock.
    results = {name: check() for name, check, *_ in _PARTS
               if not now < before.get(name, {}).get("next", 0) <= now + _DAY}
    if not results or store.get(MODE, "all") == "off":
        return
    pending = {}

    def merge(saved):
        state = dict(saved or {})
        for name, result in results.items():
            prior = state.get(name, {})
            if prior.get("next") != before.get(name, {}).get("next"):
                continue  # Another process completed this check.
            state["checked"] = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M UTC")
            state["failed"] = bool(result.get("error"))
            if state["failed"]:
                state[name] = dict(prior, next=now + 3600)
                continue
            latest = result["latest_version"]
            state[name] = dict(prior, latest=latest, next=now + _DAY)
            if result["update_available"] and prior.get("told") != latest:
                pending[name] = latest
        return state

    def handed_over(saved):
        state = dict(saved or {})
        for name, latest in pending.items():
            if state.get(name, {}).get("latest") == latest:
                state[name] = dict(state[name], told=latest)
        return state

    store.atomic_update(_STATE, merge, category="system")
    if pending:
        lines = [msg(results[n]["current_version"], pending[n]) for n, *_, msg in _PARTS if n in pending]
        if ops_alerts.alert("install.updates", entry_for("install.updates").title, "\n".join(lines),
                            severity="info", cooldown_s=0):
            store.atomic_update(_STATE, handed_over, category="system")
