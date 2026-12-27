"""Daily release notices. Keep network calls and delivery outside the settings lock."""
from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from kazma_cli import update
from kazma_core import config_store, paths, version
from kazma_core.language_lock import operator_message
from kazma_core.settings_manager import SettingsManager

logger = logging.getLogger(__name__)
MODE = "notifications.update_watch"
_STATE = "system.update_watch"
_DAY = 86400


def _message(current, latest):
    # The image contains the source tree but neither git nor an installer marker.
    if paths.installed_project_root() is not None and update._install_root() is None:
        return operator_message("settings.update_image", current=current, latest=latest)
    return operator_message("settings.update_command", current=current, latest=latest, command=update._update_command())


_PARTS = (("Kazma", SettingsManager.check_updates, lambda: version.get_version(), update.is_newer, _message),)


def last_check(store=None):
    store = store or config_store.get_config_store()
    state = store.get(_STATE) if store.get(MODE, "all") != "off" else None
    items = []
    for name, _, installed, newer, _ in _PARTS:
        part = (state or {}).get(name, {})
        if part.get("latest") and newer(current := installed(), part["latest"]):
            items.append(dict(name=name, current=current, latest=part["latest"]))
    return {"items": items, "checked": (state or {}).get("checked", "")}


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
            if result.get("error"):
                state.pop("checked", None)
                state[name] = dict(prior, next=now + 3600)
                continue
            latest = result["latest_version"]
            state[name] = dict(prior, latest=latest, next=now + _DAY)
            state["checked"] = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M UTC")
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
