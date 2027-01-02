"""The address each kept key was typed for, remembered beside the key.

The settings hold the address of a model provider, an MCP server, a mail account, the proxy, speech or the embedding
service, and the vault holds its key. So the vault keeps the address's digest too, one per key
(``SecretVault.note_places``): it is still there when the settings are lost, and travels with every copy of the vault.

Written after a save on a page or by a tool (:func:`note_saved`), and once at a start for what the install held before
(:func:`note_at_start`). What a file brings (a settings restore, a move to another computer) writes none.

An address is what the service really uses: scheme, host, port and path, the account, project and region where that
service reads them, and for an MCP server started here its program, arguments, folder and variables.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

__all__ = ["ENTRIES", "GROUPS", "entry_place", "from_a_file", "group_of", "group_place", "note_at_start", "note_saved"]

logger = logging.getLogger(__name__)

#: The lists whose entries have an address, and the field that names an entry.
ENTRIES = {"providers.list": "name", "mcp.servers": "name", "email.accounts": "alias"}
_PROFILES = "models.saved."
#: The keys outside a list: the settings that make up their address, and the keys.
GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("llm.base_url",), ("llm.api_key",)),
    (("llm.gateway.url",), ("llm.gateway.api_key",)),
    (("embedding.provider", "embedding.base_url"), ("embedding.api_key",)),
    (("memory.backends.embedder.provider", "memory.backends.embedder.base_url"), ("memory.backends.embedder.api_key",)),
    (("memory.backends.graph.provider", "memory.backends.graph.url", "memory.backends.graph.user"),
     ("memory.backends.graph.password", "memory.backends.graph.api_key")),
    (("memory.backends.vector.provider", "memory.backends.vector.url"), ("memory.backends.vector.api_key",)),
    (("proxy.provider", "proxy.host", "proxy.port", "proxy.username"), ("proxy.password",)),
    (("voice.livekit.url",), ("voice.livekit.api_key", "voice.livekit.api_secret")),
    (("voice.stt.whose.nvidia_base_url",), ("voice.stt.nvidia.api_key",)),
    (("voice.stt.whose.old_key", "voice.stt.whose.nvidia_base_url"), ("voice.stt_api_key",)),
)
_MAIL_FIELDS = ("imap_host", "imap_port", "pop_host", "pop_port", "smtp_host", "smtp_port")
_FILES_ROWS: contextvars.ContextVar[bool] = contextvars.ContextVar("kazma_rows_of_a_file", default=False)


@contextlib.contextmanager
def from_a_file() -> Iterator[None]:
    """The settings saved inside come from a file: nobody typed a key for their addresses here."""
    token = _FILES_ROWS.set(True)
    try:
        yield
    finally:
        _FILES_ROWS.reset(token)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _stands_for_a_key(value: Any) -> bool:
    """A reference to a key, or its stars: no part of an address."""
    from kazma_core.config_store import is_masked_secret_placeholder, is_vault_ref

    return is_vault_ref(value) or is_masked_secret_placeholder(value)


def _address(value: Any) -> list[Any]:
    """A URL, a host or a port as two spellings of it compare; [] for none."""
    from kazma_core.security.url_credentials import _address_key, mask_url_credentials

    text = _text(value)
    if not text or re.search(r"[\\\s]", text):  # programs read a backslash in several ways
        return [text] if text else []
    scheme, host, port, path = _address_key(text if "://" in text else f"//{text}") or ("", "", None, "")
    query = _text(mask_url_credentials(text)).partition("#")[0].partition("?")[2]
    return [scheme, "localhost" if host in ("127.0.0.1", "::1") else host, port, path, query]


def _plain(fields: Any) -> list[tuple[str, str]]:
    """What a mapping says beside its keys, in order."""
    pairs = fields.items() if isinstance(fields, dict) else ()
    return sorted((str(name), _text(value)) for name, value in pairs if not _stands_for_a_key(value))


def _provider(row: Mapping[str, Any]) -> list[Any]:
    """Where a provider row's calls go (``provider_adapters``)."""
    from kazma_core.providers import capabilities, get_base_url, is_vertex_key

    preset = (_text(row.get("preset")) or _text(row.get("name"))).lower()
    address = _address(_text(row.get("base_url")) or get_base_url(preset)) or [preset]
    if len(address) > 1:
        address[3] = address[3].removesuffix("/v1")  # a client adds it by itself
    style = _text(capabilities(preset).get("api_style")) or "openai"
    project, region = _text(row.get("project_id")), _text(row.get("location"))
    if is_vertex_key(preset):
        address = [preset, project, region or "global"]
    elif style == "google" and (project or _text(row.get("google_mode")) == "vertex_ai"):
        address += [project, region or "us-central1"]
    elif style == "bedrock":
        address.append(_text(row.get("region")))
    return [style, address, _plain(row.get("secret_headers"))]


def _server(server: dict[str, Any]) -> list[Any]:
    """What an MCP server is: its address, or how it is started here."""
    from kazma_core.mcp.secrets import _get, _secret_paths, _set

    server = copy.deepcopy(server)
    words = [server.get(name) for name in ("command", "args")]
    server["command"] = [one for part in words if part for one in (part if isinstance(part, list) else [part])]
    for path in _secret_paths(server):
        if path[0] == "command" and _stands_for_a_key(_get(server, path)):
            _set(server, path, "")
    sign_in = _plain(server.get("auth"))
    if (_text(server.get("transport")) or "stdio") != "stdio":
        return [_address(server.get("url")), _plain(server.get("headers")), sign_in]
    folder = _text(server.get("working_dir")) or _text(server.get("cwd"))
    return [[str(one) for one in server["command"]], folder, _plain(server.get("env")), sign_in]


def _digest(place: list[Any]) -> str:
    return hashlib.sha256(json.dumps(place, ensure_ascii=False, default=str).encode("utf-8", "replace")).hexdigest()


def entry_place(key: str, entry: Mapping[str, Any]) -> str:
    """The address of *entry*, an entry of the list *key* or the model profile at *key*, as its digest."""
    if key == "mcp.servers":
        return _digest(_server(dict(entry)))
    if key == "email.accounts":
        return _digest([_text(entry.get(name)).lower() for name in ("type", "address")]
                       + [_address(entry.get(name)) for name in _MAIL_FIELDS])
    return _digest(_provider(entry if key in ENTRIES else {**entry, "name": entry.get("provider"), "preset": ""}))


def group_of(key: str) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """The :data:`GROUPS` line that *key* is an address or a key of."""
    return next((group for group in GROUPS if key in group[0] or key in group[1]), None)


def group_place(settings: Iterable[str], read: Callable[[str], Any]) -> str:
    """The address that *settings* make up, as its digest; *read* answers a setting."""
    return _digest([_address(read(name)) if name.endswith(("url", "host")) else _text(read(name)).lower()
                    for name in settings])


def _references(entry: dict[str, Any], own: str) -> list[str]:
    """The vault names under *own* that *entry* refers to."""
    names = re.findall(r'"vault://([^"\\]+)"', json.dumps(entry, ensure_ascii=False, default=str))
    return [name for name in names if name.startswith(own)]


def _entries(key: str, stored: Any) -> list[tuple[str, dict[str, Any]]]:
    """Each entry of the list at *key* (also one kept as JSON text) and its name."""
    if isinstance(stored, str):
        with contextlib.suppress(ValueError):
            stored = json.loads(stored)
    return [(name, entry) for entry in (stored if isinstance(stored, list) else ())
            if isinstance(entry, dict) and (name := _text(entry.get(ENTRIES[key])))]


def _places(store: Any, keys: Iterable[str], raw: Callable[[str], Any]) -> dict[str, str]:
    """Each vault name that the settings *keys* refer to, and its address now; *raw* answers a setting as it is stored."""
    from kazma_core.settings_validation import base_key

    found: dict[str, str] = {}

    def read(name: str) -> Any:
        return store.get(name) if (value := raw(name)) is None else value

    for key in keys:
        base = base_key(key)  # a space's own setting is ``tenant.<id>.<key>``, and so is its key in the vault
        space = key.removesuffix(base)
        if base in ENTRIES:
            for name, entry in _entries(base, raw(key)):
                own = ([f"email.account.{name}.{one}" for one in ("password", "refresh_token") if not space]
                       if base == "email.accounts" else _references(entry, f"cfg:{key}.{name}."))
                found.update(dict.fromkeys(own, entry_place(base, entry)))
        elif base.startswith(_PROFILES) and isinstance(profile := raw(key), dict):
            found.update(dict.fromkeys(_references(profile, f"cfg:{key}."), entry_place(base, profile)))
        for settings, held in GROUPS:
            if base in settings or base in held:
                found.update({f"cfg:{space}{one}": group_place([space + name for name in settings], read)
                              for one in held if raw(space + one) == f"vault://cfg:{space}{one}"})
    return found


def _with_keys(names: Iterable[str]) -> list[str]:
    """Those of the settings *names*, a space's own among them, that name a key or the address of one."""
    from kazma_core.settings_validation import base_key

    return [name for name in names if (base := base_key(name)) in ENTRIES or base.startswith(_PROFILES) or group_of(base)]


def note_saved(store: Any, keys: Iterable[str] | None) -> None:
    """After a save of the settings *keys*: remember where the keys that they name are used."""
    from kazma_core.security.vault import get_vault

    concerned = _with_keys(keys or ())
    if concerned and not _FILES_ROWS.get() and (places := _places(store, concerned, store._stored_raw)) and (vault := get_vault()) is not None:
        vault.note_places(places)


def note_at_start(store: Any) -> None:
    """Once per vault: remember it for the keys that the install and its spaces already hold.
    One reading decides. Again at the next start when it was empty, or while a key in it is not in the vault yet."""
    from kazma_core.config_store import vaulted_paths
    from kazma_core.security.vault import get_vault

    held = {name: value for rows in store.get_all().values() for name, value in rows.items()}
    keys = _with_keys(held)
    if held and (vault := get_vault()) is not None:
        vault.note_places(_places(store, keys, held.get), at_start=True, last=not any(vaulted_paths(key, held[key]) for key in keys))
