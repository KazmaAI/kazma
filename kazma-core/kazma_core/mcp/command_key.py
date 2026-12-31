"""An install's permission to pass a key in the arguments of an MCP command."""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from pathlib import Path

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.config_store import _said
from kazma_core.db.pg_helpers import store_errors
from kazma_core.errors import redact_secrets
from kazma_core.mcp import secrets

logger = logging.getLogger(__name__)
KEY = "mcp.command_key_yes"


class CommandKeyRequired(RefusedBeforeEffect):
    def __init__(self, fingerprint):
        self.fingerprint = fingerprint
        self.message = _said("settings.mcp_key_wait", "This server needs permission to take its key on the command line.")
        super().__init__(self.message)


def unavailable():
    return _said("settings.mcp_key_unavailable", "Kazma could not check permission to pass this server's key on the command line.")


def _place(command, path, value):
    """What stands for a key. The rest of a longer argument, such as the
    program in a shell line, belongs to the command and stays."""
    if secrets._url_has_password(value):
        return secrets.redacted_url(value)
    named = command[path[1]] if path[-1] == secrets._FLAG_VALUE else command[path[1] - 1]
    flag = str(named).partition("=")[0]
    if flag.startswith("-") and secrets._secret_name(flag.lstrip("-")) or not secrets._holds_token(value):
        return secrets.MASK
    return redact_secrets(str(value))


def _fingerprint(cfg):
    command = list(cfg.get("command") or [])
    auth = cfg.get("auth") or {}
    paths = secrets._command_paths(command)
    injected = bool(auth.get("type") == "arg" and auth.get("name") and auth.get("value"))
    # A key inside a longer argument (API_KEY=..., a header, JSON, a shell line): the rule every message follows.
    seen = {path[1] for path in paths}
    shown = [arg if i in seen else redact_secrets(str(arg)) for i, arg in enumerate(command)]
    inside = any(i not in seen and str(arg) != shown[i] for i, arg in enumerate(command))
    if not injected and not inside and not any(secrets._get(cfg, path) for path in paths):
        return None
    command = shown
    for path in paths:
        secrets._set({"command": command}, path, _place(command, path, secrets._get(cfg, path)))
    shape = [command, paths, injected, auth.get("type"), auth.get("name")]
    return hashlib.sha256(json.dumps(shape).encode()).hexdigest()


def _stored_shape(server):
    if server.get("transport", "stdio") == "stdio":
        try:
            return _fingerprint(secrets.resolve(server))
        except secrets.MCPSecretUnavailable:
            # Its place is known without the key: the vault may answer again later.
            return _fingerprint(server)
    return None


def pending(manager, server):
    """A previous refusal only applies until the command changes."""
    requests = getattr(manager, "command_key_requests", None)
    if isinstance(requests, dict) and (fp := requests.get(server.get("name"))):
        if _stored_shape(server) == fp:
            return fp
    return None


def _record(store):
    from kazma_core.settings_validation import validate_setting

    row = store.snapshot(KEY).stored(KEY)
    return None if row is None else validate_setting(KEY, row)[0]


def initialize(store, servers=None):
    """Boot takes the original list once. A settings import starts empty."""
    if _record(store) is None:
        initial = {}
        for server in servers() if servers else []:
            with contextlib.suppress(AttributeError, TypeError):  # Kazma can't start this one, only this one
                if fp := _stored_shape(server):
                    initial[str(server["name"])] = fp
        store.atomic_update(KEY, lambda old: initial if old is None else old, "mcp")


def approve(name, expected, servers):
    from kazma_core.config_store import get_config_store

    store = get_config_store()
    server = next((s for s in servers() if s["name"] == name), None)
    if not server or not expected or _stored_shape(server) != expected:
        return False
    saved = store.atomic_update(KEY, lambda old: {**(old or {}), name: expected}, "mcp")
    return saved.get(name) == expected


def checked_command(name, cfg):
    """Both launchers call this with the resolved server, before any spawn."""
    from kazma_core.config_store import get_config_store
    from kazma_core.mcp_servers_store import list_mcp_servers
    from kazma_core.workspace.mcp_rebind import apply_workspace_to_server_config

    command = list(cfg["command"])
    if not (fp := _fingerprint(cfg)):
        return command
    try:
        store = get_config_store()
        record = _record(store)
        if record is None:
            raise RuntimeError("MCP decisions not initialized")
        if root := cfg.get("_resolved_workspace"):
            # Only substitute the stored template when it produces this exact launch.
            for server in list_mcp_servers(rows=store.mcp_rows(), yaml_path=store._yaml_path):
                if server["name"] == name:
                    bound = apply_workspace_to_server_config(server, Path(root))
                    if _stored_shape(bound) == fp:
                        fp = _stored_shape(server) or fp
                    break
    except store_errors() as exc:
        logger.warning("[MCP] Cannot read command permissions (%s)", type(exc).__name__)
        raise RefusedBeforeEffect(unavailable()) from None
    if record.get(str(name)) != fp:
        raise CommandKeyRequired(fp)
    auth = cfg.get("auth") or {}
    if auth.get("type") == "arg" and auth.get("name") and auth.get("value"):
        command[1:1] = [auth["name"], auth["value"]]
    return command
