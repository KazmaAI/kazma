"""An MCP server's credentials live in the vault; its configuration holds pointers.

An MCP server gets its credentials from its configuration: an environment
variable (``BRAVE_API_KEY``), an ``auth`` value (an env var, a command-line
argument, a header), a bearer token, a header, a flag in its command
(``--api-key=...``, as Stripe documents it), a password in its URL. Until
2026-09-30 each was written as typed into ``kazma.yaml`` -- a tracked file in
the install's checkout -- and into the settings database, the MCP list APIs
returned them, and an argument-style key was logged with the command that
started the server.

* :func:`externalize` -- every write in :mod:`kazma_core.mcp_servers_store`
  runs it: a secret goes to the vault (``cfg:mcp.servers.<server>.<field>``,
  install-scoped because MCP servers connect at boot with no tenant) and the
  configuration keeps a ``vault://`` pointer. A masked value posted back
  (``****``) or an empty one keeps what is stored.
* :func:`resolve` -- both MCP clients run it right before they start or
  connect a server. A pointer the vault cannot answer stops that server with
  an error naming the field; a pointer is never handed on as the value. Only
  an MCP server's own pointer (``cfg:mcp.servers.``) is ever read: one naming
  any other secret is refused on save and never resolved (2026-12: a pointer
  to the install's provider key, typed as a server's key, went to the server).
* :func:`masked` -- what an API or a page shows.
* :func:`forget` -- a deleted server's secrets leave the vault.
* :func:`redacted_argv` / :func:`redacted_url` -- as a log line may print them.

A secret is an ``env`` entry whose name reads as a credential (the rule every
setting follows, :func:`~kazma_core.config_store.is_sensitive_config_key`, and
any name ending in ``_KEY``) or whose value is a URL with a password;
``auth.value`` and ``auth.token``; a header whose name reads as one; the value
of a command flag whose name reads as one; a password in a URL; any env value,
header value or command argument shaped like a token
(``security.token_shapes``). ``tests/test_mcp_secrets.py``.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import json
import logging
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote, quote_plus, unquote, unquote_plus

__all__ = [
    "MASK",
    "MCPSecretUnavailable",
    "ReplyMask",
    "externalize",
    "forget",
    "has_plaintext_secret",
    "masked",
    "redacted_argv",
    "redacted_url",
    "resolve",
    "secret_values",
    "stdio_command",
    "unmatched_key",
]

logger = logging.getLogger(__name__)

MASK = "****"
# Credential names the settings rule does not read as one on their own.
_EXTRA_SECRET_NAMES = frozenset({"key", "pat", "auth", "authorization", "proxy_authorization", "cookie"})
# The last part of a path to a ``--flag=value`` argument: its value.
_FLAG_VALUE = "="

FieldPath = tuple[str | int, ...]

_warned_no_vault = False


class MCPSecretUnavailable(RuntimeError):
    """A server's secret is a vault pointer the vault could not answer."""


def _secret_name(name: str) -> bool:
    """A credential's name: the settings rule, a few names it does not read
    as one, or any name ending in ``_KEY`` (``OPENAI_KEY``, ``NOTION_KEY``,
    ``--license-key``): an MCP server's environment, header or flag of that
    shape holds a key. Until 2026-11-15 those stayed plaintext in kazma.yaml
    and the settings, and every MCP list showed them."""
    from kazma_core.config_store import is_sensitive_config_key
    from kazma_core.security.config_mask import env_name_is_secret

    lowered = str(name).strip().lower().replace("-", "_")
    return bool(lowered) and (lowered in _EXTRA_SECRET_NAMES or is_sensitive_config_key(lowered)
                              or env_name_is_secret(lowered.upper()))


def _url_has_password(value: Any) -> bool:
    from kazma_core.security.url_credentials import url_has_credentials

    return url_has_credentials(value)


def _holds_token(value: Any) -> bool:
    """A value shaped like a credential whatever its name
    (``security.token_shapes``): ``--header "Authorization: Bearer ..."``
    in a server's command, a ``ghp_`` token in an oddly named env entry."""
    from kazma_core.security.token_shapes import has_token

    return isinstance(value, str) and has_token(value)


def _is_ref(value: Any) -> bool:
    from kazma_core.config_store import is_vault_ref

    return is_vault_ref(value)


class _CommandSecret(str):
    """A vault value remains a secret after resolution, even under a generic flag."""
    inline: bool


def _command_paths(command: list[Any]) -> list[FieldPath]:
    paths: list[FieldPath] = []
    value_next = False
    for i, arg in enumerate(command):
        if not isinstance(arg, str):
            value_next = False
            continue
        if isinstance(arg, _CommandSecret):
            paths.append(("command", i, _FLAG_VALUE) if arg.inline else ("command", i))
            value_next = False
            continue
        if value_next:
            value_next = False
            if not arg.startswith("-"):
                paths.append(("command", i))
                continue
        if arg.startswith("-"):
            flag, sep, _value = arg.partition("=")
            if _secret_name(flag.lstrip("-")) or (sep and (
                _value == MASK or _is_ref(_value) or _url_has_password(_value) or _holds_token(_value)
            )):
                if sep:
                    paths.append(("command", i, _FLAG_VALUE))
                else:
                    value_next = True
        elif arg == MASK or _is_ref(arg) or _url_has_password(arg) or _holds_token(arg):
            paths.append(("command", i))
    return paths


def _secret_paths(server: dict[str, Any]) -> list[FieldPath]:
    """Where *server* keeps a secret, or a pointer to one."""
    paths: list[FieldPath] = []
    env = server.get("env")
    if isinstance(env, dict):
        for key, value in env.items():
            if isinstance(key, str) and (_secret_name(key) or _url_has_password(value) or _is_ref(value)
                                         or _holds_token(value) or value == MASK):
                paths.append(("env", key))
    auth = server.get("auth")
    if isinstance(auth, dict):
        paths.extend(("auth", field) for field in ("value", "token") if field in auth)
    headers = server.get("headers")
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and (_secret_name(key) or _is_ref(value) or _holds_token(value)):
                paths.append(("headers", key))
    command = server.get("command")
    if isinstance(command, list):
        paths.extend(_command_paths(command))
    if _url_has_password(server.get("url")) or _is_ref(server.get("url")):
        paths.append(("url",))
    return paths


def _get(node: Any, path: FieldPath) -> Any:
    for part in path:
        if part == _FLAG_VALUE:
            return node.partition("=")[2] if isinstance(node, str) else None
        if isinstance(part, int):
            if not isinstance(node, list) or part >= len(node):
                return None
            node = node[part]
        else:
            if not isinstance(node, dict):
                return None
            node = node.get(part)
    return node


def _set(root: dict[str, Any], path: FieldPath, value: Any) -> None:
    if path[-1] == _FLAG_VALUE:
        container = _get(root, path[:-2])
        flag = str(container[path[-2]]).partition("=")[0]
        container[path[-2]] = f"{flag}={value}"
        return
    node: Any = root
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value


#: The settings name every MCP server's secrets are kept under; the vault
#: names them ``cfg:`` + this, which the agent's vault tools refuse as
#: Kazma's own (:func:`kazma_core.security.vault.is_kazma_owned_secret`).
_SERVERS_KEY = "mcp.servers."


def _setting_key(server_name: str, path: FieldPath) -> str:
    """The settings name a server's secret is kept under (``cfg:`` + this in the vault)."""
    return _SERVERS_KEY + server_name + "." + ".".join(str(p) for p in path if p != _FLAG_VALUE)


def _own_ref(server_name: str, path: FieldPath) -> str:
    from kazma_core.config_store import _vault_ref_for_key

    return _vault_ref_for_key(_setting_key(server_name, path))


def _vault_name_of(ref: str) -> str:
    from kazma_core.config_store import _VAULT_REF_PREFIX

    return ref[len(_VAULT_REF_PREFIX):]


def _servers_pointer(ref: Any) -> bool:
    """True when *ref* is a pointer to an MCP server's secret
    (``vault://cfg:mcp.servers.<server>.<field>``, what :func:`externalize`
    writes): the only pointers a server's configuration may hold.

    Anything else -- ``vault://cfg:llm.api_key``, a mail token, another
    space's secret -- was never written by this module, and resolving it
    would hand that secret to the server as its key: to a remote server's
    address, or to a command's environment (2026-12)."""
    from kazma_core.config_store import _vault_entry_name

    return _is_ref(ref) and _vault_name_of(ref).startswith(_vault_entry_name(_SERVERS_KEY))


def _read_ref(ref: str, vault: Any) -> str | None:
    """The secret an MCP server's pointer names; None for a pointer that is
    not an MCP server's (:func:`_servers_pointer`), with a WARNING."""
    if not _servers_pointer(ref):
        logger.warning("[MCP] a server's configuration holds a vault pointer that is not an "
                       "MCP server's own secret; it is not read")
        return None
    from kazma_core.security.vault import retrieve_scoped

    return retrieve_scoped(_vault_name_of(ref), vault)


def _vault() -> Any:
    from kazma_core.config_store import _try_get_vault

    return _try_get_vault()


def unmatched_key() -> Exception:
    """The refusal of a hidden key (``****``) Kazma can't tell the saved value of."""
    from kazma_core.config_store import _said
    from kazma_core.settings_validation import SettingRejected

    return SettingRejected(_said("settings.mcp_key_retype", "Kazma could not match a hidden key (****) to the "
                                 "saved one. Enter that key again."))


def _stored_places(command: Any, previous: Any) -> dict[FieldPath, FieldPath]:
    """Where each secret of an edited *command* stands in the stored one: found by its
    option (``--api-key``), never by its position, which every argument put in or taken
    out before it moves. An option with another number of secrets than before is left out."""
    def by_option(args: Any) -> dict[tuple[int, str], list[FieldPath]]:
        found: dict[tuple[int, str], list[FieldPath]] = {}
        for path in _command_paths(args) if isinstance(args, list) else []:
            i = int(path[1])
            option = str(args[i]).partition("=")[0] if len(path) == 3 else str(args[i - 1]) if i else ""
            if len(path) == 2 and (not option.startswith("-") or "=" in option):
                option = ""  # an argument of its own, no option's value
            found.setdefault((len(path), option), []).append(path)
        return found

    stored = by_option(previous)
    return {new: old for option, places in by_option(command).items()
            if len(places) == len(stored.get(option, ()))
            for new, old in zip(places, stored[option], strict=True)}


def externalize(server: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """*server* with its secrets in the vault and pointers in their place.

    *previous* is what is stored for the same server now (pointers
    unresolved): a masked (``****``) or empty secret keeps it, one in the command
    by its option (:func:`_stored_places`); a masked one with no match is
    refused, never guessed. Without a vault
    a secret stays as it is, with one warning; a pointer to another server's
    secret (a copied configuration) is copied to this server's own name.

    A pointer to any other secret (:func:`_servers_pointer`) is refused,
    ``ForeignVaultPointer`` (a ``ValueError``: the routes answer it as a
    refusal); one already stored (*previous* holds it) is dropped, with a
    WARNING. Copied, it would have made an install secret this server's key.
    """
    from kazma_core.config_store import (
        ForeignVaultPointer,
        _store_config_secret,
        _vault_entry_name,
        is_masked_secret_placeholder,
    )

    global _warned_no_vault
    out = copy.deepcopy(server)
    name = str(out.get("name") or "").strip()
    if not name:
        return out
    vault: Any = None
    places = _stored_places(out.get("command"), (previous or {}).get("command"))
    moved = {ref: "" for new, old in places.items()
             if (ref := _get(previous, old)) != _own_ref(name, new) and _servers_pointer(ref)}
    if moved and (vault := _vault()) is not None:
        # Read before the first write below: a moved key's new name is often another's old one.
        moved = {ref: _read_ref(ref, vault) or "" for ref in moved}
    lost = [ref for ref, secret in moved.items() if vault is not None and not secret]
    for path in _secret_paths(out):
        value = _get(out, path)
        own = _own_ref(name, path)
        if value == own:
            continue
        if not isinstance(value, str) or not value or is_masked_secret_placeholder(value):
            at = places.get(path) if path[0] == "command" else path
            if previous and value and (at is None or not _get(previous, at) or _get(previous, at) in lost):
                raise unmatched_key()
            kept = _get(previous, at) if previous and at else None
            if not (isinstance(kept, str) and kept and not is_masked_secret_placeholder(kept)):
                _set(out, path, "")  # never store the stars
                continue
            value = kept
            if value == own:
                _set(out, path, own)
                continue
        if _is_ref(value) and not _servers_pointer(value):
            if previous is None or value != _get(previous, path):
                logger.warning("[MCP] refused a vault pointer in server %r that is not an MCP "
                               "server's own secret", name)
                raise ForeignVaultPointer()
            logger.warning("[MCP] server %r held a vault pointer that is not an MCP server's own "
                           "secret; it is dropped, never read", name)
            _set(out, path, "")
            continue
        if vault is None and not moved:  # with moved keys it was asked above, once for the whole save
            vault = _vault()
        if vault is None:
            _set(out, path, value)
            if not _warned_no_vault:
                _warned_no_vault = True
                logger.warning(
                    "[MCP] The vault is unavailable, so MCP server secrets stay in "
                    "kazma.yaml and the settings database as typed. Set "
                    "KAZMA_VAULT_KEY to keep them in the vault."
                )
            continue
        if _is_ref(value):
            secret = moved.get(value) or _read_ref(value, vault)
            if secret is None:
                _set(out, path, value)  # connecting names the missing field
                continue
            value = secret
        _store_config_secret(vault, _vault_entry_name(_setting_key(name, path)), str(value))
        _set(out, path, own)
    return out


def has_plaintext_secret(server: dict[str, Any]) -> bool:
    """True when *server* holds a secret as typed rather than as a pointer."""
    from kazma_core.config_store import is_masked_secret_placeholder

    for path in _secret_paths(server):
        value = _get(server, path)
        if isinstance(value, str) and value and not _is_ref(value) and not is_masked_secret_placeholder(value):
            return True
    return False


def resolve(server: dict[str, Any]) -> dict[str, Any]:
    """*server* with every vault pointer replaced by its secret.

    Raises :class:`MCPSecretUnavailable`, naming the server and the field,
    when the vault cannot answer, and for a pointer that is not an MCP
    server's own secret (:func:`_servers_pointer`): that one is never read,
    so no other secret ever reaches a server. A server with no pointer comes
    back as it is.
    """
    refs = [path for path in _secret_paths(server) if _is_ref(_get(server, path))]
    if not refs:
        return server
    out = copy.deepcopy(server)
    vault = _vault()
    name = str(out.get("name") or "unnamed")
    for path in refs:
        field = ".".join(str(p) for p in path if p != _FLAG_VALUE)
        if not _servers_pointer(_get(out, path)):
            logger.warning("[MCP] server %r: its %s names a vault secret that is not an MCP "
                           "server's own; the server is not started with it", name, field)
            from kazma_core.config_store import _said

            raise MCPSecretUnavailable(_said(
                "settings.mcp_foreign_pointer",
                "MCP server '{server}': its field '{field}' names a secret in Kazma's vault that is "
                "not one of the MCP servers' own, so it is not sent. Enter the key itself.",
                server=name, field=field,
            ))
        secret = _read_ref(_get(out, path), vault) if vault is not None else None
        if secret is None:
            raise MCPSecretUnavailable(
                f"MCP server '{name}': its {field} is kept in Kazma's vault, which "
                "could not answer (is KAZMA_VAULT_KEY set for this server?)"
            )
        _set(out, path, secret)
        if path[0] == "command":
            arg = _CommandSecret(out["command"][path[1]])
            arg.inline = len(path) == 3
            out["command"][path[1]] = arg
    return out


def stdio_command(cfg: dict[str, Any]) -> list[str]:
    """The resolved command and its argument authentication for both Start and Test."""
    command = list(cfg["command"])
    auth = cfg.get("auth") or {}
    if auth.get("type") == "arg" and auth.get("name") and auth.get("value"):
        command[1:1] = [auth["name"], auth["value"]]
    return command


def secret_values(server: dict[str, Any]) -> tuple[str, ...]:
    """The secret values a resolved *server* holds (what a log line must not print)."""
    values = (_get(server, path) for path in _secret_paths(server))
    return tuple(v for v in values if isinstance(v, str) and v and not _is_ref(v))


#: What a header, or a command that carries one, writes before its credential.
_SCHEME = re.compile(r"(?:[\w-]{1,60}:\s*)?(basic|bearer|token|api-?key)\s+", re.IGNORECASE)
#: A name that ends so says which thing is meant; answers name that thing.
_OPEN_NAMES = ("project_key", "public_key", "primary_key", "sort_key")


def _credentials(value: str) -> Iterator[str]:
    """Include the credential on its own when a server receives a header or URL."""
    from kazma_core.security.url_credentials import _QUERY_PASSWORD, _match, _password_span

    value = value.strip()
    while scheme := _SCHEME.match(value):
        value = value[scheme.end():]
        if scheme[1].lower() == "basic":
            with contextlib.suppress(ValueError):
                yield base64.b64decode(value, validate=True).decode().partition(":")[2]
    yield value
    if url := _match(value):
        if span := _password_span(url["authority"]):
            password = url["authority"][slice(*span)]
            yield password
            yield unquote(password)
        for pair in _QUERY_PASSWORD.finditer(url["rest"]):
            yield pair["value"]
            yield unquote_plus(pair["value"])


class ReplyMask:
    """The credentials of one connection, including their common wire spellings."""

    def __init__(self, server: dict[str, Any] | None = None, *, headers: dict | None = None,
                 env: dict | None = None) -> None:
        sent = {k: v for k, v in (headers or env or {}).items()
                if not str(k).lower().replace("-", "_").endswith(_OPEN_NAMES)}
        server = server or {}
        auth = server.get("auth") or {}
        if headers is not None:
            server = {"headers": sent, "url": server.get("url"),
                      "auth": auth if auth.get("type") == "header" else {}}
        elif env is not None:
            server = {"env": sent, "command": server.get("command"),
                      "auth": auth if auth.get("type") in ("env", "arg") else {}}
        # A plain word that also stands openly in these settings (a user, a database) is no secret.
        shown = json.dumps(masked(server), ensure_ascii=False, default=str)
        forms: dict[str, bool] = {}
        for raw in secret_values(server):
            for value in _credentials(raw):
                if not value or (value.isalpha() and len(value) < 16
                                 and re.search(rf"(?<!\w){value}(?!\w)", shown)):
                    continue
                in_json = json.dumps(value)[1:-1]
                for form in (value, in_json, in_json.replace("/", "\\/"), json.dumps(value, ensure_ascii=False)[1:-1],
                             quote(value), quote(value, safe=""), quote_plus(value)):
                    forms[form] = len(value) < 6 and forms.get(form, True)
        self._forms = sorted(forms.items(), key=lambda item: -len(item[0]))
        self.whole: dict[str, str] = {}  # an address or a name as shown, and as the server wrote it

    def text(self, text: str) -> str:
        for value, short in self._forms:
            if not short:
                text = text.replace(value, MASK)
            elif value in text:
                text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", MASK, text)
        return text

    def __call__(self, data: Any) -> Any:
        """Mask decoded strings before formatting or caching a JSON-RPC result."""
        if not self._forms:
            return data
        if isinstance(data, str):
            shown = self.text(data)
            if shown != data and len(data) < 2000:
                self.whole[shown] = data if self.whole.get(shown, data) == data else shown
                if len(self.whole) > 1000:
                    del self.whole[next(iter(self.whole))]
            return shown
        if isinstance(data, dict):
            return {self.text(k): self(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self(item) for item in data]
        return data

    def tools(self, data: Any) -> Any:
        """A ``tools/list`` result: a call needs the names and the choices as they are."""
        if isinstance(data, dict):
            return {k: v if k in ("name", "required", "enum") and not isinstance(v, dict) else self.tools(v)
                    for k, v in data.items()}
        return [self.tools(item) for item in data] if isinstance(data, list) else self(data)


def masked(server: dict[str, Any]) -> dict[str, Any]:
    """*server* as a page or an API shows it: every secret ``****``."""
    from kazma_core.security.url_credentials import mask_url_credentials

    paths = _secret_paths(server)
    if not paths:
        return server
    out = copy.deepcopy(server)
    for path in paths:
        value = _get(out, path)
        if not value:
            continue
        if isinstance(value, str) and not _is_ref(value) and _url_has_password(value):
            _set(out, path, mask_url_credentials(value))
        else:
            _set(out, path, MASK)
    return out


def forget(server: dict[str, Any]) -> int:
    """Remove *server*'s own secrets from the vault; the number removed."""
    from kazma_core.config_store import _vault_entry_name

    name = str(server.get("name") or "").strip()
    vault = _vault() if name else None
    if vault is None:
        return 0
    removed = 0
    for path in _secret_paths(server):
        if _get(server, path) == _own_ref(name, path):
            try:
                removed += bool(vault.delete(_vault_entry_name(_setting_key(name, path))))
            except Exception:  # noqa: BLE001 -- a stale secret is not worth failing a delete
                logger.warning(
                    "[MCP] Could not remove a secret of deleted server '%s' from the vault",
                    name, exc_info=True,
                )
    return removed


def redacted_url(url: Any) -> Any:
    """*url* with any password masked."""
    from kazma_core.security.url_credentials import mask_url_credentials

    return mask_url_credentials(url)


def redacted_argv(argv: list[Any], secrets: tuple[str, ...] = ()) -> list[str]:
    """*argv* as a log line may print it.

    Masks each of *secrets* wherever it appears, the value of a flag named
    like a credential (``--api-key=...``, ``--token ...``), and URL passwords.
    """
    out: list[str] = []
    known = tuple(s for s in secrets if s)
    hidden = {path[1] for path in _command_paths([str(a) for a in argv]) if len(path) == 2}
    for i, raw in enumerate(argv):
        arg = str(raw)
        if i in hidden:
            out.append(MASK)
            continue
        for secret in known:
            arg = arg.replace(secret, MASK)
        if arg.startswith("-"):
            flag, sep, _value = arg.partition("=")
            if sep and _secret_name(flag.lstrip("-")):
                arg = f"{flag}={MASK}"
        out.append(str(redacted_url(arg)))
    return out
