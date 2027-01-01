"""Which destinations belong to the named service, and what to show on restore."""
from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Mapping
from typing import Any

from kazma_core.security.key_places import entry_place

logger = logging.getLogger(__name__)

_SHOWN = re.compile(r"^(?:base_url|url|(?:imap|pop|smtp)_host|endpoint|project_id|region|location|working_dir|cwd)$")


def remembered(name: str) -> str:
    from kazma_core.security.vault import get_vault

    try:
        vault = get_vault()
        return vault.place_of(name) if vault is not None else ""
    except sqlite3.Error:
        logger.warning("[restore] could not read the saved key destination", exc_info=True)
        return ""


def built_in(row: Mapping[str, Any], place: str) -> bool:
    """Only fixed endpoints for this name. An account, project or region is part of the address."""
    from kazma_core.provider_endpoints import ENDPOINTS
    from kazma_core.providers import PROVIDER_PRESETS

    name = str(row.get("name") or "").strip().lower()
    urls = ["", *(url for _, url in ENDPOINTS.get(name, ()) if "{" not in url)]
    return name in PROVIDER_PRESETS and any(
        entry_place("providers.list", {"name": name, "base_url": url}) == place for url in urls)


def at_its_mail_service(account: Mapping[str, Any]) -> bool:
    return account.get("type") in ("gmail", "microsoft") and not any(
        value not in (None, "") for name, value in account.items() if str(name).endswith(("_host", "_port")))


def shown_address(entry: Mapping[str, Any], command: list[str]) -> str:
    from kazma_core.mcp.secrets import redacted_argv
    from kazma_core.providers import get_base_url
    from kazma_core.security.url_credentials import display_address

    parts = [display_address(str(value)) for name, value in entry.items()
             if _SHOWN.search(str(name)) and value and isinstance(value, (str, int))]
    if not entry.get("base_url") and not command and entry.get("name"):
        parts.insert(0, get_base_url(str(entry.get("preset") or entry["name"]).lower()))
    return ", ".join(dict.fromkeys(filter(None, [*parts, " ".join(redacted_argv(command))])))
