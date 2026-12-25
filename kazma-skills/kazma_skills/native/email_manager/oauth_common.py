"""Shared OAuth helpers (public base URL, authorize URL, id_token address).

A sign-in's state is ``kazma_core.security.oauth_attempts`` (one attempt per
sign-in, bound to the browser that started it, taken once at the callback).
It lived here in process memory until 2026-11-11: unbounded, bound to no
browser, and lost at every reload.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any
from urllib.parse import urlencode

import httpx

from kazma_skills.native.email_manager.credentials import VaultWriteFailed, account_env

logger = logging.getLogger(__name__)

_Finish = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def failure_said(provider: str) -> Callable[[_Finish], _Finish]:
    """A browser sign-in's finish that always answers: a *provider* that does
    not answer the code exchange (or answers a page), and a vault that cannot
    keep the tokens (FA-104), are failed sign-ins with a reason. Either left
    the person on a bare error in place of Settings."""

    def wrap(finish: _Finish) -> _Finish:
        @wraps(finish)
        async def finished(code: str, attempt: dict[str, Any]) -> dict[str, Any]:
            try:
                return await finish(code, attempt)
            except VaultWriteFailed as exc:
                return {"ok": False, "code": "vault_unavailable", "error": str(exc)}
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("[oauth] %s did not answer a sign-in: %s", provider, type(exc).__name__)
                return {"ok": False, "code": "provider_unavailable", "error": (
                    f"{provider} did not answer the sign-in ({type(exc).__name__}), so nothing was connected. "
                    "Try again in a minute.")}

        return finished

    return wrap


def address_from_id_token(id_token: Any) -> str:
    """The account address an OpenID ``id_token`` names, or ``""``.

    Read for display and for "send to myself" only. The token arrives from
    the provider's own token endpoint over TLS in the same exchange as the
    access token, so its signature is not what vouches for it here, and it
    decides no access. ``email`` first, then ``preferred_username`` (a
    Microsoft personal account's sign-in address) and ``upn``; a value that
    is not an address is ignored.
    """
    import base64
    import json

    parts = str(id_token or "").split(".")
    if len(parts) < 2 or not parts[1]:
        return ""
    body = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(body.encode("ascii")))
    except (ValueError, UnicodeError):  # binascii.Error and JSONDecodeError are ValueErrors
        return ""
    if not isinstance(claims, dict):
        return ""
    for key in ("email", "preferred_username", "upn"):
        value = str(claims.get(key) or "").strip()
        if value.count("@") == 1 and " " not in value and "." in value.split("@", 1)[1]:
            return value.lower()
    return ""


def public_base_url(request_base: str | None = None) -> str:
    """Prefer KAZMA_PUBLIC_URL, else request base, else localhost."""
    env = account_env("KAZMA_PUBLIC_URL").rstrip("/")
    if env:
        return env
    if request_base:
        return str(request_base).rstrip("/")
    from kazma_core.server_port import local_url

    return local_url()


def authorize_redirect(url: str, params: dict[str, str]) -> str:
    return f"{url}?{urlencode(params)}"
