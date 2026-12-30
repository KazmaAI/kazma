"""Backup helpers. The maintenance worker checks files only, never runs a probe."""

from __future__ import annotations

import logging
import os
import time
from concurrent.futures import Future

from kazma_core import host_programs
from kazma_core.db.pg_helpers import store_errors
from kazma_core.observability.alert_catalog import entry_for

logger = logging.getLogger(__name__)

STATE = "system.backups.programs"
PROGRAMS = ("restic", "rclone", "pg_dump", "pg_restore", "pg_basebackup")
_last_check = None


def _needed(name, store):
    from kazma_core.backup import encrypted_cloud, folder_copy, restic_repo, universal, wal_archive
    from kazma_core.db import backend, pg_backup

    if name == "pg_basebackup":
        return wal_archive.archive_set_up()
    if name.startswith("pg_"):
        if not backend.is_postgres():
            return False
        cfg = pg_backup.get_pg_backup_config()
        return cfg["enabled"] if cfg["retention"] is not None else None
    provider, remote, enabled = universal._universal_copy_settings(store)
    # The backup's best-effort readers swallow settings outages. Check before trusting them.
    store.get("backups.restic.remote")
    if name == "restic":
        encrypted_cloud.switched_on()
        store.get(folder_copy.ENABLED_KEY)
        return bool(restic_repo.configured_repos())
    return restic_repo.configured_repos().get("remote", "").startswith("rclone:") or (
        enabled and bool(remote) and not provider and not universal._plain_copy_refused())


def _present(name):
    from kazma_core.migration import pg_bridge

    if name == "pg_basebackup":  # WAL runs only the recorded installation's binary.
        return bool(pg_bridge._installed_tool(name))
    if host_programs.locate(name):
        return True
    if name.startswith("pg_"):
        if pg_bridge._installed_tool(name):
            return True
        if os.environ.get("KAZMA_DB_CONTAINER", "").strip() != pg_bridge.NO_CONTAINER:
            # Docker may supply the client. Its Windows finder can start docker --version.
            if host_programs.this_os() == "windows" or host_programs.locate("docker"):
                return None
    return False


def _title(key, lang):
    entry = entry_for(key)
    return entry.title_ar if lang == "ar" else entry.title


def words(name, lang, back=False):
    from kazma_ui.i18n import t

    key = f"program.back.{name}" if back else f"program.missing.{name}"
    title = f"{_title(key, lang)} — {name}"
    if back:
        return title, "", ""
    fix = "postgres" if name.startswith("pg_") else name
    return title, t(f"program.stops.{name}", lang), t(f"program.fix.{fix}", lang)


def copy_words(key, reason, title, detail):
    """Only known program names cross from a missing-tool error into the card."""
    from kazma_core.errors import tool_error_reason

    for name in PROGRAMS:
        if any(text in reason for text in (f"{name} is not installed", f"'{name}' not found on PATH",
                                           f"{name} not found on PATH", f"{name} not on PATH")):
            from kazma_ui.i18n import install_language, t

            lang = install_language()
            return t("program.failed", lang, name=name, what=_title(key, lang)), words(name, lang)[2]
    return title, tool_error_reason(detail)


def _notify(name, back):
    from kazma_core.observability.ops_alerts import alert
    from kazma_ui.i18n import install_language

    title, stops, fix = words(name, install_language(), back)
    receipt = Future()
    sent = alert(f"program.back.{name}" if back else f"program.missing.{name}", title,
                 "\n".join(filter(None, (stops, fix))), severity="success" if back else "warn",
                 cooldown_s=0, on_delivery=receipt.set_result)
    try:
        return sent and receipt.result(timeout=60) is not False
    except TimeoutError:
        logger.warning("[programs] uncertain alert delivery for %s", name)
        return True


def sweep(*, now=None):
    """First maintenance pass after each boot, then daily. One receipt per program."""
    global _last_check
    from kazma_core.config_store import get_config_store
    from kazma_core.observability.alerts import AlertDispatcher
    from kazma_core.observability.ops_alerts import UNDELIVERED_PREFIX

    now = time.time() if now is None else now
    if _last_check is not None and 0 <= now - _last_check < 86400:
        return
    try:
        store = get_config_store()
        state = store.get(STATE) or {}
    except store_errors() as exc:
        logger.warning("[programs] cannot read receipts (%s)", type(exc).__name__)
        return
    for name in PROGRAMS:
        try:
            needed = _needed(name, store)
            present = _present(name) if needed else None
        except (*store_errors(), KeyError, ImportError) as exc:
            logger.warning("[programs] cannot check %s (%s)", name, type(exc).__name__)
            continue
        old = state.get(name, {})
        if needed is not False and present is None:
            continue
        told = old.get("told", False)
        missing = not present if needed else told  # Switching off is not recovery.
        since = (old.get("since") or now) if needed and missing else None
        row = {"since": since, "told": missing}
        if row == old or (not old and since is None):
            continue
        # Reserve before sending. A crash leaves delivery uncertain. Only a refusal retries.
        store.atomic_update(STATE, lambda current, n=name, r=row: {**(current or {}), n: r})
        if since is None:
            AlertDispatcher.resolve_alerts_for_subsystem(f"{UNDELIVERED_PREFIX}program.missing.{name}")
        if missing != told and not _notify(name, present):
            retry = {"since": since, "told": told}
            store.atomic_update(STATE, lambda current, n=name, r=retry: {**current, n: r})
    _last_check = now
