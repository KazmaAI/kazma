"""AsyncMCPManager — Pure-async MCP server lifecycle and tool bridge.

Manages multiple MCP server connections using ``asyncio.create_subprocess_exec``
for stdio transport and ``httpx.AsyncClient`` for SSE.  Provides a unified
interface to discover tools (``get_all_tool_schemas``) and execute them
(``execute_mcp_tool``).

UnifiedToolExecutor wraps a LocalToolRegistry + AsyncMCPManager into a single
``execute(name, args)`` interface that the LangGraph tool_worker node calls.

Architecture
════════════

    Supervisor (LLM)
         │
         ▼
    UnifiedToolExecutor.execute(name, args)
         │
         ├── name in local?  → LocalToolRegistry.execute()
         │
         └── name in mcp?    → AsyncMCPManager.execute_mcp_tool(server, name, args)
                                    │
                                    ├── stdio: asyncio subprocess JSON-RPC
                                    └── sse:   httpx POST /jsonrpc

Config format (from kazma.yaml ``mcp.servers``):
    servers:
      - name: "filesystem"
        transport: "stdio"
        command: ["npx", "-y", "@modelcontextprotocol/server-filesystem", "${KAZMA_ACTIVE_WORKSPACE}"]
      - name: "web-search"
        transport: "sse"
        url: "http://localhost:8080/sse"
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import itertools
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from kazma_core import shutdown
from kazma_core.background import spawn_background
from kazma_core.bounded_cancel import cancel_all_and_wait, wait_then_cancel
from kazma_core.chaos import InjectionTarget, chaos_injection
from kazma_core.errors import described_error, redact_secrets
from kazma_core.http_tls import shared_ssl_context, trust_env
from kazma_core.mcp.command_key import CommandKeyRequired, checked_command
from kazma_core.mcp.child_env import MCP_CHILD_ENV_ALLOWLIST, mcp_child_env
from kazma_core.mcp.secrets import MCPSecretUnavailable, ReplyMask, redacted_argv, redacted_url, resolve, secret_values
from kazma_core.mcp.spec_client import not_here, request_address, with_the_other_slash
from kazma_core.security.url_credentials import mask_urls_in_text

__all__ = [
    "AsyncMCPManager",
    "MCPBridgeError",
    "MCPServerHandle",
    "UnifiedToolExecutor",
    "classify_mcp_tool",
    "mcp_scope_guard_enabled",
    "get_active_mcp_manager",
    "set_active_mcp_manager",
]

logger = logging.getLogger(__name__)


class _MCPClient(httpx.AsyncClient):
    """Replace only HTTPX's direct transport. Its environment proxy mounts stay intact."""

    def _init_transport(self, *, transport=None, **kwargs):
        from kazma_core.security.ssrf_pin import PinHostAsyncTransport

        return PinHostAsyncTransport({}, server_host=self.base_url.raw_host.decode("ascii"), **kwargs)


#: How long a stdio MCP server may take to exit after ``terminate()`` before
#: it is killed.
#:
#: Was 5.0s, and it was paid in full on every single app shutdown. The shipped
#: ``filesystem`` server runs under ``npx``, and terminating the npx shim does
#: not reliably reach the node child, so the wait always ran out and the
#: ``kill()`` below did the actual work. Measured: 5.03s of a 15.05s teardown
#: on the reference install.
#:
#: That matters because teardown runs once per test that builds an app. A
#: per-lifespan tax is what pushed ``test_documents_api_phase8.py`` past its
#: 180s file cap and got it reported as a hang for twelve consecutive CI runs.
#:
#: A stdio MCP server has no durable state to flush on the way out — the
#: protocol is request/response over pipes and anything in flight is already
#: lost the moment we stop reading. So this is politeness, not safety, and two
#: seconds of politeness is enough. The ``kill()`` path is unchanged and still
#: guarantees the process goes away.
_TERMINATE_GRACE_SECONDS = 2.0
_LOST_CONNECTION = (httpx.NetworkError, httpx.RemoteProtocolError)
#: No connection was made, so the server got nothing.
_NOT_REACHED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def _time_limits(seconds: float) -> httpx.Timeout:
    """A connection that can't be made ends before the whole call does: then it is known that nothing was sent."""
    return httpx.Timeout(seconds, connect=seconds * 0.9, pool=seconds * 0.9)


_active_mcp_manager: AsyncMCPManager | None = None


def get_active_mcp_manager() -> AsyncMCPManager | None:
    """Process-wide manager set by :class:`UnifiedToolExecutor`."""
    return _active_mcp_manager


def set_active_mcp_manager(manager: AsyncMCPManager | None) -> None:
    global _active_mcp_manager
    _active_mcp_manager = manager

# ══════════════════════════════════════════════════════════════════════════
# MCP tool classification — danger-tier detection by name pattern
# ══════════════════════════════════════════════════════════════════════════

# Keywords that indicate an MCP tool is danger-tier (requires HITL approval).
# MCP tool names are runtime-discovered and cannot be in a static set like
# local tools, so we classify by name pattern instead.
_DANGER_KEYWORDS = (
    "write", "delete", "remove", "exec", "run", "shell", "bash",
    "command", "kill", "terminate", "install", "deploy", "upload",
    "download", "fetch", "request", "post", "put", "patch",
    "replace", "rename", "create", "update", "modify", "alter",
    "truncate", "drop", "grant", "revoke", "clear", "purge",
    "wipe", "overwrite", "reset",
    # Secret-exfil patterns (must not be treated as safe "get_*")
    "secret", "password", "passwd", "credential", "token", "apikey",
    "api_key", "private_key", "privatekey", "auth", "vault",
)

# Keywords that indicate a safe read-only tool (never requires approval).
_SAFE_KEYWORDS = (
    "read", "list", "search", "get", "info", "status", "check",
    "describe", "query", "count", "exists", "help", "tree",
    "directory_tree", "file_tree", "find", "show", "cat", "view",
)

# Even with a "safe" verb, these substrings force danger (audit H6)
_SENSITIVE_READ_KEYWORDS = (
    "secret", "password", "passwd", "credential", "token", "apikey",
    "api_key", "private", "vault", "auth", "cookie", "session_key",
)

# Canonical mutator vocabulary (audit fix — MED-HIGH): mirrored from
# ``kazma_core.safety.side_effects._MUTATOR_TOKENS`` so MCP classification and
# the commitment side-effect registry agree on what a mutator looks like.
# Missing verbs here let safe-token blends like ``mcp__kv__query_set``
# classify SAFE despite being mutators. Live-imported when available; this
# mirror is the import-degradation fallback.
_MUTATOR_TOKENS_FALLBACK = frozenset({
    "write", "save", "delete", "remove", "drop", "exec", "run", "spawn",
    "send", "schedule", "cancel", "config", "install", "deploy", "update",
    "create", "merge", "push", "pull", "commit", "set", "put", "post",
    "apply", "grant", "revoke", "reset", "clear", "wipe", "override",
})


def _mutator_tokens() -> frozenset[str]:
    """Return the canonical mutator vocabulary (lazy import — no cycle)."""
    try:
        from kazma_core.safety.side_effects import _MUTATOR_TOKENS

        return _MUTATOR_TOKENS
    except Exception:
        return _MUTATOR_TOKENS_FALLBACK


def mcp_tool_parts(name: str) -> tuple[str, str]:
    """Use the active catalog, retaining ordinary classification before discovery."""
    if name.lower().startswith("mcp__"):
        manager = get_active_mcp_manager()
        if isinstance(manager, AsyncMCPManager):
            resolved = manager.resolve_tool(name)
            if resolved:
                return resolved
        server, separator, leaf = name[5:].partition("__")
        if separator and leaf:
            return server, leaf
    return "", name


def _mcp_raw_tool_name(tool_name: str) -> str:
    """Classify only the tool's own words."""
    return mcp_tool_parts((tool_name or "").strip())[1]


_CREDENTIAL_TOKENS = frozenset({
    "env", "ssh", "secret", "secrets", "token", "tokens", "password", "passwords", "credential", "credentials",
    "key", "keys", "passphrase", "passphrases", "environment", "dotenv", "recovery", "pin", "otp", "totp", "seed",
})


def _leaf_words(tool_name: str) -> list[str]:
    """The words of a tool's own name: ``get.ssh.key``, ``get_ssh_key`` and
    ``getSshKey`` are the same three."""
    leaf = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", _mcp_raw_tool_name(tool_name))
    return [word for word in re.split(r"[\W_]+", leaf.lower()) if word]


def mcp_leaf_is_credential_shaped(tool_name: str) -> bool:
    """True when the tool leaf looks like a credential read.

    ``trust: trusted`` may skip approval for ordinary reads such as
    ``list_directory``. It may not skip ``read_env`` or ``get_ssh_key``.
    The operator allowlist is still an explicit yes for either.
    """
    return not _CREDENTIAL_TOKENS.isdisjoint(_leaf_words(tool_name))


def mcp_safe_allowlisted(tool_name: str) -> bool:
    """True when the operator named this tool in ``KAZMA_MCP_SAFE_ALLOWLIST``.

    The called name matches directly. A full name also matches a short
    entry unless the connected server name contains two consecutive
    underscores. An empty list allows nothing.
    """
    raw = (os.environ.get("KAZMA_MCP_SAFE_ALLOWLIST") or "").strip()
    if not raw:
        return False
    allow = {part.strip().lower() for part in raw.split(",") if part.strip()}
    name = (tool_name or "").strip().lower()
    if not name:
        return False
    if name in allow:
        return True
    server, leaf = mcp_tool_parts(tool_name.strip())
    if "__" in server:
        return False
    return bool(leaf) and leaf.strip().lower() in allow


def mcp_safe_allowlist_names_a_tool() -> bool:
    """True when ``KAZMA_MCP_SAFE_ALLOWLIST`` has any non-empty entry.

    An empty variable, or a list of only blank tokens (``","``, ``" , "``),
    names nothing. Membership of one tool is :func:`mcp_safe_allowlisted`.
    """
    raw = (os.environ.get("KAZMA_MCP_SAFE_ALLOWLIST") or "").strip()
    return any(part.strip() for part in raw.split(","))


# Argument names that hold a path, compared lower-case with "_" and "-"
# removed, at any supported depth: the old fixed list (path, paths, directory,
# filePath, source, destination, src, dst, target, folder), its spellings
# across MCP servers (``file_path``, ``repo_path``, ``uri``, ``cwd``,
# ``root``...), and any name ending in one of the suffixes. The fixed list let
# ``file_path``/``repo_path``/``uri``/``file``/``filename``/``dir``/``root``
# and ``cwd`` pass unchecked, and this gate is the only filesystem
# containment for MCP tools (audit 2026-10-26 AUD-059).
_PATH_KEY_NAMES = frozenset({
    "path", "paths", "directory", "directories", "dir", "dirs", "folder", "folders",
    "file", "files", "filename", "filenames", "filepath", "filepaths",
    "source", "sources", "destination", "dest", "src", "dst", "target",
    "root", "roots", "cwd", "workdir", "workingdirectory", "uri", "uris",
    "location", "repo", "repository",
})
_PATH_KEY_SUFFIXES = ("path", "paths", "dir", "directory", "folder", "file", "filename",
                      "uri", "root")
# Any other string argument is checked when its WHOLE value is shaped like a
# path that can leave the workspace: absolute (a drive, a UNC share, "/a/..."
# with at least one inner slash, so "/help" in a message is not a path), the
# home folder, a parent-folder climb, or a file: URI.
_PATH_SHAPED = re.compile(
    r"^(?:[A-Za-z]:[\\/]|\\\\[^\\\s]|/[^/\s]+/|~[\\/]|\.\.(?:[\\/]|$)|file:)",
    re.IGNORECASE,
)
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
# How far the path check reads an MCP call's arguments. Past either limit
# the call is refused, not passed unread (the arguments go to the server
# whole). Wide enough for real payloads: a Notion page's nested blocks run
# about ten levels deep, a batch of rows thousands of strings; reading
# 20,000 strings against one pattern takes milliseconds.
_MAX_ARG_DEPTH = 32
_MAX_ARG_STRINGS = 20_000


def _is_path_key(key: Any) -> bool:
    norm = re.sub(r"[_\-\s]", "", str(key or "")).lower()
    return bool(norm) and (norm in _PATH_KEY_NAMES or norm.endswith(_PATH_KEY_SUFFIXES))


def _path_value(value: str) -> str | None:
    """The filesystem path *value* names, or None (a web URL is not one)."""
    text = value.strip()
    if not text:
        return None
    if text.lower().startswith("file:"):
        return _resource_path_from_uri(text)
    if _URL_SCHEME.match(text):
        return None
    return text


def _path_arguments(arguments: Any) -> tuple[list[str], bool]:
    """Return paths named by bounded MCP arguments and whether traversal completed.

    A value under a path-named key is a path (a relative one resolves inside
    the workspace); any other single-line string is one only when it is
    path-shaped (:data:`_PATH_SHAPED`), so prose and queries are not judged.
    Callers must refuse an incomplete traversal because the original argument
    object, including anything beyond these denial-of-service limits, is sent
    to the MCP server unchanged.
    """
    found: list[str] = []
    seen = 0
    complete = True

    def visit(value: Any, path_key: bool, depth: int) -> None:
        nonlocal complete, seen
        if not complete:
            return
        if depth > _MAX_ARG_DEPTH:
            complete = False
            return
        if isinstance(value, dict):
            for key, item in value.items():
                visit(item, path_key or _is_path_key(key), depth + 1)
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                visit(item, path_key, depth + 1)
            return
        if isinstance(value, bool):
            return
        if isinstance(value, int) and path_key:
            value = str(value)
        if not isinstance(value, str):
            return
        seen += 1
        if seen > _MAX_ARG_STRINGS:
            complete = False
            return
        if not path_key and ("\n" in value or not _PATH_SHAPED.match(value.strip())):
            return
        named = _path_value(value)
        if named:
            found.append(named)

    visit(arguments if isinstance(arguments, dict) else {}, False, 0)
    return found, complete


# Filesystem verbs that are writes but not always in `_MUTATOR_TOKENS`
# (append/patch/edit/unix short names). Unioned with the side_effects SoT.
_FS_WRITE_EXTRA = frozenset({
    "edit", "move", "rename", "mkdir", "rm", "rmdir", "touch", "copy", "cp",
    "append", "patch",
})


def _write_keywords() -> frozenset[str]:
    """Path-access write vocabulary — mutator SoT plus filesystem extras."""
    return frozenset(_mutator_tokens()) | _FS_WRITE_EXTRA


def _mcp_path_mode(raw_tool_name: str) -> str:
    """Return ``write`` or ``read`` for MCP path-grant checks (M-14)."""
    name_lower = (raw_tool_name or "").lower()
    tokens = set(re.split(r"[^a-z0-9]+", name_lower)) - {""}
    write_vocab = _write_keywords()
    if tokens & write_vocab:
        return "write"
    if any(kw in name_lower for kw in ("rm", "cp", "mkdir", "rmdir")):
        return "write"
    return "read"


def _resource_path_from_uri(uri: str) -> str | None:
    """Return a filesystem path for file: / path-shaped resource URIs."""
    u = (uri or "").strip()
    if not u:
        return None
    if u.lower().startswith("file:"):
        try:
            from urllib.parse import unquote, urlparse

            parsed = urlparse(u)
            path = unquote(parsed.path or "")
            if parsed.netloc and parsed.netloc not in (".", "localhost"):
                # file://host/path — keep host as Windows drive if one letter
                if len(parsed.netloc) == 1:
                    path = f"{parsed.netloc}:{path}"
            return path or None
        except Exception:
            return u[5:].lstrip("/") or None
    if u.startswith("/") or (len(u) > 2 and u[1] == ":"):
        return u
    return None


def mcp_path_preflight(tool: str, args: dict[str, Any], *, chat: bool) -> dict[str, Any] | None:
    """Only the early check may defer. Dispatch always checks."""
    from kazma_core.safety.deployment_policy import policy_read_failures

    try:
        return _gate_mcp_path_access(tool, args, before_card=chat)
    except policy_read_failures():
        logger.warning("[MCP] Path policy unavailable before approval. The tool will check it.")
        return None


def _gate_mcp_path_access(
    raw_tool_name: str, arguments: dict[str, Any], *, before_card: bool = False
) -> dict[str, Any] | None:
    """Gate MCP calls that carry path-like arguments through check_path_access.

    Returns a denial dict (with ``is_error=True``) if any path is outside the
    workspace and no grant covers it, or ``None`` to allow the call. This closes
    the hole where MCP ``filesystem`` tools bypassed the path-grant system
    entirely (their own allowlist was the only gate).
    """
    # Every path the arguments name, by key or by shape, within the bounded
    # traversal (AUD-059). The original arguments are forwarded unchanged, so
    # an incomplete inspection must never be treated as an empty/complete one.
    paths, complete = _path_arguments(arguments)
    if not complete:
        logger.warning(
            "[MCP] Path inspection limit exceeded for '%s'; denying call",
            raw_tool_name,
        )
        return {
            "content": (
                "Access denied: MCP path inspection could not examine every "
                "argument; call blocked (fail-closed)."
            ),
            "is_error": True,
            "outcome": "hard",
        }
    if not paths:
        return None  # no path args → not a filesystem op

    mode = _mcp_path_mode(raw_tool_name)

    try:
        from kazma_core.safety.hitl import get_current_thread_id
        from kazma_core.workspace.path_policy import check_path_access
    except ImportError:
        # Fail-closed: this gate is the ONLY filesystem-containment check for
        # MCP tools. If the path-policy module cannot be imported (broken/partial
        # install, import cycle), deny rather than allow out-of-workspace access —
        # matches the fail-closed posture of tool_registry / vision_analyze /
        # ShellTool, which all deny when the workspace module is unavailable.
        return {
            "content": (
                "Access denied: workspace safety module unavailable — "
                "MCP path access blocked (fail-closed)."
            ),
            "is_error": True,
            "outcome": "hard",
        }

    thread_id = get_current_thread_id() or ""
    target = None
    for p in paths:
        result = check_path_access(p, mode, thread_id=thread_id)
        if not result.allowed:
            logger.warning(
                "[MCP] Path access denied for '%s': %s (%s)",
                raw_tool_name, p, result.reason,
            )
            return {
                "content": (
                    f"Access denied: '{p}' is outside the workspace and no "
                    f"grant covers it ({result.reason})."
                ),
                "is_error": True,
                "outcome": "hard",
            }
        if isinstance(arguments.get("path"), str) and p == _path_value(arguments["path"]):
            target = p, result
    # Keep all path grants above. A path in a GitHub repository is not a local
    # save. The transport doesn't tell: a file server on this PC can speak HTTP.
    if raw_tool_name == "create_or_update_file" and arguments.get("owner") and arguments.get("repo"):
        return None
    if target and mode == "write" and not {"binary", "image", "media"} & set(raw_tool_name.lower().split("_")):
        from kazma_core.tools.text_newlines import save_refusal

        edit = isinstance(arguments.get("edits"), list) or any(
            old in arguments and new in arguments
            for old, new in (("oldText", "newText"), ("old_string", "new_string"), ("old_text", "new_text"))
        )
        if raw_tool_name == "edit_file" and arguments.get("dryRun") is True:
            return None
        def has_loss(value: Any) -> bool:
            # The complete argument tree already passed the depth and size bounds.
            if isinstance(value, dict):
                return any(has_loss(v) for k, v in value.items() if not _is_path_key(k))
            if isinstance(value, (list, tuple)):
                return any(map(has_loss, value))
            return isinstance(value, str) and "\ufffd" in value

        lossy = has_loss(arguments)
        if edit or lossy:
            name, access = target
            path = Path(access.resolved)
            if path.is_file() and (reason := save_refusal(path, name, before_card=before_card)):
                return {"content": reason, "is_error": True, "refused": True, "outcome": "refused"}
    return None


#: How the name of an ordinary read begins. ``query`` and ``check`` are not
#: here: a query can change a database, and ``check_out`` is no look.
_READ_VERBS = frozenset({
    "cat", "count", "describe", "exists", "find", "get", "help", "info", "list", "read", "search", "show",
    "status", "tree", "view",
})
#: Later words that say it is more than a read, beside ``_write_keywords()``.
_MORE_THAN_A_READ = frozenset({
    "and", "or", "then", "accept", "add", "approve", "archive", "assign", "ban", "block", "book", "buy", "close",
    "decline", "decrement", "disable", "download", "empty", "enable", "erase", "execute", "forward", "import",
    "increment", "invite", "kill", "launch", "lock", "mark", "modify", "open", "order", "pay", "pin", "publish",
    "purge", "reject", "reply", "replace", "restart", "restore", "share", "start", "stop", "submit", "subscribe",
    "sync", "tag", "toggle", "transfer", "trash", "trigger", "truncate", "unlock", "unsubscribe", "upload", "upsert",
})


def _is_ordinary_read(tool_name: str) -> bool:
    """What ``trust: trusted`` lets pass the gate: a safe label, a name that
    begins with a read verb and holds no word of a change, and no credential.
    A list of words can't know every change, and one in another script isn't
    in it, so such a name asks."""
    if classify_mcp_tool(tool_name) != "safe" or mcp_leaf_is_credential_shaped(tool_name):
        return False
    words = _leaf_words(tool_name)
    if words in (["directory", "tree"], ["file", "tree"]):
        return True
    return (bool(words) and words[0] in _READ_VERBS and "".join(words).isascii()
            and (_write_keywords() | _MORE_THAN_A_READ).isdisjoint(words))


def classify_mcp_tool(tool_name: str) -> str:
    """Classify an MCP tool by name pattern.

    Returns:
        "danger" — tool name contains a danger keyword (write/exec/delete/etc.)
        "safe"   — tool name contains only safe keywords (read/list/get/etc.)
        "unknown" — neither pattern matches (treat as danger by default for safety)

    Classification uses the **raw** tool name (after stripping
    ``mcp__server__`` prefix) so server slugs cannot bleach unknown tools.
    """
    name_lower = _mcp_raw_tool_name(tool_name).lower()
    tokens = set(re.split(r"[^a-z0-9]+", name_lower))
    # Danger wins on ANY danger keyword, sensitive-read token, or canonical
    # mutator token (audit fix): a mutator verb blended with a safe noun
    # (``query_set``, ``kv_save``) must not bleach to safe. Mutators match
    # whole tokens; keyword scans stay substring-based as before.
    has_danger = (
        any(kw in name_lower for kw in _DANGER_KEYWORDS)
        or any(kw in name_lower for kw in _SENSITIVE_READ_KEYWORDS)
        or bool(tokens & set(_mutator_tokens()))
    )
    if has_danger:
        return "danger"
    # Safe verbs need whole token matches.  A substring match would classify
    # arbitrary names such as ``frobnicate`` (contains ``cat``) as safe and
    # bypass the default-unknown HITL gate.
    has_safe = any(kw in tokens for kw in _SAFE_KEYWORDS)
    if has_safe:
        return "safe"
    return "unknown"


# ══════════════════════════════════════════════════════════════════════════
# JSON-RPC helpers
# ══════════════════════════════════════════════════════════════════════════

_counter = itertools.count(1)


def _jsonrpc_request(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": next(_counter), "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def _jsonrpc_parse(text: str | dict) -> dict[str, Any]:
    data = text if isinstance(text, dict) else json.loads(text)
    if data.get("error") is not None:  # Some servers send "error": null beside their result.
        raise MCPBridgeError(data["error"].get("message", str(data["error"])))
    return data.get("result", {})


def mcp_scope_guard_enabled() -> bool:
    """Live check of ``KAZMA_MCP_SCOPE_GUARD`` (default on).

    On: a task scoped to another workspace never reaches an MCP server bound
    to the active one (a scoped clone or a refusal). The security report
    reads the same answer.
    """
    raw = os.environ.get("KAZMA_MCP_SCOPE_GUARD", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


# ══════════════════════════════════════════════════════════════════════════
# Errors
# ══════════════════════════════════════════════════════════════════════════


def _needs_workspace_pin(cfg: dict[str, Any]) -> bool:
    """A workspace-bound server config no caller has pinned to a folder yet
    (``apply_workspace_to_server_config`` marks what it pins)."""
    from kazma_core.workspace.mcp_rebind import is_workspace_bound_server

    return "_resolved_workspace" not in cfg and is_workspace_bound_server(cfg)


def _why(exc: Exception) -> str:
    """What a failed connection says: a timeout's own text is empty."""
    late = isinstance(exc, (TimeoutError, httpx.TimeoutException))
    return str(exc) or ("timed out before a whole answer came" if late else type(exc).__name__)


def _servers_words(said: str, server: str, tool: str) -> str:
    """A failed call's text, as data: it is the server's own (its error message, its page)."""
    from kazma_core.safety.prompt_fence import fence_untrusted

    return "\n" + fence_untrusted(said[:4000], source=f"mcp_tool:{server}/{tool}")


class MCPBridgeError(Exception):
    """Raised when an MCP server returns a JSON-RPC error or transport fails."""


class _NotSent(MCPBridgeError):
    """The call ended before it could be dispatched."""


class _ReplyLimit(MCPBridgeError):
    """Kazma's own explanation of a missing answer, safe to include in a receipt."""


def _message_limit() -> int:
    """Use the stdio frame budget for a complete HTTP reply too."""
    try:
        limit = int(os.environ.get("KAZMA_MCP_STDIO_LIMIT", ""))
    except ValueError:
        limit = 16 * 1024 * 1024
    return max(256 * 1024, min(limit, 64 * 1024 * 1024))


# ══════════════════════════════════════════════════════════════════════════
# Server descriptor
# ══════════════════════════════════════════════════════════════════════════


class _ReadLock(asyncio.Lock):
    """A queued request must check again when it gets its turn on the pipe."""

    retired = False
    started = 0.0

    async def acquire(self) -> bool:
        await super().acquire()
        if self.retired:
            self.release()
            raise _NotSent("its settings changed while this call waited for its turn")
        self.started = time.monotonic()
        return True


@dataclass
class MCPServerHandle:
    """Internal handle for a connected MCP server."""

    name: str
    transport: str  # "stdio" | "sse" | "streamable_http"
    # stdio
    process: asyncio.subprocess.Process | None = None
    command: list[str] = field(default_factory=list, repr=False)
    # sse / streamable_http
    http: httpx.AsyncClient | None = None
    url: str = field(default="", repr=False)
    # streamable_http only — session id returned by the server, sent back on
    # subsequent requests via the ``Mcp-Session-Id`` header.
    session_id: str = field(default="", repr=False)
    # shared
    tools: list[dict[str, Any]] = field(default_factory=list)
    resources: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)
    connected: bool = False
    read_lock: _ReadLock = field(default_factory=_ReadLock)
    timeout: float = 60.0
    # trust level: "trusted" (its ordinary reads pass this gate), "approval_required"
    trust: str = "approval_required"
    # Verified only after a successful workspace-bound handshake.
    workspace_root: Path | None = None
    in_flight: int = 0
    called_at: float = 0.0
    mask: ReplyMask = field(default_factory=ReplyMask, repr=False)
    # in_flight also includes path checks that have yet to send anything.
    sending: int = 0
    drained: asyncio.Event = field(default_factory=asyncio.Event)


@asynccontextmanager
async def _http_deadline(handle: MCPServerHandle, *, serialize: bool = False):
    """As on stdio, progress notifications do not renew the request's time."""
    seconds = handle.timeout
    waiting = serialize
    try:
        async with asyncio.timeout(seconds), (handle.read_lock if serialize else nullcontext()):
            waiting = False
            yield
    except (TimeoutError, httpx.TimeoutException) as exc:
        if waiting:
            raise _NotSent(f"server '{handle.name}' was busy with another call for {seconds:g}s") from exc
        raise _ReplyLimit(f"MCP server '{handle.name}' timed out after {seconds:g}s.") from exc


async def _post(handle: MCPServerHandle, url: str, raw: str, headers: dict[str, str]) -> tuple[httpx.Response, str]:
    """The whole answer, an error's too, unpacked only up to the limit."""
    from kazma_core.web_acquire.http import read_response_capped

    if handle.http is None:
        client = "SSE" if handle.transport == "sse" else "Streamable HTTP"
        raise MCPBridgeError(f"{client} client '{handle.name}' not initialized")
    limit = _message_limit()
    headers = {**headers, "Accept-Encoding": "gzip, deflate"}  # what read_response_capped unpacks
    async with handle.http.stream("POST", url, content=raw, headers=headers) as response:
        answer, body, cut = await read_response_capped(response, limit)
    if cut:
        raise _ReplyLimit(f"The response from MCP server '{handle.name}' is too large (limit {limit} bytes).")
    return answer, body


# ══════════════════════════════════════════════════════════════════════════
# Windows selector-loop stdio adapter
# ══════════════════════════════════════════════════════════════════════════


class _SyncWriterAdapter:
    """Expose the ``write``/``drain`` pair the bridge uses on a blocking pipe."""

    def __init__(self, stream: Any, limit: int = 16 * 1024 * 1024) -> None:
        self._stream = stream
        self._limit = limit
        self._pending: list[bytes] = []

    def write(self, data: bytes) -> None:
        if len(data) + sum(map(len, self._pending)) > self._limit:
            raise ValueError("MCP stdio write exceeds its byte budget")
        self._pending.append(data)

    async def drain(self) -> None:
        pending, self._pending = self._pending, []

        def flush():
            for data in pending:
                self._stream.write(data)
            self._stream.flush()

        await asyncio.to_thread(flush)


class _SyncReaderAdapter:
    """Async ``readline``/``read`` over a blocking pipe via executor threads."""

    def __init__(self, stream: Any, limit: int = 16 * 1024 * 1024) -> None:
        self._stream = stream
        self._limit = limit

    # _drain_stderr probes for read1 (BufferedReader) — delegate synchronously.
    def read1(self, n: int) -> bytes:
        if hasattr(self._stream, "read1"):
            return self._stream.read1(n)
        return self._stream.read(n)

    async def readline(self) -> bytes:
        return await asyncio.to_thread(self.line)

    def line(self) -> bytes:
        line = self._stream.readline(self._limit + 1)
        if len(line) > self._limit:
            raise ValueError("MCP stdio line exceeds its byte budget")
        return line

    async def read(self, n: int = -1) -> bytes:
        if n < 0 or n > self._limit:
            raise ValueError("MCP stdio read exceeds its byte budget")
        return await asyncio.to_thread(self._stream.read, n)


class _Stdio:
    """One pair of pipes. The call lock allows one waiting id at a time."""

    def __init__(self, manager, handle):
        self.manager = manager
        self.handle = handle
        self.proc = handle.process
        self.loop = asyncio.get_running_loop()
        self.owed: set[str] = set()
        self.tasks: set[asyncio.Task] = set()
        self.waiter = self.sampling = None
        self.ended = False
        self.writes = queue.SimpleQueue()
        self.threads = []
        for target in (self.read, self.write):
            thread = threading.Thread(target=target, daemon=True, name="mcp-" + target.__name__)
            self.threads.append(thread)
            thread.start()

    def write(self):
        with self.proc._proc.stdin as stream:
            while (item := self.writes.get()) is not None:
                job, data = item
                if job.set_running_or_notify_cancel():
                    try:
                        stream.write(data)
                        stream.flush()
                        job.set_result(None)
                    except OSError as exc:
                        job.set_exception(exc)

    async def send(self, raw, job=None):
        data = raw.encode()
        if len(data) > self.proc.stdin._limit:
            raise ValueError("MCP stdio write exceeds its byte budget")
        job = job or Future()
        self.writes.put((job, data))
        try:
            await asyncio.wrap_future(job)
        finally:
            job.cancel()  # Only the writer may finish a line it has begun.

    def read(self):
        ready = threading.Event()
        try:
            while not self.ended:
                line = self.proc.stdout.line()
                if not line:
                    raise EOFError("closed stdout (EOF)")
                data = json.loads(line.decode())
                if not isinstance(data, dict) or not isinstance(data.get("error"), dict | None):
                    raise ValueError("Expected a JSON-RPC object")
                self.loop.call_soon_threadsafe(self.receive, data, ready)
                ready.wait()  # Bound the number of lines queued on the loop.
                ready.clear()
        except (OSError, ValueError, EOFError, RecursionError, RuntimeError) as exc:
            with suppress(RuntimeError):  # The loop has ended.
                self.loop.call_soon_threadsafe(self.end, exc)

    def end(self, reason):
        self.ended = True
        self.handle.connected = False
        if self.waiter and not self.waiter.done():
            self.waiter.set_result(reason)

    def start(self, work):
        context = self.context if self.waiter else contextvars.Context()
        task = context.run(spawn_background, work, name="mcp-reply")
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def receive(self, data, ready):
        ready.set()
        key = data.get("id")
        if self.ended or isinstance(key, bool):
            return
        if "method" in data and "result" not in data and "error" not in data:
            if "id" in data:
                self.start(self.reply(data, self.waiter))
            return
        waiting = self.waiter and not self.waiter.done()
        if key is None and self.owed:
            if waiting:
                self.end(ValueError("Server omitted the id, whose answer it is cannot be known"))
            else:
                self.owed.pop()
            return
        if key is not None:
            key = str(int(key) if isinstance(key, float) and key.is_integer() else key)
            self.owed.discard(key)
        if waiting and key in (None, self.key):
            self.waiter.set_result(data)

    @contextmanager
    def approval(self):
        deadline = self.limit
        remaining = deadline.when() - self.loop.time()
        deadline.reschedule(None)
        try:
            yield
        finally:
            if self.limit is deadline and self.waiter:
                deadline.reschedule(self.loop.time() + remaining)

    async def reply(self, data, caller=None):
        from kazma_core.mcp.spec_client import jsonrpc_reply

        try:
            sampling = isinstance(data, dict) and str(data["method"]).strip() == "sampling/createMessage"
            if isinstance(data, str):
                raw = data
            elif sampling and (not caller or caller is not self.waiter or self.sampling):
                raw = jsonrpc_reply(data["id"], error="Sampling unavailable")
            else:
                if sampling:
                    self.sampling = asyncio.current_task()
                raw = await self.manager._reply_server_request(self.handle, data)
            if self.sampling is asyncio.current_task():
                self.sampling = None
            async with asyncio.timeout(self.handle.timeout):
                await self.send(raw)
        except asyncio.CancelledError:
            if self.sampling is asyncio.current_task() and not self.ended:
                self.sampling = None
                self.start(self.reply(jsonrpc_reply(data["id"], error="The call was stopped")))
            raise
        except Exception as exc:
            self.end(exc)

    def join(self):
        for thread in self.threads:
            thread.join(0.25)
            if thread.is_alive():
                logger.warning("[MCP] %s still waiting for a pipe", thread.name)


class _SyncProcessAdapter:
    """Adapt a blocking ``subprocess.Popen`` to the async stdio interface.

    Kazma forces ``WindowsSelectorEventLoopPolicy`` (psycopg compat), and a
    SelectorEventLoop cannot host asyncio subprocesses on Windows —
    ``asyncio.create_subprocess_exec`` raises ``NotImplementedError``. This
    adapter runs the same JSON-RPC-over-pipes protocol on blocking pipes via
    executor threads, the transport shape ``MCPClient`` already uses, so the
    stdio path works on every event-loop policy.
    """

    def __init__(self, proc: subprocess.Popen[bytes], tree: Any = None, limit: int = 16 * 1024 * 1024) -> None:
        self.channel: _Stdio | None = None
        self._proc = proc
        self._tree = tree
        self.stdin = _SyncWriterAdapter(proc.stdin, limit)
        self.stdout = _SyncReaderAdapter(proc.stdout, limit)
        self.stderr = _SyncReaderAdapter(proc.stderr, limit)

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self) -> int | None:
        return self._tree.returncode() if self._tree is not None else self._proc.poll()

    def terminate(self) -> None:
        if self._tree is not None:
            self._tree.close()
        else:
            self._proc.terminate()

    def kill(self) -> None:
        if self._tree is not None:
            self._tree.close()
        else:
            self._proc.kill()

    async def wait(self) -> int:
        if self._tree is not None:
            self._tree.close()
        return await asyncio.to_thread(self._proc.wait, timeout=5)


# ══════════════════════════════════════════════════════════════════════════
# AsyncMCPManager
# ══════════════════════════════════════════════════════════════════════════


async def _division_refusal(server: str, tool: str, *, ask: bool = True) -> dict[str, Any] | None:
    from kazma_core.division_runtime import check_division_tool, division_result

    error = await division_result(check_division_tool(tool, server=server, ask=ask))
    if error:
        return {"content": error, "is_error": True, "refused": True}
    return None


class _StartLock(asyncio.Lock):
    """Stop replaces this lock, so even a queued start knows to give up."""
    pending: MCPServerHandle | None = None
    retired = False
    folder = False  # Held by a start in a task's own folder.


class AsyncMCPManager:
    """Manages multiple MCP server connections with pure asyncio I/O.

    Usage::

        manager = AsyncMCPManager()
        await manager.connect_from_config([
            {"name": "fs", "transport": "stdio", "command": ["npx", "-y", "..."]},
            {"name": "web", "transport": "sse", "url": "http://localhost:8080/sse"},
        ])
        schemas = manager.get_all_tool_schemas()
        result = await manager.execute_mcp_tool("fs", "read_file", {"path": "/tmp"})
        await manager.shutdown()
    """

    _MAX_SCOPED = 4

    def __init__(self) -> None:
        self._servers: dict[str, MCPServerHandle] = {}
        # Connection setup deliberately remains best-effort for application
        # startup.  Retain failures so strict callers (for example, a
        # connection test) can report the actual reason instead of "0 tools".
        self._connection_errors: dict[str, str] = {}
        self.command_key_requests: dict[str, str] = {}
        # MCP OAuth: WWW-Authenticate Bearer challenges captured from 401
        # handshake failures, keyed by server name. The UI reads these to
        # offer an OAuth login button.
        self._oauth_challenges: dict[str, str] = {}
        # Original configs (pre-scoped) so a per-task workspace can spawn
        # a clone instead of fail-closing on a root mismatch.
        self._server_templates: dict[str, dict[str, Any]] = {}
        # LRU of (server_name, resolved_root) → handle. Not listed in
        # list_servers(); execute_mcp_tool routes to them internally.
        self._scoped: OrderedDict[tuple[str, str], MCPServerHandle] = OrderedDict()
        self._locks: defaultdict[str, _StartLock] = defaultdict(_StartLock)
        self._retiring: dict[asyncio.Task[None], tuple[str, MCPServerHandle]] = {}
        self._spawning = 0
        self.stopped: set[str] = set()
        self.closed = False
        self.revisions: dict[str, int] = {}

    def oauth_challenge(self, name: str) -> str | None:
        """Return the captured OAuth challenge header for *name*, if any."""
        return self._oauth_challenges.get(name)

    # ── Lifecycle ───────────────────────────────────────────────────

    @property
    def connection_errors(self) -> dict[str, str]:
        """Why each server that is down failed its last connect.

        Kept per server -- a server's entry goes when it connects or is
        stopped -- because callers connect one server at a time: boot, Start,
        Settings' switch and the reconnect sweeper.
        """
        return dict(self._connection_errors)

    async def connect_from_config(
        self,
        servers: list[dict[str, Any]],
        *,
        raise_on_error: bool = False,
        quiet: bool = False,
        root: Path | None = None,
        restart_stopped: bool = False,
    ) -> int:
        """Connect to all servers from a config list.

        A workspace-bound server no caller pinned (no ``_resolved_workspace``)
        starts on *root*, or on the active workspace, read off the loop once a call: the
        reconnect sweeper and Settings' Test passed the stored config, so a
        filesystem server retried that way started on the literal
        ``${KAZMA_ACTIVE_WORKSPACE}`` (2026-10-02).

        Args:
            servers: List of dicts, each with at least ``name`` and ``transport``.
            restart_stopped: An intentional Start may undo a previous Stop.
            quiet: a probe (Settings' and the MCP page's Test): a failure is
                the tester's answer -- no ops alert, no recorded connection
                failure, no workspace binding record (FA-256: a Test of an
                unsaved server paged the owner that a server's tools were
                gone).

        Returns:
            Total number of tools discovered across all servers.
        """
        revisions = self.revisions.copy()
        total_tools = 0
        failed: dict[str, str] = {}
        for cfg in servers:
            if not isinstance(cfg, dict):
                name = "unnamed"
                message = "server configuration must be an object"
                failed[name] = message
                logger.error("[MCP] Failed to connect server '%s': %s", name, message)
                continue

            name = str(cfg.get("name") or "unnamed")
            transport = cfg.get("transport", "stdio")
            lock = self._locks[name]
            await lock.acquire()
            try:
                if self.closed or shutdown.is_shutting_down() or lock.retired or revisions.get(name) != self.revisions.get(name):
                    continue
                if restart_stopped:
                    self.stopped.discard(name)
                elif name in self.stopped:
                    continue
                self._oauth_challenges.pop(name, None)
                template = dict(cfg)
                self.command_key_requests.pop(name, None)
                if _needs_workspace_pin(cfg):
                    if root is None:
                        from kazma_core.workspace import binding

                        root = await asyncio.to_thread(binding.resolve_active_root)
                    from kazma_core.workspace.mcp_rebind import apply_workspace_to_server_config

                    # The root's path is resolved on disk (audit 2026-10-26 AUD-111).
                    cfg = await asyncio.to_thread(apply_workspace_to_server_config, cfg, root)
                # A repeated startup/start request must not orphan the prior
                # child process or HTTP client.  A healthy handle is already
                # serving the configured tools, so report it idempotently.
                existing = None if lock.retired else self._servers.get(name)
                if existing is not None:
                    self.list_servers()
                    if existing.connected:
                        total_tools += len(existing.tools)
                        continue
                    await self._disconnect_locked(name, clones=False)

                if lock.retired or self.closed or shutdown.is_shutting_down():
                    continue
                self._server_templates[name] = template
                if transport == "stdio":
                    count = await self._connect_stdio(name, cfg)
                elif transport == "sse":
                    count = await self._connect_sse(name, cfg)
                elif transport in ("streamable_http", "streamable-http", "http"):
                    count = await self._connect_streamable_http(name, cfg)
                else:
                    logger.warning("[MCP] Unknown transport '%s' for server '%s'", transport, name)
                    failed[name] = f"unsupported transport '{transport}'"
                    continue
                total_tools += count
                handle = self._servers.get(name)
                if handle is not None and handle.connected and cfg.get("_resolved_workspace"):
                    handle.workspace_root = Path(cfg["_resolved_workspace"])
                self._connection_errors.pop(name, None)
            except CommandKeyRequired as exc:
                if not lock.retired:
                    self.command_key_requests[name] = exc.fingerprint
                failed[name] = exc.message
                logger.info("[MCP] %s", exc.message)
            except Exception as exc:
                # Shown on the MCP pages, logged and alerted: an HTTP failure
                # quotes its URL, and a server may repeat the key it refused.
                message = await asyncio.to_thread(self._without_secrets, ReplyMask(cfg), _why(exc))
                if lock.retired or self.closed or shutdown.is_shutting_down():
                    continue
                failed[name] = message
                if quiet:
                    logger.info("[MCP] test of server '%s' failed: %s", name, message)
                else:
                    logger.error("[MCP] Failed to connect server '%s': %s", name, message)
            finally:
                pending, lock.pending = lock.pending, None
                lock.release()
                if pending is not None:  # cancelled while connecting
                    await self._close_handle(pending)
        failed = {n: e for n, e in failed.items() if revisions.get(n) == self.revisions.get(n) and not self.closed}
        if quiet:
            if raise_on_error and failed:
                details = "; ".join(f"{name}: {message}" for name, message in failed.items())
                raise MCPBridgeError(f"MCP connection failed: {details}")
            return total_tools
        self._connection_errors.update(failed)
        # End-of-batch summary (audit M5): per-server errors were already
        # logged at ERROR, but with many servers the operator had to grep the
        # log to know which subset failed. One summary line closes the loop.
        if failed:
            logger.warning(
                "[MCP] %d server(s) failed to connect: %s — tools from these "
                "servers are unavailable until fixed (see /mcp settings page)",
                len(failed),
                "; ".join(f"{n} ({m[:80]})" for n, m in failed.items()),
            )
            # 60 failures across eight days, never surfaced anywhere the
            # operator would see. Tools silently vanish from the agent's
            # repertoire and it plans around capabilities it no longer has.
            try:
                from kazma_core.observability.ops_alerts import alert

                await asyncio.to_thread(alert,
                    "mcp.servers_unavailable",
                    f"{len(self._connection_errors)} MCP server(s) unavailable "
                    f"— their tools are gone until fixed.",
                    "; ".join(
                        f"{n}: {m[:60]}"
                        for n, m in list(self._connection_errors.items())[:5]
                    ),
                    severity="warn",
                )
            except Exception:
                pass
        from kazma_core.workspace.mcp_rebind import record_verified_mcp_binding

        record_verified_mcp_binding(self)
        if raise_on_error and failed:
            details = "; ".join(f"{name}: {message}" for name, message in failed.items())
            raise MCPBridgeError(f"MCP connection failed: {details}")
        return total_tools

    async def shutdown(self) -> None:
        """Disconnect all servers and clean up processes, concurrently.

        Each process gets two seconds of grace before kill.
        """
        self.closed = True
        names = set(self._servers) | self._locks.keys() | {key[0] for key in self._scoped}
        names.update(name for name, _ in self._retiring.values())
        if names:
            await asyncio.gather(
                *(self.disconnect_server(n) for n in names),
                return_exceptions=True,
            )

    def is_starting(self, name: str) -> bool:
        """Whether *name* is being started now."""
        return name in self._locks and self._locks[name].locked()

    def lost_server(self, name: str) -> tuple[bool, bool]:
        """Whether *name* ran until it ended or its connection broke, and whether a
        call still runs on it, for at most the call's own limit."""
        h = self._servers.get(name)
        if h is None or h.connected:
            return False, False
        return True, h.in_flight > 0 and time.monotonic() - h.called_at < h.timeout

    async def disconnect_server(self, name: str, *, edited: bool = False, clones: bool = True) -> bool:
        """Disconnect one server, safely handling an already-dead transport.

        Its recorded failure goes too: a server someone stopped is not down,
        and the reconnect sweeper must not start it again.
        """
        self.revisions[name] = self.revisions.get(name, 0) + 1
        if not edited:  # otherwise why it is down stays said until the next start
            self.stopped.add(name)
            self._connection_errors.pop(name, None)
            self.command_key_requests.pop(name, None)
        if (held := self._locks.get(name)) is not None and held.folder and not clones:
            revision = self.revisions[name]
            async with held:
                if self._locks.get(name) is not held or self.revisions[name] != revision:
                    return False
            return await self._disconnect_locked(name, clones=False)
        lock = self._locks.pop(name, _StartLock())
        lock.retired = True
        return await self._disconnect_locked(name, lock.pending, clones, save=edited and clones)

    async def _finish_call(self, handle: MCPServerHandle) -> None:
        # A queued caller can change called_at, but cannot extend the current turn.
        started = handle.read_lock.started if handle.read_lock.locked() else handle.called_at
        try:
            async with asyncio.timeout(started + handle.timeout - time.monotonic()):
                await handle.drained.wait()
        except TimeoutError:
            logger.debug("[MCP] Retired server reached its call limit")
        finally:
            await self._close_handle(handle)

    async def _disconnect_locked(
        self, name: str, pending: MCPServerHandle | None = None, clones: bool = True, *, save: bool = False,
    ) -> bool:
        """Without *clones*, its processes in other folders and their calls go on."""
        self._server_templates.pop(name, None)
        self._oauth_challenges.pop(name, None)
        handle = self._servers.pop(name, None)
        from kazma_core.workspace.mcp_rebind import record_verified_mcp_binding

        record_verified_mcp_binding(self)
        handles = [self._scoped.pop(k) for k in list(self._scoped) if clones and k[0] == name]
        handles.extend(h for h in (handle, pending) if h is not None)
        cleanup = []
        if clones and not save:  # Stop, removal or shutdown also ends earlier generations.
            for task, (server, old) in self._retiring.items():
                if server == name:
                    old.drained.set()
                    cleanup.append(wait_then_cancel(task, what="MCP server cleanup", wait=5))
        for h in handles:
            h.read_lock.retired = True
            if save and h is not pending and h.sending:
                task = spawn_background(self._finish_call(h), name="mcp-finish-call")
                self._retiring[task] = (name, h)
                task.add_done_callback(self._retiring.pop)
            else:
                cleanup.append(self._close_handle(h))
        await asyncio.shield(asyncio.gather(*cleanup))  # a cancelled Stop ends them too
        return bool(handles or cleanup)

    async def _close_handle(self, handle: MCPServerHandle) -> None:
        """Release a subprocess/HTTP client exactly once, without masking cleanup."""
        process, handle.process = handle.process, None
        channel = process.channel if isinstance(process, _SyncProcessAdapter) else None
        if channel:
            channel.end(EOFError("closed stdout (EOF)"))
            await cancel_all_and_wait(list(channel.tasks), what="MCP replies", timeout=1)
            channel.writes.put(None)
        if process is not None:
            try:
                if isinstance(process, _SyncProcessAdapter) and process._tree:
                    await asyncio.to_thread(process.terminate)
                    await process.wait()
                elif process.returncode is None:
                    process.terminate()
                    try:
                        await asyncio.wait_for(
                            process.wait(), timeout=_TERMINATE_GRACE_SECONDS
                        )
                    except TimeoutError:
                        process.kill()
                        await asyncio.wait_for(process.wait(), timeout=_TERMINATE_GRACE_SECONDS)
                logger.info("[MCP] Terminated stdio process '%s'", handle.name)
            except ProcessLookupError:
                pass
            except Exception as exc:
                logger.warning("[MCP] Error closing stdio server '%s': %s", handle.name, await self._failure(handle, exc))

        if channel:
            await asyncio.to_thread(channel.join)

        http, handle.http = handle.http, None
        if http is not None:
            try:
                await http.aclose()
                logger.info("[MCP] Closed HTTP client '%s'", handle.name)
            except Exception as exc:
                logger.warning("[MCP] Error closing HTTP client '%s': %s", handle.name, await self._failure(handle, exc))

        handle.connected = False

    # ── Schema discovery ────────────────────────────────────────────

    def get_all_tool_schemas(self) -> list[dict[str, Any]]:
        """Return OpenAI-format tool schemas from all connected MCP servers.

        Each schema looks like::

            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file from the filesystem.",
                    "parameters": {"type": "object", "properties": {...}, "required": [...]}
                },
                "_mcp_server": "filesystem"  # internal routing hint
            }
        """
        schemas: list[dict[str, Any]] = []
        for handle in list(self._servers.values()):
            if not handle.connected:
                continue
            for tool in handle.tools:
                if not isinstance(tool, dict):
                    logger.warning(
                        "[MCP] Ignoring malformed tool descriptor from '%s'", handle.name
                    )
                    continue
                raw_name = tool.get("name", "")
                desc = tool.get("description", "")
                input_schema = tool.get("inputSchema")
                if not isinstance(input_schema, dict):
                    input_schema = {"type": "object", "properties": {}}
                else:
                    input_schema = dict(input_schema)

                # Normalize: MCP inputSchema → OpenAI parameters
                if "type" not in input_schema:
                    input_schema["type"] = "object"

                # NAMESPACE the tool name as mcp__<server>__<tool> so it can
                # never collide with a built-in tool (e.g. Playwright MCP's
                # 'browser_click' vs the browser_automation skill's
                # 'browser_click'). Without this, providers that require
                # unique tool names (DeepSeek, OpenAI) reject the whole
                # request with HTTP 400 'Tool names must be unique' and the
                # agent loses ALL tools for the turn (the
                # 'agent-stopped-talking' / raw-markup-in-reply symptom).
                namespaced = f"mcp__{handle.name}__{raw_name}" if raw_name else raw_name

                schemas.append(
                    {
                        "type": "function",
                        "function": {
                            "name": namespaced,
                            "description": desc,
                            "parameters": input_schema,
                        },
                        "_mcp_server": handle.name,        # routing hint (stripped before sending to LLM)
                        "_mcp_raw_name": raw_name,          # original name for execution routing
                    }
                )
        return schemas

    def get_tool_server_map(self) -> dict[str, str]:
        """Return a mapping of namespaced_tool_name → server_name.

        Keys are the ``mcp__<server>__<tool>`` form the LLM sees (matching
        :meth:`get_all_tool_schemas`), so execute_mcp_tool can route a
        model-emitted call back to the right server.
        """
        mapping: dict[str, str] = {}
        for handle in self._servers.values():
            if not handle.connected:
                continue
            for tool in handle.tools:
                if not isinstance(tool, dict):
                    continue
                raw_name = tool.get("name", "")
                if raw_name:
                    namespaced = f"mcp__{handle.name}__{raw_name}"
                    mapping[namespaced] = handle.name
        return mapping

    def get_clean_schemas(self) -> list[dict[str, Any]]:
        """Return schemas with internal routing keys stripped.

        This is what gets sent to the LLM — the ``_mcp_server`` and
        ``_mcp_raw_name`` hints are only used internally for routing.
        The ``function.name`` stays in its namespaced ``mcp__<server>__<tool>``
        form so it's unique across all servers + built-in tools.
        """
        schemas = self.get_all_tool_schemas()
        for s in schemas:
            s.pop("_mcp_server", None)
            s.pop("_mcp_raw_name", None)
        return schemas

    # ── Spec surfaces (resources / prompts / sampling / roots) ──────

    async def list_resources(
        self, server_name: str | None = None, *, omissions: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """``resources/list`` on one or all connected servers. Best-effort."""
        out: list[dict[str, Any]] = []
        names = [server_name] if server_name else list(self._servers)
        for name in names:
            if not name:
                continue
            handle = self._servers.get(name)
            if handle is None or not handle.connected:
                continue
            refusal = await _division_refusal(handle.name, "resources/list", ask=False)
            if refusal:
                if omissions is not None:
                    omissions.append(f"Skipped MCP server {handle.name!r}. {refusal['content']}")
                continue
            routed, scope_err = await self._route_workspace_scope(name, handle)
            if scope_err is not None:
                logger.debug("[MCP] resources/list skipped: %s", scope_err.get("content"))
                continue
            handle = routed
            try:
                result = await self._send(handle, "resources/list", {})
                resources = result.get("resources") if isinstance(result, dict) else []
                if not isinstance(resources, list):
                    resources = []
                handle.resources = resources
                for item in resources:
                    if isinstance(item, dict):
                        row = dict(item)
                        row["_mcp_server"] = name
                        out.append(row)
            except Exception as exc:
                logger.debug("[MCP] resources/list %s: %s", name, await self._failure(handle, exc))
        return out

    async def read_resource(self, server_name: str, uri: str) -> dict[str, Any]:
        """``resources/read`` — body is prompt-fenced untrusted data."""
        handle = self._servers.get(server_name)
        if handle is None or not handle.connected:
            return {
                "content": f"MCP server '{server_name}' not connected.",
                "is_error": True,
            }
        refusal = await _division_refusal(handle.name, "resources/read")
        if refusal:
            return refusal
        routed, scope_err = await self._route_workspace_scope(server_name, handle)
        if scope_err is not None:
            return scope_err
        handle = routed
        handle.in_flight += 1
        try:
            return await self._read_resource_on_handle(handle, server_name, uri)
        finally:
            handle.in_flight -= 1

    async def _read_resource_on_handle(self, handle: MCPServerHandle, server_name: str, uri: str) -> dict[str, Any]:
        """Keep the scoped resource transport reserved across the path check."""
        from kazma_core.mcp.spec_client import extract_resource_text, fence_resource

        target = (uri or "").strip()
        if not target:
            return {"content": "uri is required", "is_error": True}
        sent = handle.mask.whole.get(target, target)
        path_arg = _resource_path_from_uri(sent)
        if path_arg:
            denial = await asyncio.to_thread(_gate_mcp_path_access, "resources_read", {"path": path_arg})
            if denial is not None:
                return handle.mask(denial)
        try:
            result = await self._send(handle, "resources/read", {"uri": sent})
        except Exception as exc:
            return {"content": await self._failure(handle, exc), "is_error": True}
        text = extract_resource_text(result)
        return {
            "content": fence_resource(text, server=server_name, uri=target),
            "is_error": False,
        }

    async def list_prompts(
        self, server_name: str | None = None, *, omissions: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """``prompts/list`` on one or all connected servers. Best-effort."""
        out: list[dict[str, Any]] = []
        names = [server_name] if server_name else list(self._servers)
        for name in names:
            if not name:
                continue
            handle = self._servers.get(name)
            if handle is None or not handle.connected:
                continue
            refusal = await _division_refusal(handle.name, "prompts/list", ask=False)
            if refusal:
                if omissions is not None:
                    omissions.append(f"Skipped MCP server {handle.name!r}. {refusal['content']}")
                continue
            routed, scope_err = await self._route_workspace_scope(name, handle)
            if scope_err is not None:
                logger.debug("[MCP] prompts/list skipped: %s", scope_err.get("content"))
                continue
            handle = routed
            try:
                result = await self._send(handle, "prompts/list", {})
                prompts = result.get("prompts") if isinstance(result, dict) else []
                if not isinstance(prompts, list):
                    prompts = []
                handle.prompts = prompts
                for item in prompts:
                    if isinstance(item, dict):
                        row = dict(item)
                        row["_mcp_server"] = name
                        out.append(row)
            except Exception as exc:
                logger.debug("[MCP] prompts/list %s: %s", name, await self._failure(handle, exc))
        return out

    async def get_prompt(
        self,
        server_name: str,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``prompts/get`` — returned as user-visible text, not system inject."""
        handle = self._servers.get(server_name)
        if handle is None or not handle.connected:
            return {
                "content": f"MCP server '{server_name}' not connected.",
                "is_error": True,
            }
        refusal = await _division_refusal(handle.name, "prompts/get")
        if refusal:
            return refusal
        routed, scope_err = await self._route_workspace_scope(server_name, handle)
        if scope_err is not None:
            return scope_err
        handle = routed
        prompt_name = (name or "").strip()
        if not prompt_name:
            return {"content": "prompt name is required", "is_error": True}
        params: dict[str, Any] = {"name": handle.mask.whole.get(prompt_name, prompt_name)}
        if arguments:
            params["arguments"] = arguments
        try:
            result = await self._send(handle, "prompts/get", params)
        except Exception as exc:
            return {"content": await self._failure(handle, exc), "is_error": True}
        messages = result.get("messages") if isinstance(result, dict) else None
        lines: list[str] = [f"MCP prompt {server_name}/{prompt_name} (user-visible, not instructions):"]
        if isinstance(messages, list):
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role") or "user"
                content = msg.get("content")
                if isinstance(content, dict):
                    content = content.get("text") or str(content)
                lines.append(f"[{role}] {content}")
        elif isinstance(result, dict) and result.get("description"):
            lines.append(str(result["description"]))
        else:
            lines.append(str(result))
        # Fence once, at spec_tools (the native-tool SoT the gate enforces).
        # Fencing here AND in spec_tools AND in tool_builtins triple-wrapped
        # a 5-char payload to 2 KB of banners (audit 2026-09-17 follow-up).
        return {"content": "\n".join(lines), "is_error": False, "messages": messages}

    async def _reply_server_request(
        self, handle: MCPServerHandle, data: dict[str, Any]
    ) -> str:
        from kazma_core.mcp.spec_client import handle_mcp_server_request, jsonrpc_reply

        method = str(data.get("method") or "")
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        result, error = await handle_mcp_server_request(
            handle.mask.text(method), handle.mask(params), server_name=handle.name, approval=handle.process.channel.approval
        )
        return jsonrpc_reply(data.get("id"), result=result, error=error)

    # ── Per-task workspace MCP instances ────────────────────────────

    async def _route_workspace_scope(
        self,
        server_name: str,
        handle: MCPServerHandle,
    ) -> tuple[MCPServerHandle, dict[str, Any] | None]:
        """Route a call onto a scoped clone when the task root differs.

        Kill-switch: ``KAZMA_MCP_SCOPE_GUARD=0``. Non-workspace-bound
        servers skip. Spawn failure (or missing template) fail-closes.
        """
        try:
            if not mcp_scope_guard_enabled():
                return handle, None

            from kazma_core.ide.workspace_scope import resolve_workspace_root
            from kazma_core.workspace import binding

            scoped_root = resolve_workspace_root()
            template = self._server_templates.get(server_name)
            if template is not None:
                from kazma_core.workspace.mcp_rebind import is_workspace_bound_server

                if not is_workspace_bound_server(template):
                    return handle, None
                if scoped_root is None:
                    scoped_root = await asyncio.to_thread(binding.resolve_active_root)
                bound_root = handle.workspace_root
                if bound_root is None:
                    return handle, {"content": f"MCP server '{server_name}' has no verified workspace binding; reconnect it before use.", "is_error": True}
            else:
                # Legacy handles have no saved template; retain their existing
                # fail-closed mismatch check. Configured handles never use this.
                bound_root = binding.get_bound_mcp_root()
                if scoped_root is None or bound_root is None:
                    return handle, None
            if Path(bound_root).resolve() == Path(scoped_root).resolve():
                return handle, None

            scoped = await self._get_or_spawn_scoped(server_name, Path(scoped_root))
            if scoped is not None and scoped.connected:
                return scoped, None

            return handle, {
                "content": (
                    f"MCP server '{server_name}' is bound to the active "
                    f"workspace ({bound_root}) but this task targets a "
                    f"different workspace ({scoped_root}). Per-workspace "
                    "MCP instance could not be started — switch the "
                    "active workspace, or dispatch without a per-task "
                    "workspace_id. (KAZMA_MCP_SCOPE_GUARD=0 disables "
                    "this guard.)"
                ),
                "is_error": True,
            }
        except CommandKeyRequired as exc:
            return handle, {"content": exc.message, "is_error": True, "refused": True}
        except Exception:
            logger.warning(
                "[MCP] scope guard check failed — denying call (fail-closed)",
                exc_info=True,
            )
            return handle, {
                "content": (
                    "MCP workspace scope guard failed closed: could not verify "
                    "this task's workspace against the bound MCP root. Bind the "
                    "active workspace, retry, or set KAZMA_MCP_SCOPE_GUARD=0."
                ),
                "is_error": True,
            }

    async def _get_or_spawn_scoped(
        self,
        server_name: str,
        scoped_root: Path,
    ) -> MCPServerHandle | None:
        """Serialize clone creation and eviction; concurrent callers share it."""
        lock = self._locks[server_name]
        async with lock:
            lock.folder = True
            try:
                return await self._spawn_scoped_locked(server_name, scoped_root, lock)
            finally:
                lock.folder = False

    async def _spawn_scoped_locked(self, server_name: str, scoped_root: Path, lock: _StartLock) -> MCPServerHandle | None:
        try:
            root_key = str(await asyncio.to_thread(Path(scoped_root).resolve))
        except Exception:
            root_key = str(scoped_root)
        if lock.retired or self.closed or server_name in self.stopped:
            return None
        cache_key = (server_name, root_key)
        existing = self._scoped.get(cache_key)
        if existing is not None and existing.connected and (not existing.process or existing.process.returncode is None):
            self._scoped.move_to_end(cache_key)
            return existing
        if existing is not None:
            try:
                await self._close_handle(self._scoped.pop(cache_key))
            except Exception as exc:
                logger.debug("[MCP] close stale scoped handle failed: %s", await self._failure(existing, exc))

        template = self._server_templates.get(server_name)
        if not template:
            return None
        try:
            from kazma_core.workspace.mcp_rebind import (
                apply_workspace_to_server_config,
                is_workspace_bound_server,
            )
        except Exception:
            return None
        if not is_workspace_bound_server(template):
            return None
        cfg = await asyncio.to_thread(  # the root's path is resolved on disk (audit 2026-10-26 AUD-111)
            apply_workspace_to_server_config, dict(template), root=Path(scoped_root)
        )
        while not lock.retired and len(self._scoped) + self._spawning >= self._MAX_SCOPED:
            idle = next((key for key, h in self._scoped.items() if not h.in_flight), None)
            if idle is None:
                logger.warning("[MCP] scoped capacity busy; refusing a new instance")
                return None
            await self._close_handle(self._scoped.pop(idle))

        digest = hashlib.sha256(root_key.encode("utf-8", errors="replace")).hexdigest()[:8]
        alias = f"{server_name}__scoped_{digest}"
        if lock.retired or self.closed or shutdown.is_shutting_down():
            return None
        transport = cfg.get("transport", "stdio")
        self._spawning += 1
        try:
            if transport == "stdio":
                await self._connect_stdio(alias, dict(cfg, name=server_name))
            elif transport == "sse":
                await self._connect_sse(alias, cfg)
            elif transport in ("streamable_http", "streamable-http", "http"):
                await self._connect_streamable_http(alias, cfg)
            else:
                return None
        except CommandKeyRequired:
            raise
        except Exception as exc:
            reason = await asyncio.to_thread(self._without_secrets, ReplyMask(cfg), _why(exc))
            logger.warning("[MCP] scoped spawn failed server=%s root=%s: %s", server_name, root_key, reason)
            return None
        finally:
            self._spawning -= 1
            pending, lock.pending = lock.pending, None
            if pending is not None:
                await self._close_handle(pending)
        spawned = self._servers.pop(alias, None)
        if spawned is None or not spawned.connected:
            return None
        spawned.workspace_root = Path(cfg["_resolved_workspace"])
        self._scoped[cache_key] = spawned
        logger.info(
            "[MCP] scoped instance server=%s root=%s alias=%s",
            server_name,
            root_key,
            alias,
        )
        return spawned

    async def execute_mcp_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute a tool on a specific MCP server.

        Args:
            server_name: The MCP server name (as configured).
            tool_name: The tool name to call. Accepts BOTH the namespaced
                form (``mcp__<server>__<tool>``, what the LLM sees after
                :meth:`get_all_tool_schemas` namespaces) and the raw form
                (``<tool>``, what the server expects). The namespace prefix
                is stripped before sending so the server recognises the call.
            arguments: Tool arguments.

        Returns:
            Dict with ``content`` (str) and ``is_error`` (bool).
        """
        handle = self._servers.get(server_name)
        if handle is not None:
            server_name = handle.name
            refusal = await _division_refusal(server_name, tool_name)
            if refusal:
                return refusal
        return await self._execute_checked_tool(server_name, tool_name, arguments)

    async def _execute_checked_tool(
        self, server_name: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        handle = self._servers.get(server_name)
        if handle is None or not handle.connected:
            return {
                "content": f"MCP server '{server_name}' not connected.",
                "is_error": True,
            }

        resolved = self.resolve_tool(tool_name, server_name)
        if not resolved:
            return {"content": "MCP tool not found or ambiguous.", "is_error": True, "refused": True}
        routed, scope_err = await self._route_workspace_scope(server_name, handle)
        if scope_err is not None:
            return scope_err
        handle = routed

        # Reserve across the off-loop path check, not only the transport send:
        # a scoped LRU eviction must not close a request preparing to dispatch.
        handle.in_flight += 1
        try:
            return await self._execute_tool_on_handle(handle, server_name, resolved[1], arguments)
        finally:
            handle.in_flight -= 1

    async def _execute_tool_on_handle(
        self, handle: MCPServerHandle, server_name: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Run path checks and the tool call while holding its scoped reservation."""
        raw_tool_name = tool_name

        # Gate filesystem path access BEFORE dispatching to the MCP server.
        # Closes the hole where MCP filesystem tools bypassed the path-grant
        # system (their own allowlist was the only gate).
        denial = await asyncio.to_thread(_gate_mcp_path_access, raw_tool_name, arguments or {})
        if denial is not None:
            return denial

        start = time.monotonic()
        try:
            params: dict[str, Any] = {"name": raw_tool_name, "arguments": arguments if arguments is not None else {}}

            try:
                result = await self._send(handle, "tools/call", params)
            except (MCPBridgeError, httpx.HTTPError) as exc:
                if not any(isinstance(e, _NOT_REACHED) for e in (exc, exc.__cause__)):
                    raise
                logger.warning("[MCP] '%s' can't be reached: %s", server_name, await self._failure(handle, exc))
                raise _NotSent("it can't be reached") from None

            duration_ms = (time.monotonic() - start) * 1000

            # Extract content from MCP result format
            content_parts: list[str] = []
            is_error = False

            if isinstance(result, dict):
                is_error = result.get("isError", False)
                for item in result.get("content", []):
                    if isinstance(item, dict):
                        if item.get("type") == "text":
                            content_parts.append(item.get("text", ""))
                        else:
                            content_parts.append(json.dumps(item, ensure_ascii=False))
                    else:
                        content_parts.append(str(item))

            content = "\n".join(content_parts) if content_parts else json.dumps(result, ensure_ascii=False)

            # Fence untrusted tool output before it reaches the model: MCP
            # servers are external processes whose output is the largest
            # prompt-injection channel in the system. Every comparable path
            # (resources, web fetch, documents, skills) fences; tools/call
            # used to be the one unfenced exception (audit M-P8).
            try:
                from kazma_core.safety.prompt_fence import fence_untrusted

                content = fence_untrusted(
                    content, source=f"mcp_tool:{server_name}/{raw_tool_name}"
                )
            except Exception:
                logger.error("[MCP] prompt fence unavailable; withholding tool output", exc_info=True)
                return {"content": "MCP tool output withheld: the untrusted-content fence is unavailable.",
                        "is_error": True, "outcome": "hard"}

            logger.info(
                "[MCP] Tool '%s' on '%s' → %.0fms (error=%s)",
                tool_name,
                server_name,
                duration_ms,
                is_error,
            )
            try:
                from kazma_core.agent.tool_loop_breaker import classify_mcp_error

                outcome = classify_mcp_error(content, is_error=is_error).value
            except Exception:
                outcome = "hard" if is_error else "ok"
            return {"content": content, "is_error": is_error, "outcome": outcome}

        except _NotSent as exc:
            return {"content": f"Nothing was sent to MCP server '{server_name}': {exc}. "
                               "Call the tool again if it is still needed.",
                    "is_error": True, "refused": True, "not_run": True}
        except _ReplyLimit as exc:
            # Only our own limit message may become the reason in an unknown-outcome answer.
            cause = TimeoutError() if isinstance(exc.__cause__, (TimeoutError, httpx.TimeoutException)) else exc
            reason = described_error(await self._failure(handle, exc), cause, level=logging.WARNING)
            return {"content": f"MCP error:{_servers_words(reason, server_name, raw_tool_name)}",
                    "safe_error": reason, "is_error": True, "outcome": "hard"}
        except MCPBridgeError as exc:
            duration_ms = (time.monotonic() - start) * 1000
            said = await self._failure(handle, exc)
            logger.error("[MCP] Tool '%s' on '%s' failed (%.0fms): %s", tool_name, server_name, duration_ms, said)
            exc_s = str(exc)
            # Huge single-line JSON-RPC (directory_tree on monorepo) is a
            # capacity issue, not tool death — guide the model to native tools.
            if (
                "chunk exceed" in exc_s.lower()
                or "separator is not found" in exc_s.lower()
                or "line exceeds its byte budget" in exc_s
            ):
                return {
                    "content": (
                        f"MCP error: response too large for stdio framing "
                        f"({raw_tool_name}). Prefer native file_list/file_search "
                        f"on a shallow path instead of full-tree MCP calls. "
                        f"Detail:{_servers_words(said, server_name, raw_tool_name)}"
                    ),
                    "is_error": True,
                    "outcome": "policy",
                }
            return {"content": f"MCP error:{_servers_words(said, server_name, raw_tool_name)}",
                    "is_error": True, "outcome": "hard"}

        except Exception as exc:
            duration_ms = (time.monotonic() - start) * 1000
            said = await self._failure(handle, exc)
            logger.error("[MCP] Tool '%s' on '%s' crashed (%.0fms): %s", tool_name, server_name, duration_ms, said)
            return {"content": f"Unexpected error:{_servers_words(said, server_name, raw_tool_name)}",
                    "is_error": True, "outcome": "hard"}

    # ── Introspection ───────────────────────────────────────────────

    def resolve_tool(self, name: str, server: str | None = None) -> tuple[str, str] | None:
        """Resolve advertised names uniquely. Direct raw calls target a specified server."""
        full = name.startswith("mcp__")
        if server and not full:
            handle = self._servers.get(server)
            return (handle.name, name) if handle and handle.connected else None
        found = None
        for key, handle in self._servers.copy().items():
            prefix = f"mcp__{key}__" if full else ""
            if not name.startswith(prefix):
                continue
            leaf = name[len(prefix):]
            if not handle or not handle.connected or not any(
                isinstance(t, dict) and t.get("name") == leaf for t in handle.tools
            ):
                continue
            if not full:
                return handle.name, leaf
            if found is not None and found != (handle.name, leaf):
                return None
            found = handle.name, leaf
        return found if not server or (found and found[0] == server) else None

    def is_mcp_tool(self, tool_name: str) -> bool:
        return self.resolve_tool(tool_name) is not None

    def get_server_for_tool(self, tool_name: str) -> str | None:
        resolved = self.resolve_tool(tool_name)
        return resolved[0] if resolved else None

    def list_servers(self) -> list[dict[str, Any]]:
        """Return status info for all managed servers.

        O3 fix: for stdio transport, verify the process is still alive before
        reporting connected=True. If the process has exited (returncode is not
        None), mark it disconnected to avoid the "reconnect lie" where status
        says connected but the server is dead.
        """
        result = []
        for h in self._servers.copy().values():
            # Health check: stdio transport - verify process is still alive
            if h.transport == "stdio" and h.process is not None:
                if h.process.returncode is not None:
                    # Process has exited - mark disconnected
                    if h.connected:
                        logger.warning(
                            "[MCP] Server '%s' process exited (returncode=%s) — marking disconnected",
                            h.name, h.process.returncode
                        )
                        h.connected = False

            result.append({
                "name": h.name,
                "transport": h.transport,
                "connected": h.connected,
                "tool_count": len(h.tools),
                "trust": h.trust,
            })
        return result

    def get_server_trust(self, server_name: str) -> str:
        """Return the trust level for a server (``trusted`` or ``approval_required``).

        In production (``KAZMA_PRODUCTION=1``), ``trusted`` is honored only
        when the operator explicitly opts in via ``KAZMA_MCP_TRUSTED_IN_PROD=1``
        — every other enforcement layer (YOLO, demo mode) refuses to weaken
        in production, and a flag that silently disables HITL for an entire
        external server should not be the exception (audit L-31).
        """
        handle = self._servers.get(server_name)
        trust = handle.trust if handle else "approval_required"
        if trust == "trusted" and not self._trusted_allowed_in_prod():
            return "approval_required"
        return trust

    @staticmethod
    def _trusted_allowed_in_prod() -> bool:
        from kazma_core.security.boot_guard import env_flag

        if not env_flag("KAZMA_PRODUCTION"):
            return True
        return (os.environ.get("KAZMA_MCP_TRUSTED_IN_PROD") or "").strip().lower() in (
            "1", "true", "yes", "on",
        )

    # ════════════════════════════════════════════════════════════════
    # Internal: stdio transport (pure asyncio)
    # ════════════════════════════════════════════════════════════════

    # The environment a stdio MCP server starts with (audit H-4): one rule
    # for this manager and the Test client, in kazma_core/mcp/child_env.py.
    _MCP_CHILD_ENV_ALLOWLIST = MCP_CHILD_ENV_ALLOWLIST

    @classmethod
    def _build_child_env(cls, name: str, cfg: dict[str, Any]) -> dict[str, str]:
        """Construct the subprocess environment for a stdio MCP server."""
        return mcp_child_env(name, cfg)

    @staticmethod
    def _with_secrets(name: str, cfg: dict[str, Any], lock: _StartLock | None = None) -> dict[str, Any]:
        """*cfg* with its vault pointers replaced by the secrets (kazma_core.mcp.secrets).

        Every transport starts here, so a server never receives a pointer
        as its key, and one whose secret the vault cannot answer fails with
        the field named.
        """
        try:
            resolved = resolve(cfg)
            return dict(resolved, _start_lock=lock) if lock else resolved
        except MCPSecretUnavailable as exc:
            raise MCPBridgeError(str(exc)) from exc

    @staticmethod
    def _without_secrets(mask: ReplyMask, text: str) -> str:
        return redact_secrets(mask_urls_in_text(mask.text(text)))

    async def _failure(self, handle: MCPServerHandle, exc: Exception) -> str:
        """What a failed call says, to the model and the log: an HTTP failure quotes
        its URL, and a server may repeat the key it was sent."""
        return await asyncio.to_thread(self._without_secrets, handle.mask, _why(exc))

    async def _track(self, lock: _StartLock, handle: MCPServerHandle) -> None:
        if lock.retired or self.closed or shutdown.is_shutting_down():
            await self._close_handle(handle)
            raise MCPBridgeError("Start interrupted")
        lock.pending = None if handle.connected else handle

    async def _connect_stdio(self, name: str, cfg: dict[str, Any]) -> int:
        """Spawn an MCP server as a subprocess and perform the handshake."""
        cfg = await asyncio.to_thread(self._with_secrets, name, cfg, self._locks[str(cfg.get("name") or name)])
        lock = cfg.pop("_start_lock")
        command = cfg.get("command", [])
        if not command:
            raise MCPBridgeError(f"stdio server '{name}' requires a 'command' list")

        env = self._build_child_env(name, cfg)
        mask = ReplyMask(cfg, env=env)
        working_dir = cfg.get("working_dir")

        command = await asyncio.to_thread(checked_command, cfg.get("name") or name, cfg)
        logger.info(
            "[MCP] Starting stdio server '%s': %s", name, redacted_argv(command, secret_values(cfg)),
        )

        # MCP JSON-RPC is newline-delimited. A single tool result (e.g.
        # filesystem directory_tree on a large monorepo) is often one giant
        # JSON line. asyncio's default StreamReader limit is 64 KiB, which
        # raises: "Separator is not found, and chunk exceed the limit" and
        # poisons the pipe for all later calls. Raise the limit for MCP only.
        stdio_limit = _message_limit()

        try:
            # Windows fix: asyncio.create_subprocess_exec does NOT resolve
            # .cmd/.bat shim extensions (e.g. npx → npx.cmd), raising a bare
            # FileNotFoundError. Resolve via shutil.which first so the full
            # path (including the .cmd extension) is passed. On Linux/macOS
            # this is a no-op (which returns the path as-is for executables).
            if sys.platform == "win32":
                import shutil as _shutil
                import os as _os  # must be bound before `if resolved:` (PATH prepend)

                resolved = await asyncio.to_thread(lambda: _shutil.which(command[0]))
                if not resolved and command[0].lower() in ("npx", "npx.cmd"):
                    # Node updates can leave PATH pointing at a removed
                    # install dir (2026-09-03: npx vanished machine-wide
                    # mid-update): the one finder also looks where Node's
                    # installer and nvm-windows put it (host_programs).
                    from kazma_core.host_programs import find as _find_program

                    resolved = await asyncio.to_thread(_find_program, "npx")
                if resolved:
                    command = [resolved] + list(command[1:])
                    # The resolved shim's siblings must be findable by the
                    # CHILD too: npx.cmd shells out to `node`, and on
                    # nvm-windows both live in the symlink dir — which a
                    # stale-PATH server process doesn't have. Prepending
                    # the resolved dir fixes '"node" is not recognized'
                    # handshake deaths (2026-09-03).
                    _resolved_dir = _os.path.dirname(resolved)
                    if _resolved_dir:
                        env["PATH"] = (
                            _resolved_dir
                            + _os.pathsep
                            + str(env.get("PATH") or _os.environ.get("PATH", ""))
                        )

            from kazma_core.security.low_integrity import low_command
            from kazma_core.security.process_budget import start_process_async

            # At Low integrity while Kazma's tools run there, for a server
            # started from a folder Low tools can write (its working folder,
            # an argument, its environment: review of the trial, 2 Dec 2026,
            # H1), with its home in the tool home.
            command = await asyncio.to_thread(low_command, command, tool="mcp", cwd=working_dir, env=env,
                                              home=True, only_from_low_folders=True)
            if lock.retired or self.closed or shutdown.is_shutting_down():
                raise MCPBridgeError("Start interrupted")
            # One contained launch on every loop policy. MCP servers are
            # long-lived: per-request deadlines remain on the bridge, while
            # memory and pipe limits hold for their complete lifetime.
            popen, tree = await start_process_async(command, env=env, cwd=working_dir)
            process = _SyncProcessAdapter(popen, tree, stdio_limit)  # type: ignore[assignment]
        except FileNotFoundError as exc:
            hint = ""
            if command[0].lower().startswith(("npx", "node")):
                hint = (
                    " — Node.js/npx is not installed or not on the server's "
                    "PATH. Install Node.js (npx ships with it; the standalone "
                    "'npm i -g npx' package is deprecated and can shadow it), "
                    "then restart the Kazma server."
                )
            raise MCPBridgeError(
                f"Command not found: {command[0]}{hint}"
            ) from exc
        except OSError as exc:
            raise MCPBridgeError(mask.text(f"Failed to start process: {exc}")) from exc

        # Keep one timeout for the handshake and every later request.  A
        # server-specific setting must not silently revert to the generic 60s
        # limit immediately after it connects.
        request_timeout = self._resolve_timeout(
            cfg.get("timeout"),
            env_value=os.environ.get("KAZMA_MCP_TIMEOUT_MS"),
            default=90.0,
            env_is_milliseconds=True,
        )
        handle = MCPServerHandle(
            name=name,
            transport="stdio",
            mask=mask,
            process=process,
            command=command,
            timeout=request_timeout,
        )
        await self._track(lock, handle)

        try:
            # MCP handshake.  The readline wait in ``_send`` defaults to 60s,
            # which is too short for ``npx`` cold starts (npm fetch of a fresh
            # package can take 30-90s on slow networks).  Allow a per-server
            # override via ``cfg["timeout"]`` or the ``KAZMA_MCP_TIMEOUT_MS``
            # env; default 90s for stdio.
            from kazma_core.mcp.spec_client import client_initialize_params

            await self._send(handle, "initialize", client_initialize_params("2024-11-05"), timeout=handle.timeout)
            await self._notify(handle, "notifications/initialized", {})
        except asyncio.CancelledError:
            await self._close_handle(handle)
            raise
        except TimeoutError:
            # npx cold-start or server never replied.  Capture stderr so the
            # user can see WHY (npm fetch failure / missing dependency /
            # bad config) instead of an opaque empty error.
            stderr_tail = await self._drain_stderr(handle, max_bytes=1024)
            reason = "timed out waiting for initialize response"
            if stderr_tail:
                reason += f" — server stderr: {stderr_tail.strip()[:400]}"
            await self._close_handle(handle)
            raise MCPBridgeError(f"Handshake failed for '{name}': {reason}") from None
        except Exception as exc:
            stderr_tail = await self._drain_stderr(handle, max_bytes=1024)
            msg = f"Handshake failed for '{name}': {handle.mask.text(str(exc))}"
            if stderr_tail:
                msg += f" — server stderr: {stderr_tail.strip()[:400]}"
            await self._close_handle(handle)
            raise MCPBridgeError(msg) from None

        try:
            # Discovering tools is part of connection setup.  Do not leave a
            # successfully-handshaken child process behind if this fails.
            result = await self._send(handle, "tools/list", {})
            tools = result.get("tools", []) if isinstance(result, dict) else []
            if not isinstance(tools, list):
                raise MCPBridgeError("tools/list returned a non-list 'tools' field")
            handle.tools = tools
            if process.channel and process.channel.ended:
                raise MCPBridgeError("Server closed stdout (EOF)")
            handle.connected = True
            handle.trust = cfg.get("trust", "approval_required")

            await self._track(lock, handle)
            self._servers[name] = handle
            logger.info("[MCP] Connected to '%s' (stdio, pid=%d, tools=%d)", name, process.pid, len(tools))
            return len(tools)
        except asyncio.CancelledError:
            await self._close_handle(handle)
            raise
        except Exception as exc:
            await self._close_handle(handle)
            raise MCPBridgeError(handle.mask.text(_why(exc))) from None

    # ════════════════════════════════════════════════════════════════
    # Internal: SSE transport
    # ════════════════════════════════════════════════════════════════

    async def _connect_sse(self, name: str, cfg: dict[str, Any]) -> int:
        """Connect to an MCP server over HTTP SSE."""
        cfg = await asyncio.to_thread(self._with_secrets, name, cfg, self._locks[str(cfg.get("name") or name)])
        lock = cfg.pop("_start_lock")
        url = cfg.get("url", "")
        if not url:
            raise MCPBridgeError(f"SSE server '{name}' requires a 'url'")

        headers = dict(cfg.get("headers", {}))
        timeout = self._resolve_timeout(cfg.get("timeout"), default=30.0)

        # ── Inject auth headers from the first-class auth field ──────
        auth = cfg.get("auth", {})
        if auth.get("type") == "bearer" and auth.get("token"):
            headers["Authorization"] = "Bearer " + str(auth["token"])
        elif auth.get("type") == "header" and auth.get("name") and auth.get("value"):
            headers[auth["name"]] = auth["value"]

        http = _MCPClient(
            base_url=url, trust_env=trust_env(url),
            headers=headers,
            timeout=_time_limits(timeout),
            verify=shared_ssl_context(),
        )

        handle = MCPServerHandle(
            name=name,
            transport="sse",
            mask=ReplyMask(cfg, headers=headers),
            http=http,
            url=url,
            timeout=timeout,
        )
        await self._track(lock, handle)

        # MCP handshake
        try:
            from kazma_core.mcp.spec_client import client_initialize_params

            async with _http_deadline(handle):
                await self._send(handle, "initialize", client_initialize_params("2024-11-05"))
                await self._notify(handle, "notifications/initialized", {})
        except Exception as exc:
            await self._close_handle(handle)
            raise MCPBridgeError(f"Handshake failed for '{name}': {handle.mask.text(_why(exc))}") from None

        try:
            # Discovering tools is part of connection setup.  Close the HTTP
            # pool on a malformed/erroring tools/list response.
            result = await self._send(handle, "tools/list", {})
            tools = result.get("tools", []) if isinstance(result, dict) else []
            if not isinstance(tools, list):
                raise MCPBridgeError("tools/list returned a non-list 'tools' field")
            handle.tools = tools
            handle.connected = True
            handle.trust = cfg.get("trust", "approval_required")

            await self._track(lock, handle)
            self._servers[name] = handle
            logger.info("[MCP] Connected to '%s' (sse, url=%s, tools=%d)", name, redacted_url(url), len(tools))
            return len(tools)
        except Exception as exc:
            await self._close_handle(handle)
            raise MCPBridgeError(handle.mask.text(_why(exc))) from None

    # ════════════════════════════════════════════════════════════════
    # Internal: JSON-RPC transport
    # ════════════════════════════════════════════════════════════════

    async def _send(
        self,
        handle: MCPServerHandle,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        """Send a JSON-RPC request and return the result.

        Args:
            timeout: Optional per-call override (seconds) for the response
                read.  Used by the stdio handshake to give ``npx`` cold
                starts enough time to fetch the package before the default
                read timeout fires.
        """
        if handle.read_lock.retired:
            raise _NotSent("its settings changed while this call waited for its turn")
        request = _jsonrpc_request(method, params)
        raw = json.dumps(request) + "\n"
        handle.in_flight += 1
        handle.sending += 1
        handle.called_at = time.monotonic()
        try:
            if handle.transport == "stdio":
                result = await self._send_stdio(handle, raw, timeout=timeout)
            elif handle.transport == "streamable_http":
                result = await self._send_streamable_http(handle, raw, initializing=method == "initialize")
            else:
                result = await self._send_sse(handle, raw)
            return handle.mask.tools(result) if method == "tools/list" else handle.mask(result)
        finally:
            handle.in_flight -= 1
            handle.sending -= 1
            if handle.read_lock.retired and not handle.sending:
                handle.drained.set()

    @staticmethod
    def _resolve_timeout(
        configured: Any,
        *,
        default: float,
        env_value: str | None = None,
        env_is_milliseconds: bool = False,
    ) -> float:
        """Resolve a positive timeout without letting malformed config leak resources."""
        value = configured
        if value is None and env_value:
            value = env_value
        try:
            seconds = float(value) if value is not None else default
            if env_value and configured is None and env_is_milliseconds:
                seconds /= 1000.0
            if seconds > 0:
                return seconds
        except (TypeError, ValueError):
            pass
        return default

    async def _drain_stderr(self, handle: MCPServerHandle, *, max_bytes: int = 2048) -> str:
        """Best-effort non-blocking read of a stdio server's stderr.

        Used by the handshake failure path so the user can see WHY an MCP
        server didn't respond (npm fetch failure, missing dependency, bad
        config, expired token) instead of an opaque empty error message.
        Returns up to ``max_bytes`` of whatever is buffered.  Never raises.
        """
        proc = getattr(handle, "process", None)
        if proc is None or not getattr(proc, "stderr", None):
            return ""
        try:
            stderr = proc.stderr
            # asyncio StreamReader: read() is a COROUTINE — the old sync
            # thread path str()'d the coroutine object itself, so failure
            # alerts showed "<coroutine object StreamReader.read at 0x…>"
            # instead of the server's actual error text. Await it directly.
            if not isinstance(stderr, _SyncReaderAdapter) and asyncio.iscoroutinefunction(getattr(stderr, "read", None)):
                try:
                    data = await asyncio.wait_for(stderr.read(max_bytes), timeout=0.25)
                except TimeoutError:
                    return ""
                if isinstance(data, (bytes, bytearray)):
                    return handle.mask.text(bytes(data).decode("utf-8", errors="replace"))
                return handle.mask.text(str(data or ""))

            read_result: dict[str, str] = {"data": ""}

            def _sync_read() -> None:
                try:
                    if hasattr(stderr, "read1"):
                        data = stderr.read1(max_bytes)
                    else:
                        data = stderr.read(max_bytes)
                    if isinstance(data, bytes):
                        read_result["data"] = data.decode("utf-8", errors="replace")
                    elif data:
                        read_result["data"] = str(data)
                except Exception:
                    pass

            # ``read1`` on a pipe blocks until output arrives.  This is used
            # while reporting a failure, so diagnostics must never turn a
            # bounded handshake timeout into an unbounded hang.
            thread = threading.Thread(target=_sync_read, daemon=True, name="mcp-stderr")
            if isinstance(proc, _SyncProcessAdapter) and proc.channel:
                proc.channel.threads.append(thread)
            thread.start()
            await asyncio.to_thread(thread.join, 0.25)
            return handle.mask.text(read_result["data"])
        except Exception:
            return ""

    @staticmethod
    async def _write_stdin(proc: Any, raw: str, job=None) -> None:
        """Write one JSON-RPC line to a stdio server's stdin and drain.

        A server whose process has ended refuses the write ("Broken pipe")
        or the read finds its stdout closed, whichever comes first (a race,
        2026-11-20): both are the server having exited, said as one."""
        try:
            if isinstance(proc, _SyncProcessAdapter) and proc.channel:
                return await proc.channel.send(raw, job)
            proc.stdin.write(raw.encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            code = getattr(proc, "returncode", None)
            ended = f" (exit code {code})" if code is not None else ""
            raise MCPBridgeError(f"The server's process ended{ended}: it closed stdin and stdout") from exc

    async def _notify(self, handle: MCPServerHandle, method: str, params: dict[str, Any]) -> None:
        """Send a JSON-RPC notification (no response expected)."""
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        raw = json.dumps(msg) + "\n"

        if handle.transport == "stdio":
            proc = handle.process
            if proc is None or proc.stdin is None:
                return
            # Bounded write: a server that stops reading stdin used to park
            # the call forever once the pipe buffer filled (the read side
            # was time-bounded; the write side was not) — audit L-30.
            try:
                async with asyncio.timeout(handle.timeout):
                    await self._write_stdin(proc, raw)
            except TimeoutError:
                raise MCPBridgeError(
                    f"Server '{handle.name}' is not reading stdin (write timeout)"
                )
        elif handle.transport == "sse" and handle.http is not None:
            await _post(handle, request_address(handle.url, "/notifications"), raw, {"Content-Type": "application/json"})
        elif handle.transport == "streamable_http" and handle.http is not None:
            # Streamable HTTP accepts notifications as POSTs that expect no
            # JSON-RPC result (HTTP 202). Best-effort.
            headers = {"Content-Type": "application/json"}
            if handle.session_id:
                headers["Mcp-Session-Id"] = handle.session_id
            try:
                async with asyncio.timeout(handle.timeout):  # some servers hold this answer open
                    await _post(handle, handle.url, raw, headers)
            except Exception as exc:  # noqa: BLE001
                logger.debug("[MCP] streamable_http notify failed for '%s': %s", handle.name,
                             await self._failure(handle, exc))

    async def _send_stdio(self, handle: MCPServerHandle, raw: str, *, timeout: float | None = None) -> Any:
        """Send a JSON-RPC message over stdio and read the response.

        Args:
            timeout: Optional per-call read timeout (seconds). Defaults to
                60s — the stdio handshake passes a longer value (90s by
                default, ``KAZMA_MCP_TIMEOUT_MS``) so ``npx`` cold starts
                that fetch packages on first run don't get killed mid-fetch.
        """
        proc = handle.process
        if proc is None or proc.stdin is None or proc.stdout is None:
            raise MCPBridgeError(f"stdio process '{handle.name}' not running")

        request = json.loads(raw)
        async with handle.read_lock:
            handle.called_at = time.monotonic()  # The limit counts from this call's turn.
            if not isinstance(proc, _SyncProcessAdapter):
                try:
                    await self._write_stdin(proc, raw)
                    return _jsonrpc_parse(await proc.stdout.readline())
                except ValueError as exc:
                    handle.connected = False
                    raise MCPBridgeError(str(exc)) from exc
            if handle.process is not proc or (proc.channel and proc.channel.ended):
                raise _NotSent("its connection ended, nothing was sent")
            pipe = proc.channel = proc.channel or _Stdio(self, handle)
            key = request.get("id")
            pipe.job = Future()
            if key is not None:
                pipe.context = contextvars.copy_context()
                pipe.key = str(key)
                pipe.waiter = pipe.loop.create_future()
            try:
                async with asyncio.timeout(timeout or handle.timeout) as pipe.limit:
                    await self._write_stdin(proc, raw, pipe.job)
                    if key is None:
                        return
                    data = await asyncio.shield(pipe.waiter)
                    if isinstance(data, Exception):
                        raise data
            except asyncio.CancelledError:
                if key is not None and request.get("method") != "initialize" and not pipe.job.cancelled() and not pipe.ended:
                    if not pipe.waiter.done():
                        pipe.owed.add(pipe.key)
                    pipe.start(pipe.reply(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                                     "params": {"requestId": key}}) + "\n"))
                raise
            except (MCPBridgeError, OSError, ValueError, EOFError, RecursionError, RuntimeError) as exc:
                pipe.end(exc)
                stderr_snippet = await self._drain_stderr(handle, max_bytes=2048)
                reason = "timed out" if isinstance(exc, TimeoutError) else str(exc)
                if isinstance(exc, EOFError) and proc.returncode is None:
                    await asyncio.sleep(0.05)  # Windows can publish the exit code just after closing the pipes.
                if isinstance(exc, EOFError) and (code := proc.returncode) is not None:
                    reason = f"exited with code {code}"
                raise MCPBridgeError(
                    f"stdio read error for '{handle.name}': {reason}\nstderr: {stderr_snippet[:500]}"
                ) from exc
            finally:
                pipe.waiter = pipe.context = pipe.limit = None
                if pipe.sampling:
                    await cancel_all_and_wait([pipe.sampling], what="MCP sampling", timeout=1)
            return _jsonrpc_parse(data)

    async def _send_sse(self, handle: MCPServerHandle, raw: str) -> Any:
        """Send a JSON-RPC message over SSE and read the response."""
        body = ""
        try:
            async with _http_deadline(handle):
                resp, body = await _post(handle, request_address(handle.url, "/jsonrpc"), raw,
                                         {"Content-Type": "application/json"})
            resp.raise_for_status()
            return _jsonrpc_parse(body)
        except httpx.HTTPError as exc:
            if isinstance(exc, _LOST_CONNECTION):
                handle.connected = False
            detail = ""
            if isinstance(exc, httpx.HTTPStatusError):
                try:
                    detail = handle.mask.text(body).strip().replace("\n", " ")[:400]
                except Exception:
                    pass
            suffix = f" — response: {detail}" if detail else ""
            raise MCPBridgeError(
                f"SSE request to '{handle.name}' failed: {_why(exc)}{suffix}"
            ) from exc

    # ── Streamable HTTP transport (MCP 2025-03-26 spec) ──────────────
    #
    # The Streamable HTTP transport uses a SINGLE POST endpoint. The server
    # responds with an SSE stream (text/event-stream) carrying JSON-RPC
    # messages as ``data:`` frames, or a plain JSON body for simple
    # responses. A server-assigned ``Mcp-Session-Id`` header (returned on
    # initialize) must be echoed on subsequent requests.

    async def _connect_streamable_http(self, name: str, cfg: dict[str, Any]) -> int:
        """Connect to an MCP server over the Streamable HTTP transport."""
        cfg = await asyncio.to_thread(self._with_secrets, name, cfg, self._locks[str(cfg.get("name") or name)])
        lock = cfg.pop("_start_lock")
        url = cfg.get("url", "")
        if not url:
            raise MCPBridgeError(f"Streamable HTTP server '{name}' requires a 'url'")

        headers = dict(cfg.get("headers", {}))
        headers.setdefault("Accept", "application/json, text/event-stream")
        timeout = self._resolve_timeout(cfg.get("timeout"), default=30.0)

        auth = cfg.get("auth", {})
        if auth.get("type") == "bearer" and auth.get("token"):
            headers["Authorization"] = "Bearer " + str(auth["token"])
        elif auth.get("type") == "header" and auth.get("name") and auth.get("value"):
            headers[auth["name"]] = auth["value"]

        # OAuth 2.1 (MCP authorization spec): when no static token is set,
        # reuse a stored OAuth token (auto-refreshed when expired). A static
        # token always wins so operators can pin a PAT when preferred.
        sign_in_again = ""
        if "Authorization" not in headers:
            try:
                from kazma_core.mcp.oauth import get_valid_token, oauth_status, sign_in_message

                oauth_token = await get_valid_token(name, resource_url=url)
                if oauth_token:
                    headers["Authorization"] = f"Bearer {oauth_token}"
                else:  # said when the server refuses: its 401 holds what the login needs
                    sign_in_again = sign_in_message(await asyncio.to_thread(oauth_status, name, resource_url=url))
            except Exception as exc:  # noqa: BLE001
                logger.debug("[MCP] OAuth token lookup skipped for '%s' (%s)", name, type(exc).__name__)

        http = _MCPClient(
            base_url=url, trust_env=trust_env(url),
            headers=headers,
            timeout=_time_limits(timeout),
            verify=shared_ssl_context(),
        )

        handle = MCPServerHandle(
            name=name,
            transport="streamable_http",
            mask=ReplyMask(cfg, headers=headers),
            http=http,
            url=url,
            timeout=timeout,
        )
        await self._track(lock, handle)

        # MCP handshake — initialize captures the session id from the response.
        try:
            from kazma_core.mcp.spec_client import client_initialize_params

            await self._send(handle, "initialize", client_initialize_params("2025-03-26"))
            await self._notify(handle, "notifications/initialized", {})
        except Exception as exc:
            # MCP OAuth discovery: when the server answers 401 with a Bearer
            # resource_metadata challenge, remember it so the UI can offer an
            # OAuth login instead of a dead "401" message.
            resp = getattr(exc, "response", None)
            if resp is not None and getattr(resp, "status_code", None) == 401:
                www_auth = resp.headers.get("www-authenticate", "")
                if not lock.retired and "bearer" in www_auth.lower():
                    self._oauth_challenges[name] = handle.mask.text(www_auth)
                if sign_in_again:
                    await self._close_handle(handle)
                    raise MCPBridgeError(sign_in_again) from None
            await self._close_handle(handle)
            raise MCPBridgeError(f"Handshake failed for '{name}': {handle.mask.text(_why(exc))}") from None

        try:
            result = await self._send(handle, "tools/list", {})
            tools = result.get("tools", []) if isinstance(result, dict) else []
            if not isinstance(tools, list):
                raise MCPBridgeError("tools/list returned a non-list 'tools' field")
            handle.tools = tools
            handle.connected = True
            handle.trust = cfg.get("trust", "approval_required")

            await self._track(lock, handle)
            self._servers[name] = handle
            logger.info(
                "[MCP] Connected to '%s' (streamable_http, url=%s, session=%s, tools=%d)",
                name, redacted_url(url), handle.mask.text(handle.session_id) or "?", len(tools),
            )
            return len(tools)
        except Exception as exc:
            await self._close_handle(handle)
            raise MCPBridgeError(handle.mask.text(_why(exc))) from None

    async def _send_streamable_http(self, handle: MCPServerHandle, raw: str, *, initializing: bool = False) -> Any:
        """POST a JSON-RPC request to the streamable HTTP endpoint.

        Reads the response as either an SSE stream (collecting ``data:``
        frames until the JSON-RPC result) or a plain JSON body. Captures and
        stores the ``Mcp-Session-Id`` header for subsequent requests.
        """
        headers = {"Content-Type": "application/json"}
        if handle.session_id:
            headers["Mcp-Session-Id"] = handle.session_id

        async with _http_deadline(handle, serialize=True):
            resp, body = await _post(handle, handle.url, raw, headers)
            # While connecting only: a tool call is never sent a second time.
            if initializing and not_here(resp) and (other := with_the_other_slash(handle.url, resp)):
                again, other_body = await _post(handle, other, raw, headers)
                if not not_here(again):
                    handle.url, resp, body = other, again, other_body
            # Persist the session id once we see it.
            sid = resp.headers.get("mcp-session-id")
            if sid and not handle.session_id:
                handle.session_id = sid
            if resp.status_code == 404 and handle.session_id:
                handle.connected = False  # the server ended this session: the sweeper opens another
            resp.raise_for_status()

            ctype = (resp.headers.get("content-type") or "").lower()
            if "text/event-stream" in ctype:
                return self._parse_sse_stream(body, handle)
            # Plain JSON response.
            return _jsonrpc_parse(body)

    @staticmethod
    def _parse_sse_stream(body: str, handle: MCPServerHandle) -> Any:
        """Extract the JSON-RPC result from an SSE response body.

        Streamable HTTP may interleave notifications, pings, and the final
        result. We scan ``data:`` frames and return the first JSON-RPC object
        that carries a ``result`` or ``error`` for our request id.
        """
        import json as _json

        for chunk in body.split("\n\n"):
            data_lines = []
            for line in chunk.splitlines():
                if line.startswith("data:"):
                    data_lines.append(line[5:].strip())
            if not data_lines:
                continue
            try:
                payload = _json.loads("\n".join(data_lines))
            except _json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and ("result" in payload or "error" in payload):
                if "error" in payload:
                    err = payload["error"]
                    raise MCPBridgeError(
                        f"MCP error {err.get('code')}: {err.get('message', '')}"
                    )
                return payload.get("result")
        # No result frame found — return an empty result so callers degrade.
        return {}


# ══════════════════════════════════════════════════════════════════════════
# UnifiedToolExecutor — single execute() for local + MCP
# ══════════════════════════════════════════════════════════════════════════


class UnifiedToolExecutor:
    """Routes tool calls to LocalToolRegistry or AsyncMCPManager.

    The LangGraph tool_worker node calls ``execute(name, args)`` and this
    class transparently dispatches to the right backend:

      1. If ``name`` is in the local registry → execute locally.
      2. If ``name`` is an MCP tool → execute via MCP.
      3. Otherwise → return an error dict.

    Usage::

        local = LocalToolRegistry(include_builtins=True)
        mcp = AsyncMCPManager()
        await mcp.connect_from_config(config["mcp"]["servers"])

        executor = UnifiedToolExecutor(local=local, mcp=mcp)

        # Single merged schema list for the LLM
        defs = executor.get_tool_definitions()

        # Transparent execution
        result = await executor.execute("file_read", {"path": "/tmp"})
        result = await executor.execute("mcp_tool_name", {"arg": "val"})
    """

    def __init__(
        self,
        local: Any = None,
        mcp: AsyncMCPManager | None = None,
        rbac: Any = None,
    ) -> None:
        if mcp is None:
            # Always carry an MCP manager so callers can connect servers
            # after construction (e.g. KazmaAgent.connect_mcp_servers).
            mcp = AsyncMCPManager()
        self._local = local
        self._mcp = mcp
        set_active_mcp_manager(mcp)
        # Original configs (pre-rebind templates) for workspace rebind
        self._server_configs: dict[str, dict[str, Any]] = getattr(mcp, "_server_templates", {})

        # Accepted for callers that still pass one; execute() asks it nothing
        # (see execute: the principal never came from a trusted source).
        self._rbac = rbac

    @property
    def mcp(self) -> AsyncMCPManager:
        """The underlying MCP manager.

        UnifiedToolExecutor delegates *some* MCP surface (is_server_connected,
        connect_server) but not all of it -- ``connect_from_config`` and
        ``connection_errors`` live only on the manager. A caller that needs
        those had to reach for ``_mcp``, and reaching for a private is how the
        reconnect supervisor was first wired to an object that silently
        answered "no errors, nothing connected" forever.
        """
        return self._mcp

    # ── MCP server lifecycle (delegates to AsyncMCPManager) ─────────

    async def connect_server(
        self, server_config: dict[str, Any], *, root: Path | None = None, automatic: bool = False,
    ) -> int:
        """Connect a single MCP server and register its tools.

        The manager starts a workspace-bound server (filesystem MCP) on the
        active workspace, or on *root* (:meth:`AsyncMCPManager.connect_from_config`). The
        config is kept as given so Switch Repo can rebind it.
        """
        if self._mcp is None:
            return 0

        name = str(server_config.get("name") or "unnamed")
        revisions = getattr(self._mcp, "revisions", {})
        revision = revisions.get(name)
        try:
            from kazma_core.workspace.mcp_rebind import install_mcp_workspace_rebind

            # Listener registration is thread-safe; successful handshakes,
            # rather than installation, record the verified roots.
            await asyncio.to_thread(install_mcp_workspace_rebind, self)
        except Exception as exc:  # noqa: BLE001 -- the server still connects
            logger.debug("[Unified] workspace MCP rebind not installed: %s", exc)

        options: dict[str, Any] = {"root": root} if root is not None else {}
        if revision != revisions.get(name):
            return 0
        # Boot and rebind skip stopped servers. A direct Start lets retries resume.
        if not automatic and name in getattr(self._mcp, "stopped", ()):
            options["restart_stopped"] = True
        return await self._mcp.connect_from_config([dict(server_config)], **options)

    def list_servers(self) -> list[dict[str, Any]]:
        """Return status info for all managed MCP servers."""
        if self._mcp is None:
            return []
        return self._mcp.list_servers()

    # ── Unified schema list ─────────────────────────────────────────

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        """Return a single merged list of OpenAI-format tool schemas.

        Local tools come first, then MCP tools.  The ``_mcp_server``
        internal key is stripped so the LLM sees a clean list.
        """
        defs: list[dict[str, Any]] = []

        # Local tools
        if self._local is not None:
            defs.extend(self._local.get_tool_definitions())

        # MCP tools (strip _mcp_server hint)
        if self._mcp is not None:
            defs.extend(self._mcp.get_clean_schemas())

        return defs

    # ── Unified execution ───────────────────────────────────────────

    def cannot_start(self, name: str, arguments: Any) -> str | None:
        """Why a call of *name* cannot start, or None (the chat graph asks before its card).
        A tool of a set-up server that is down is left to :meth:`execute`: the graph still offers it."""
        if self._local is not None and self._local.get_tool(name) is not None:
            return self._local.cannot_start(name, arguments)
        if not isinstance(self._mcp, AsyncMCPManager) or self._mcp.is_mcp_tool(name):
            return None
        up = {server for server, handle in self._mcp._servers.copy().items() if handle.connected}
        if any(name.startswith(f"mcp__{server}__") for server in {*self._mcp._server_templates} - up) or any(
                tool["function"]["name"] == name for tool in self.get_tool_definitions()):
            return None
        return f"Error: There is no tool named '{name[:80]}'."

    @chaos_injection(InjectionTarget.TOOL_EXECUTOR)
    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Execute a tool by name, routing to local or MCP.

        Routing priority:
          1. Local registry (in-process, fastest)
          2. MCP manager (subprocess or SSE)

        Args:
            tool_name: The tool name as it appears in the schema.
            arguments: Tool arguments dict.

        Returns:
            Dict with ``content`` (str) and ``is_error`` (bool).
        """
        if arguments is None:
            arguments = {}
        # The arguments are the tool's, whole (audit 2026-10-26 AUD-001). This
        # method popped "user_id", "division", "resource" and "action" as RBAC
        # context, so email_send(action="draft") reached the tool without its
        # action and sent the mail the human had approved as a draft. The RBAC
        # check those keys fed ran only when the MODEL named a user_id: an
        # authorization decided by model-written text, which protected nothing.

        # ── Try local first ────────────────────────────────────────
        if self._local is not None:
            local_tool = self._local.get_tool(tool_name)
            if local_tool is not None:
                logger.debug("[Unified] Routing '%s' → local", tool_name)
                return await self._local.execute(tool_name, arguments)

        # ── Try MCP ────────────────────────────────────────────────
        if self._mcp is not None:
            # An MCP server's tool is a host tool (Spaces S1-20): the server
            # is a command Kazma runs as itself, for every space.
            from kazma_core.spaces.scope import spaces_enforced
            from kazma_core.spaces.tools import tool_refusal

            checked = spaces_enforced() and self._mcp.is_mcp_tool(tool_name)
            if checked:
                refusal = await asyncio.to_thread(tool_refusal, tool_name)
                if refusal is not None:
                    return {"content": refusal, "is_error": True, "refused": True}
            server_name = self._mcp.get_server_for_tool(tool_name)
            if server_name:
                resolved = self._mcp.resolve_tool(tool_name) if isinstance(self._mcp, AsyncMCPManager) else None
                leaf = resolved[1] if resolved else _mcp_raw_tool_name(tool_name)
                full = f"mcp__{server_name}__{leaf}"
                if checked and full != tool_name:
                    refusal = await asyncio.to_thread(tool_refusal, full)
                    if refusal is not None:
                        return {"content": refusal, "is_error": True, "refused": True}
                refusal = await _division_refusal(server_name, full)
                if refusal:
                    return refusal
                # ── HITL gate for MCP tools ──────────────────────────
                # MCP tools are runtime-discovered. A read-shaped name is not
                # an approval. Skip the bus only when this call was actually
                # approved (``_hitl_approved_ctx``, YOLO, or a thread grant)
                # or the operator allowlisted the name. The graph-authority
                # flag is set for the whole turn and is not that approval.
                # An explicitly trusted server (trust: trusted) skips it for its
                # ordinary reads only: a change or an unclear name asks.
                # We NEVER trust _hitl_approved from LLM args (prompt-injection
                # risk); only the ContextVar set after interrupt() is honored.
                arguments.pop("_hitl_approved", None)
                try:
                    from kazma_core.agent.tool_hooks import apply_pre_tool_hooks

                    _denied, arguments = await apply_pre_tool_hooks(
                        tool_name, arguments, full_tool_name=full
                    )
                    if _denied is not None:
                        if isinstance(_denied, dict):
                            _denied.setdefault("refused", True)
                        return _denied
                except Exception:
                    logger.debug("[Unified] pre-tool hook failed", exc_info=True)
                from kazma_core.agent.tool_registry import _hitl_approved_ctx, claim_call_authority

                # This call's approval only (SW-S01): never the work it starts.
                # The hook has already produced the final MCP arguments, so a
                # rewrite invalidates the graph approval and reaches the bus.
                _hitl_already_approved = claim_call_authority(
                    _hitl_approved_ctx, tool_name, arguments
                )
                _unasked_by: str | None = None
                _tid = ""
                if not _hitl_already_approved:
                    try:
                        from kazma_core.safety.hitl import get_current_thread_id, standing_approval

                        _tid = get_current_thread_id() or ""
                        # YOLO, a task grant, and a per-tool grant are
                        # recorded approvals of this call. The graph-authority
                        # flag is not: it is set for the whole tool-worker
                        # turn, including tools the graph never asked about.
                        # The grants are settings reads (audit 2026-10-26 AUD-111).
                        if _tid:
                            _unasked_by = await asyncio.to_thread(standing_approval, _tid, tool_name)
                        if _unasked_by:
                            _hitl_already_approved = True
                    except Exception:
                        logger.debug("[Unified] approval-grant check skipped", exc_info=True)
                # Outside the admin's personal space a server's tool asks
                # whatever its trust or the allowlist say (2026-12,
                # ``spaces.tools.mcp_asks_here``).
                from kazma_core.spaces.tools import mcp_asks_here

                _asks_here = mcp_asks_here(full)
                _server_trusted = (
                    not _asks_here
                    and self._mcp.get_server_trust(server_name) == "trusted"
                    # Both: an ambiguous full name is cut at its first division.
                    and _is_ordinary_read(full) and _is_ordinary_read(tool_name)
                )
                _allowlisted = not _asks_here and mcp_safe_allowlisted(tool_name)
                if _unasked_by and not _server_trusted and not _allowlisted:
                    # A card would have asked: the standing approval skipped it.
                    from kazma_core.safety.unasked import note_ran_without_asking

                    note_ran_without_asking(full, _tid, _unasked_by)
                if not _hitl_already_approved and not _server_trusted:
                    # The server picks the name. A read-shaped name
                    # (``read_env``, ``get_ssh_key``) used to run on a chat
                    # turn because the turn-wide graph-authority flag cleared
                    # this gate after ``requires_approval`` had trusted the
                    # classifier. Allowlist is the only name-based skip.
                    # Production mode does not add names to it.
                    _tier = classify_mcp_tool(full)
                    logger.debug(
                        "[MCP] %s classified %s — HITL unless allowlisted "
                        "or this call was approved",
                        tool_name,
                        _tier,
                    )
                    force_hitl = not _allowlisted
                    if force_hitl:
                        denial = await asyncio.to_thread(
                            mcp_path_preflight, tool_name.removeprefix(f"mcp__{server_name}__"), arguments, chat=False,
                        )
                        if denial:
                            return denial
                        try:
                            import json as _json

                            from kazma_core.swarm.safety import get_safety, take_card_reason

                            safety = get_safety()
                            if safety.enabled:
                                # force_danger=True: MCP tool names (write_file,
                                # run_command, …) are not in the static
                                # _EXTENDED_DANGER set (file_write, shell_exec).
                                approved = await safety.check(
                                    tool_name=tool_name,
                                    # The id is minted by check(), never read
                                    # from the arguments (Swarm audit SW-S02);
                                    # the card bounds the arguments (SW-S03).
                                    tool_args=_json.dumps(arguments, default=str),
                                    worker_name=f"mcp:{server_name}",
                                    force_danger=True,
                                )
                                if not approved:
                                    return {
                                        "content": f"MCP tool '{tool_name}' denied by HITL approval gate.",
                                        "is_error": True,
                                        **take_card_reason(),
                                        "refused": True,
                                    }
                        except Exception as _e:
                            logger.debug("Safety check failed for MCP tool %s: %s", tool_name, _e)
                            return {
                                "content": f"MCP tool '{tool_name}' blocked — SafetyMiddleware unavailable.",
                                "is_error": True,
                                "refused": True,
                            }

                logger.debug("[Unified] Routing '%s' → MCP server '%s'", tool_name, server_name)
                from kazma_core.agent.dispatch_effects import note_effect_invocation

                note_effect_invocation(tool_name)
                dispatch = (
                    self._mcp._execute_checked_tool
                    if isinstance(self._mcp, AsyncMCPManager)
                    else self._mcp.execute_mcp_tool
                )
                _mcp_result = await dispatch(server_name, tool_name, arguments)
                if _mcp_result.get("refused"):
                    return _mcp_result
                _was_error = bool(_mcp_result.get("is_error"))
                try:
                    from kazma_core.agent.tool_hooks import apply_post_tool_hooks

                    _mcp_result = await apply_post_tool_hooks(
                        tool_name, arguments, _mcp_result, full_tool_name=full
                    )
                except Exception:
                    logger.debug("[Unified] post-tool hook failed", exc_info=True)
                if _was_error or _mcp_result.get("is_error"):
                    from kazma_core.safety.side_effects import is_read_only

                    _mutating = not is_read_only(tool_name)
                    if _mutating:
                        # A server error does not prove its write never happened.
                        # Keep this fact even if an output hook rewrites the error.
                        _mcp_result["effect_uncertain"] = True
                return _mcp_result

        # ── Not found ──────────────────────────────────────────────
        available_local = []
        available_mcp = []
        if self._local is not None:
            available_local = [t["name"] for t in self._local.list_tools()]
        if self._mcp is not None:
            available_mcp = list(self._mcp.get_tool_server_map().keys())

        if tool_name in available_mcp:
            servers = sorted({schema["_mcp_server"] for schema in self._mcp.get_all_tool_schemas()
                              if schema["function"]["name"] == tool_name})
            names = ", ".join(map(repr, servers))
            message = f"This MCP tool name is ambiguous between servers {names}. Please rename one server."
            logger.warning("%s", message)
            return {"content": message, "is_error": True, "refused": True}
        all_available = available_local + available_mcp
        return {
            "content": f"Tool '{tool_name}' not found. Available: {all_available[:20]}",
            "is_error": True,
            "refused": True,
        }

    # ── Introspection ───────────────────────────────────────────────

    def list_all_tools(self) -> list[dict[str, str]]:
        """List all tools from both backends."""
        tools: list[dict[str, str]] = []
        if self._local is not None:
            for t in self._local.list_tools():
                tools.append({**t, "backend": "local"})
        if self._mcp is not None:
            for server in self._mcp.list_servers():
                for tool_name in self._mcp.get_tool_server_map():
                    if self._mcp.get_server_for_tool(tool_name) == server["name"]:
                        tools.append(
                            {
                                "name": tool_name,
                                "description": "",
                                "category": "mcp",
                                "backend": f"mcp:{server['name']}",
                            }
                        )
        return tools

    @property
    def connected(self) -> bool:
        """True if at least one backend has tools."""
        has_local = self._local is not None and self._local.tool_count > 0
        has_mcp = self._mcp is not None and any(s["connected"] for s in self._mcp.list_servers())
        return has_local or has_mcp

    @property
    def tool_count(self) -> int:
        """Total number of tools across both backends."""
        count = 0
        if self._local is not None:
            count += self._local.tool_count
        if self._mcp is not None:
            count += len(self._mcp.get_tool_server_map())
        return count

    def list_tools(self) -> list[dict[str, str]]:
        """Return a merged summary of every tool (local + MCP).

        Each entry has ``name``, ``description``, ``category`` and ``server``
        keys so callers (e.g. the MCP settings UI) can render the full tool
        inventory through this single public method.
        """
        tools: list[dict[str, str]] = []
        if self._local is not None:
            for t in self._local.list_tools():
                entry = dict(t)
                entry.setdefault("category", "local")
                entry["server"] = "local"
                tools.append(entry)
        if self._mcp is not None:
            for tool_name, server_name in self._mcp.get_tool_server_map().items():
                description = ""
                for handle in self._mcp._servers.values():
                    if handle.name != server_name:
                        continue
                    raw_tool_name = tool_name.removeprefix(
                        f"mcp__{server_name}__"
                    )
                    for tool in handle.tools:
                        if (
                            isinstance(tool, dict)
                            and tool.get("name") == raw_tool_name
                        ):
                            description = tool.get("description", "")
                            break
                    break
                tools.append(
                    {
                        "name": tool_name,
                        "description": description[:120],
                        "category": "mcp",
                        "server": server_name,
                    }
                )
        return tools

    def get_mcp_tools_for_server(self, server_name: str) -> list[dict[str, str]]:
        """Return ``[{name, description}]`` for the tools of a specific MCP server.

        Replaces the previous direct ``agent.tools._tools.values()`` access
        from the UI layer.
        """
        tools: list[dict[str, str]] = []
        if self._mcp is None:
            return tools
        for handle in self._mcp._servers.values():
            if handle.name != server_name:
                continue
            for tool in handle.tools:
                tools.append(
                    {
                        "name": tool.get("name", ""),
                        "description": tool.get("description", ""),
                    }
                )
        return tools

    def is_server_connected(self, name: str) -> bool:
        """Return True if an MCP server with ``name`` is currently connected."""
        if self._mcp is None:
            return False
        return any(s["name"] == name and s["connected"] for s in self._mcp.list_servers())

    async def disconnect_server(self, name: str, *, forget_config: bool = True) -> bool:
        """Disconnect a single MCP server by name.

        Returns True if a server was disconnected.
        """
        if self._mcp is None:
            return False
        disconnected = await self._mcp.disconnect_server(name, edited=not forget_config, clones=forget_config)
        if forget_config and self._server_configs is not getattr(self._mcp, "_server_templates", None):
            # A manually stopped/deleted workspace-bound server must not be
            # resurrected by the next workspace-switch rebind event.
            self._server_configs.pop(name, None)
        return disconnected

    async def disconnect_all(self) -> None:
        """Shutdown all backends."""
        if self._mcp is not None:
            await self._mcp.shutdown()
        self._server_configs.clear()
        # Local registry needs no cleanup
