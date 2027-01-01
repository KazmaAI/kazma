"""Which destinations belong to the named service, and what to show on restore."""
from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from kazma_core.security.key_places import entry_place

logger = logging.getLogger(__name__)

_SHOWN = re.compile(r"^(?:base_url|url|(?:imap|pop|smtp)_host|endpoint|project_id|region|location|working_dir|cwd)$")


class VaultUnreadable(RuntimeError):
    """The vault can't be read now: which keys are held here, and for which address, isn't known."""

    def __init__(self) -> None:
        from kazma_core.config_store import _said

        super().__init__(_said("settings.restore_vault_unreadable",
                               "Kazma can't read its saved keys at the moment, so nothing was changed. Try again in a minute."))


def open_vault() -> Any:
    """This install's vault, None where it has none."""
    from kazma_core.security.vault import get_vault, vault_opens_later

    vault = get_vault()
    if vault is None and vault_opens_later():
        raise VaultUnreadable
    return vault


def remembered(name: str) -> str:
    """The digest of the address the key *name* was typed for, "" when none is known."""
    try:
        vault = open_vault()
        return vault.place_of(name) if vault is not None else ""
    except (sqlite3.Error, OSError) as exc:
        logger.warning("[restore] the address of a saved key could not be read", exc_info=True)
        raise VaultUnreadable from exc


def own_places(row: Mapping[str, Any]) -> frozenset[str]:
    """The fixed endpoints of this name. An account, project or region is part of the address."""
    from kazma_core.provider_endpoints import ENDPOINTS
    from kazma_core.providers import PROVIDER_PRESETS

    name = str(row.get("name") or "").strip().lower()
    urls = ["", *(url for _, url in ENDPOINTS.get(name, ()) if "{" not in url)]
    return frozenset(entry_place("providers.list", {"name": name, "base_url": url}) for url in urls if name in PROVIDER_PRESETS)


def built_in(row: Mapping[str, Any], place: str) -> bool:
    return place in own_places(row)


def cloud_host(row: Mapping[str, Any]) -> str:
    """The host of an Amazon or Google Cloud row, which names a region in place of an address. "" for any other row."""
    from kazma_core.provider_endpoints import FIELDS
    from kazma_core.providers import capabilities, is_vertex_key, vertex_key_base_url

    name = str(row.get("preset") or row.get("provider") or row.get("name") or "").strip().lower()
    style, region = capabilities(name).get("api_style"), str(row.get("region") or "").strip()
    if row.get("base_url"):
        return ""
    if style == "bedrock":
        return f"bedrock-runtime.{region}.amazonaws.com" if re.fullmatch(FIELDS["region"]["pattern"], region) else ""
    if not (is_vertex_key(name) or style == "google" and (row.get("project_id") or row.get("google_mode") == "vertex_ai")):
        return ""
    location = str(row.get("location") or ("global" if is_vertex_key(name) else "us-central1")).strip()
    project = str(row.get("project_id") or ("" if is_vertex_key(name) else "any-project"))
    return urlsplit(vertex_key_base_url(project, location)).hostname or ""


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
