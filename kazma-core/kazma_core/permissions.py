"""Permission Manager — Manages per-user tool permission allowlists via YAML.

Permissions are persisted in a YAML file. Each user has an independent
allow-list (or the shared ``default`` user is used when no user is
specified).
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import yaml

__all__ = [
    "PermissionManager",
    "permissions_enforce_requested",
    "should_enforce_permissions",
]

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG = Path(__file__).resolve().parent.parent.parent / "kazma-permissions.yaml"


def permissions_enforce_requested() -> bool:
    """True when the operator opted into fail-closed YAML tool permissions."""
    import os

    return (os.environ.get("KAZMA_PERMISSIONS_ENFORCE") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def should_enforce_permissions(pm: PermissionManager | None = None) -> bool:
    """Enforce only when a real ``users:`` list exists or the env flag is on.

    The shipped ``kazma-permissions.yaml`` is a divisions template with no
    ``users`` key — that must not deny every tool on a default install.
    An auto-created empty ``default`` user (allowed=[], denied=[]) is
    treated as unconfigured, not as deny-all.
    """
    if permissions_enforce_requested():
        return True
    return _has_configured_users(pm if pm is not None else PermissionManager())


class PermissionFileError(Exception):
    """Safe to show to a caller. Never include YAML exception text."""


_error_lock = threading.Lock()
_reported: dict[tuple[str, Path], str] = {}


class _WrongShape(ValueError):
    """Its text is fixed: no key or value of the file."""


def _mapping(parent: dict, key: str, what: str) -> dict:
    if parent.get(key) is None:
        parent[key] = {}
    if not isinstance(parent[key], dict):
        raise _WrongShape(f"{what} must be a map")
    return parent[key]


def _validate_rules(rules: Any, fields: tuple[str, str]) -> None:
    for field in fields:
        names = [] if rules.get(field) is None else rules[field]
        if not isinstance(names, list) or any(isinstance(n, (list, dict)) for n in names):
            raise _WrongShape(f"`{field}` must be a list of names")
        rules[field] = [str(n) for n in names]


def _refusal(exc: Exception, path: Path, section: str) -> PermissionFileError:
    """Log this mistake once and say it without the file's contents."""
    # An unclosed quote is reported where it opens.
    quote = "quoted scalar" in (getattr(exc, "context", None) or "")
    mark = getattr(exc, "context_mark" if quote else "problem_mark", None)
    reason = f"YAML mistake at line {mark.line + 1}" if mark else type(exc).__name__
    reason = str(exc) if isinstance(exc, _WrongShape) else reason
    message = f"Kazma could not use kazma-permissions.yaml: {reason}. Fix the file, then try again."
    with _error_lock:
        if _reported.get((section, path)) != message:
            _reported[section, path] = message
            logger.error("%s", message)
    return PermissionFileError(message)


#: The top-level keys Kazma applies.
_APPLIED = ("users", "divisions")


def _say_ignored(data: dict, path: Path) -> None:
    """Log once what in the file Kazma doesn't apply, so nobody relies on it.
    Named only when Kazma's own example held the key: the rest is counted."""
    ignored = [key for key in data if key not in _APPLIED]
    said = ["`cross_division_rules`"] if "cross_division_rules" in ignored else []
    if len(ignored) > len(said):
        said.append(f"{len(ignored) - len(said)} other top-level key(s)")
    message = (f"kazma-permissions.yaml: Kazma applies only `users` and `divisions`. It ignores {' and '.join(said)}: "
               "nothing there allows or refuses anything. Remove it, or check its spelling." if said else "")
    with _error_lock:
        if _reported.get(("ignored", path), "") == message:
            return
        _reported["ignored", path] = message
    if message:
        logger.warning("%s", message)


def read_permission_file(
    path: Path | None = None, *, division: str | None = None
) -> dict[str, Any] | None:
    """Validate only the policy this caller can enforce."""
    path = path or _DEFAULT_CONFIG
    section = "file"
    try:
        with path.open(encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise _WrongShape("the file must be a map")
        _say_ignored(data, path)
        if division is None:
            section = "users"
            users = _mapping(data, section, "`users`")
            for name in users:
                _validate_rules(_mapping(users, name, "each user"), ("allowed", "denied"))
        else:
            section = "divisions"
            rules = _mapping(_mapping(data, section, "`divisions`"), division, "each division")
            _validate_rules(rules, ("allowed_mcp_servers", "denied_mcp_servers"))
    except Exception as exc:
        if not isinstance(exc, FileNotFoundError) or path.is_symlink():
            raise _refusal(exc, path, section) from None
        data = None
    with _error_lock:
        for key in ("file", section):
            _reported.pop((key, path), None)
    return data


def _has_configured_users(pm: PermissionManager) -> bool:
    for name in pm.users():
        allowed = [str(x) for x in pm.list_allowed(name)]
        denied = [str(x) for x in pm.list_denied(name)]
        if denied:
            return True
        if allowed:
            return True
    return False


class PermissionManager:
    """Manages tool permission allowlists backed by a YAML config file.

    File format::

        users:
          default:
            allowed:
              - filesystem_read
              - web_search
            denied:
              - shell_exec
          admin:
            allowed:
              - "*"
            denied: []

    Args:
        config_path: Path to the YAML permissions file.  A missing file
            sets nothing; :meth:`load_permissions` creates it by default.
    """

    def __init__(self, config_path: str | Path | None = None) -> None:
        self.config_path = Path(config_path) if config_path else _DEFAULT_CONFIG
        self._data: dict[str, Any] | None = None

    # -- public API --------------------------------------------------------

    def load_permissions(self, *, create: bool = True) -> dict[str, Any]:
        """Load (or reload) the permissions from the YAML file.

        Returns:
            The full permissions dict with ``users`` key.
        """
        self._data = None
        self._data = read_permission_file(self.config_path)
        if self._data is None:
            self._data = {"users": {"default": {"allowed": [], "denied": []}}}
            if create:
                try:
                    self.config_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.config_path.open("x", encoding="utf-8") as stream:
                        yaml.safe_dump(self._data, stream)
                except OSError:
                    logger.warning("Could not create default kazma-permissions.yaml")
        return self._data

    def grant(self, tool_name: str, user: str = "default") -> None:
        """Grant permission for a tool.

        Adds *tool_name* to the user's allowed list (if not already present
        or wildcarded) and removes it from the denied list.
        """
        self._ensure_loaded()
        user_perms = self._get_user(user)

        denied: list[str] = user_perms.get("denied", [])
        if tool_name in denied:
            denied.remove(tool_name)
            user_perms["denied"] = denied

        allowed: list[str] = user_perms.get("allowed", [])
        if tool_name not in allowed and "*" not in allowed:
            allowed.append(tool_name)
            user_perms["allowed"] = allowed

        self._save()
        logger.info("Granted tool '%s' to user '%s'", tool_name, user)

    def revoke(self, tool_name: str, user: str = "default") -> None:
        """Revoke permission for a tool.

        Removes *tool_name* from the user's allowed list.  Does NOT
        add it to the denied list — revoked tools are simply not permitted
        unless re-granted.
        """
        self._ensure_loaded()
        user_perms = self._get_user(user)

        allowed: list[str] = user_perms.get("allowed", [])
        if tool_name in allowed:
            allowed.remove(tool_name)
            user_perms["allowed"] = allowed
        # If wildcard is set, add to denied to override it
        if "*" in allowed:
            denied: list[str] = user_perms.get("denied", [])
            if tool_name not in denied:
                denied.append(tool_name)
                user_perms["denied"] = denied

        self._save()
        logger.info("Revoked tool '%s' from user '%s'", tool_name, user)

    def deny(self, tool_name: str, user: str = "default") -> None:
        """Explicitly deny a tool for a user (adds to deny list).

        Denied tools are always blocked even if the wildcard ``*`` is in the
        allowed list.
        """
        self._ensure_loaded()
        user_perms = self._get_user(user)

        denied: list[str] = user_perms.get("denied", [])
        if tool_name not in denied:
            denied.append(tool_name)
            user_perms["denied"] = denied

        # Also remove from allowed if present
        allowed: list[str] = user_perms.get("allowed", [])
        if tool_name in allowed:
            allowed.remove(tool_name)
            user_perms["allowed"] = allowed

        self._save()
        logger.info("Denied tool '%s' for user '%s'", tool_name, user)

    def is_allowed(self, tool_name: str, user: str = "default") -> bool:
        """Check if a tool is allowed for a user.

        Args:
            tool_name: The tool to check.
            user: The user context (default: ``"default"``).

        Returns:
            ``True`` if the tool is permitted.
        """
        self._ensure_loaded()
        user_perms = self._get_user(user)

        denied: list[str] = user_perms.get("denied", [])
        if tool_name in denied:
            return False

        allowed: list[str] = user_perms.get("allowed", [])
        return tool_name in allowed or "*" in allowed

    def list_allowed(self, user: str = "default") -> list[str]:
        """Return the list of allowed tool names for a user."""
        self._ensure_loaded()
        user_perms = self._get_user(user)
        return list(user_perms.get("allowed", []))

    def list_denied(self, user: str = "default") -> list[str]:
        """Return the list of explicitly denied tool names for a user."""
        self._ensure_loaded()
        user_perms = self._get_user(user)
        return list(user_perms.get("denied", []))

    def users(self) -> list[str]:
        """Return all user names in the config."""
        self._ensure_loaded()
        return list(self._data.get("users", {}).keys())  # type: ignore[union-attr]

    # -- internal ----------------------------------------------------------

    def _ensure_loaded(self) -> dict[str, Any]:
        if self._data is None:
            self.load_permissions(create=False)
        if self._data is None:  # load_permissions failed
            self._data = {}
        return self._data

    def _get_user(self, user: str) -> dict[str, Any]:
        data = self._ensure_loaded()
        users: dict[str, Any] = data.get("users", {})
        if user not in users:
            users[user] = {"allowed": [], "denied": []}
        return users[user]

    def _save(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as fh:
            yaml.dump(self._data, fh, default_flow_style=False, allow_unicode=True)
