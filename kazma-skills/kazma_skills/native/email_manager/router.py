"""Resolve email provider → backend (auto / sandbox / gmail / microsoft / imap / pop).

The sandbox mailbox answers only when asked for by name: ``provider=sandbox``,
``EMAIL_DEFAULT_PROVIDER=sandbox``, or an account whose ``TYPE`` is ``sandbox``.
With nothing connected, ``auto`` raises :class:`EmailNotConnectedError` instead.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from kazma_skills.native.email_manager.backends.sandbox import SandboxBackend
from kazma_skills.native.email_manager.credentials import (
    account_config,
    cred,
    gmail_auth_mode,
    list_account_aliases,
    microsoft_auth_mode,
    microsoft_mail_tokens,
    vault_retrieve,
)
from kazma_skills.native.email_manager.presets import get_preset

EMAIL_NOT_CONNECTED = (
    "No mailbox is connected, so nothing was read or sent. Tell the person: "
    "Settings → Email → Connect with Google or Microsoft, or set an address "
    "and password for IMAP/POP. The practice mailbox (provider=sandbox) "
    "reaches nobody: use it only when the person asks for it."
)
GMAIL_NOT_CONNECTED = (
    "Gmail is not connected. Settings → Email → Connect with Google, or set an "
    "app password for IMAP/POP."
)
MICROSOFT_NOT_CONNECTED = (
    "Microsoft mail is not connected. Settings → Email → Connect with Microsoft, "
    "or set an address and password for IMAP/POP."
)
IMAP_NOT_CONNECTED = (
    "IMAP is not configured. Set the address, password and IMAP host "
    "(EMAIL_ADDRESS, EMAIL_PASSWORD, EMAIL_IMAP_HOST) in Settings → Email."
)
POP_NOT_CONNECTED = (
    "POP is not configured. Set the address, password and POP host "
    "(EMAIL_ADDRESS, EMAIL_PASSWORD, EMAIL_POP_HOST) in Settings → Email."
)
_KNOWN_PROVIDERS = (
    "sandbox", "gmail", "microsoft", "microsoft_graph", "outlook", "imap", "pop",
)


class EmailNotConnectedError(RuntimeError):
    """No mailbox is connected, or the one named is not connected."""

    def __init__(self, target: str, hint: str) -> None:
        super().__init__(hint)
        self.target = target
        self.hint = hint


def _account_hint(alias: str, detail: str) -> str:
    return (
        f"Email account '{alias}' {detail}. Add or reconnect it in Settings → "
        "Email → Other accounts (or .env: EMAIL_ACCOUNTS + EMAIL_ACCOUNT_<ALIAS>_*), "
        "or name another account (the email_accounts tool lists them)."
    )


def _env(name: str, default: str = "") -> str:
    """A connected account's environment value, for the bound space
    (``credentials.account_env``: the owner's space reads the process
    environment, another space its own copy; Spaces S1-17)."""
    from kazma_skills.native.email_manager.credentials import account_env

    return account_env(name, default)


def _gmail_oauth_ready() -> bool:
    return bool(
        cred("EMAIL_GMAIL_ACCESS_TOKEN", "email.gmail.access_token")
        or cred("EMAIL_GMAIL_REFRESH_TOKEN", "email.gmail.refresh_token")
    )


def _gmail_password_ready() -> bool:
    return bool(
        cred("EMAIL_GMAIL_ADDRESS", "email.gmail.address")
        and cred("EMAIL_GMAIL_APP_PASSWORD", "email.gmail.app_password")
    )


def _ms_password_ready() -> bool:
    return bool(
        cred("EMAIL_MS_ADDRESS", "email.microsoft.address")
        and cred("EMAIL_MS_PASSWORD", "email.microsoft.password")
    )


def _requested_provider(provider: str | None) -> str:
    """The provider asked for: *provider* when named, else ``EMAIL_DEFAULT_PROVIDER``."""
    raw = (provider or "").strip().lower()
    if raw in ("", "auto"):
        raw = (_env("EMAIL_DEFAULT_PROVIDER", "auto") or "auto").strip().lower()
    return raw or "auto"


def generic_mailbox() -> tuple[str, str] | None:
    """The general IMAP or POP mailbox ``(protocol, address)``, when its
    address, password and host are all set (as :func:`get_backend` asks)."""
    address = cred("EMAIL_ADDRESS", "email.generic.address")
    if not address or not cred("EMAIL_PASSWORD", "email.imap.password"):
        return None
    imap_host = _env("EMAIL_IMAP_HOST")
    pop_host = _env("EMAIL_POP_HOST")
    proto = (_env("EMAIL_PROTOCOL") or vault_retrieve("email.generic.auth") or "").lower()
    if proto == "pop":
        return ("pop", address) if pop_host else None
    if imap_host:
        return "imap", address
    return ("pop", address) if pop_host else None


def detect_available_provider() -> str:
    """Pick a complete real mailbox, or explain the first incomplete alias."""
    if _gmail_oauth_ready() or _gmail_password_ready():
        return "gmail"

    if any(microsoft_mail_tokens()) or _ms_password_ready():
        return "microsoft"

    generic = generic_mailbox()
    if generic is not None:
        return generic[0]

    incomplete = None
    for alias in list_account_aliases():
        try:
            if _validated_account_type(alias, account_config(alias)) != "sandbox":
                return f"account:{alias}"
        except EmailNotConnectedError as exc:
            incomplete = incomplete or exc
    if incomplete:
        raise incomplete
    return ""


def resolve_provider(provider: str | None = None, account: str | None = None) -> str:
    if account and str(account).strip():
        # A name, an address, or a main account's provider word.
        from kazma_skills.native.email_manager.accounts import resolve_account

        try:
            return resolve_account(str(account))
        except LookupError as exc:
            raise EmailNotConnectedError(str(account).strip(), str(exc)) from None
    p = _requested_provider(provider)
    if p in ("", "auto"):
        found = detect_available_provider()
        if not found:
            raise EmailNotConnectedError("email", EMAIL_NOT_CONNECTED)
        return found
    if p.startswith("account:"):
        return p
    aliases = list_account_aliases()
    if p in {a.lower() for a in aliases}:
        return f"account:{p}"
    if p in _KNOWN_PROVIDERS:
        if p in ("microsoft_graph", "outlook"):
            return "microsoft"
        return p
    # Neither a provider nor a configured alias: say so, never the sandbox.
    raise EmailNotConnectedError(
        p,
        f"Unknown email provider or account '{p}'. Use auto, gmail, microsoft, "
        f"imap, pop, sandbox, or a configured account ({', '.join(aliases) or 'none'}).",
    )


def _imap_backend(
    *,
    name: str,
    address: str,
    password: str,
    imap_host: str,
    imap_port: int = 993,
    smtp_host: str = "",
    smtp_port: int = 587,
    smtp_starttls: bool = True,
) -> Any:
    from kazma_skills.native.email_manager.backends.imap_smtp import ImapSmtpBackend

    return partial(ImapSmtpBackend,
        name=name,
        address=address,
        password=password,
        imap_host=imap_host,
        imap_port=imap_port,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_starttls=smtp_starttls,
    )


def _pop_backend(
    *,
    name: str,
    address: str,
    password: str,
    pop_host: str,
    pop_port: int = 995,
    smtp_host: str = "",
    smtp_port: int = 587,
    smtp_starttls: bool = True,
) -> Any:
    from kazma_skills.native.email_manager.backends.pop_smtp import PopSmtpBackend

    return partial(PopSmtpBackend,
        name=name,
        address=address,
        password=password,
        pop_host=pop_host,
        pop_port=pop_port,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_starttls=smtp_starttls,
    )


def _gmail_oauth_backend(name: str = "gmail_oauth") -> Any:
    from kazma_skills.native.email_manager.backends.gmail_api import GmailApiBackend

    access = cred("EMAIL_GMAIL_ACCESS_TOKEN", "email.gmail.access_token")
    refresh = cred("EMAIL_GMAIL_REFRESH_TOKEN", "email.gmail.refresh_token")
    if not access and not refresh:
        return None
    return partial(GmailApiBackend,
        access_token=access or "pending_refresh",
        refresh_token=refresh,
        client_id=cred("EMAIL_GMAIL_CLIENT_ID", "email.gmail.client_id")
        or cred("GOOGLE_OAUTH_CLIENT_ID", "email.gmail.client_id"),
        client_secret=cred("EMAIL_GMAIL_CLIENT_SECRET", "email.gmail.client_secret")
        or cred("GOOGLE_OAUTH_CLIENT_SECRET", "email.gmail.client_secret"),
        email_address=cred("EMAIL_GMAIL_ADDRESS", "email.gmail.address"),
    )


def _gmail_backend() -> Any:
    mode = gmail_auth_mode()
    # Explicit IMAP/POP wins over OAuth when user chose protocol
    if mode in ("imap", "pop") and _gmail_password_ready():
        address = cred("EMAIL_GMAIL_ADDRESS", "email.gmail.address")
        password = cred("EMAIL_GMAIL_APP_PASSWORD", "email.gmail.app_password")
        if mode == "pop":
            preset = get_preset("gmail", "pop")
            return _pop_backend(
                name="gmail_pop",
                address=address,
                password=password,
                pop_host=_env("EMAIL_POP_HOST") or preset.get("pop_host") or "pop.gmail.com",
                pop_port=int(_env("EMAIL_POP_PORT") or preset.get("pop_port") or 995),
                smtp_host=_env("EMAIL_SMTP_HOST") or preset.get("smtp_host") or "smtp.gmail.com",
                smtp_port=int(_env("EMAIL_SMTP_PORT") or preset.get("smtp_port") or 587),
            )
        preset = get_preset("gmail", "imap")
        return _imap_backend(
            name="gmail",
            address=address,
            password=password,
            imap_host=_env("EMAIL_IMAP_HOST") or preset.get("imap_host") or "imap.gmail.com",
            imap_port=int(_env("EMAIL_IMAP_PORT") or preset.get("imap_port") or 993),
            smtp_host=_env("EMAIL_SMTP_HOST") or preset.get("smtp_host") or "smtp.gmail.com",
            smtp_port=int(_env("EMAIL_SMTP_PORT") or preset.get("smtp_port") or 587),
        )

    oauth_b = _gmail_oauth_backend()
    if oauth_b is not None and mode in ("oauth", "none", ""):
        return oauth_b
    if oauth_b is not None and mode == "oauth":
        return oauth_b

    if _gmail_password_ready():
        address = cred("EMAIL_GMAIL_ADDRESS", "email.gmail.address")
        password = cred("EMAIL_GMAIL_APP_PASSWORD", "email.gmail.app_password")
        preset = get_preset("gmail", "imap")
        return _imap_backend(
            name="gmail",
            address=address,
            password=password,
            imap_host=_env("EMAIL_IMAP_HOST") or preset.get("imap_host") or "imap.gmail.com",
            imap_port=int(_env("EMAIL_IMAP_PORT") or preset.get("imap_port") or 993),
            smtp_host=_env("EMAIL_SMTP_HOST") or preset.get("smtp_host") or "smtp.gmail.com",
            smtp_port=int(_env("EMAIL_SMTP_PORT") or preset.get("smtp_port") or 587),
        )
    if oauth_b is not None:
        return oauth_b
    raise EmailNotConnectedError("gmail", GMAIL_NOT_CONNECTED)


def _microsoft_backend() -> Any:
    mode = microsoft_auth_mode()
    if mode in ("imap", "pop") and _ms_password_ready():
        address = cred("EMAIL_MS_ADDRESS", "email.microsoft.address")
        password = cred("EMAIL_MS_PASSWORD", "email.microsoft.password")
        if mode == "pop":
            preset = get_preset("microsoft", "pop")
            return _pop_backend(
                name="microsoft_pop",
                address=address,
                password=password,
                pop_host=_env("EMAIL_MS_POP_HOST")
                or preset.get("pop_host")
                or "outlook.office365.com",
                pop_port=int(
                    _env("EMAIL_MS_POP_PORT") or preset.get("pop_port") or 995
                ),
                smtp_host=_env("EMAIL_MS_SMTP_HOST")
                or preset.get("smtp_host")
                or "smtp.office365.com",
                smtp_port=int(
                    _env("EMAIL_MS_SMTP_PORT") or preset.get("smtp_port") or 587
                ),
            )
        preset = get_preset("microsoft", "imap")
        return _imap_backend(
            name="microsoft_imap",
            address=address,
            password=password,
            imap_host=_env("EMAIL_MS_IMAP_HOST")
            or preset.get("imap_host")
            or "outlook.office365.com",
            imap_port=int(
                _env("EMAIL_MS_IMAP_PORT") or preset.get("imap_port") or 993
            ),
            smtp_host=_env("EMAIL_MS_SMTP_HOST")
            or preset.get("smtp_host")
            or "smtp.office365.com",
            smtp_port=int(
                _env("EMAIL_MS_SMTP_PORT") or preset.get("smtp_port") or 587
            ),
        )

    from kazma_skills.native.email_manager.backends.microsoft_graph import MicrosoftGraphBackend

    token, refresh = microsoft_mail_tokens()
    if token or refresh:
        return partial(MicrosoftGraphBackend,
            access_token=token or "pending_refresh",
            refresh_token=refresh,
            client_id=cred("EMAIL_MS_CLIENT_ID", "email.microsoft.client_id"),
            client_secret=cred("EMAIL_MS_CLIENT_SECRET", "email.microsoft.client_secret"),
            tenant_id=_env("EMAIL_MS_TENANT_ID", "common") or "common",
            account_alias="",
            address=vault_retrieve("email.microsoft.oauth_address"),
        )

    if _ms_password_ready():
        # fallback password → IMAP
        address = cred("EMAIL_MS_ADDRESS", "email.microsoft.address")
        password = cred("EMAIL_MS_PASSWORD", "email.microsoft.password")
        preset = get_preset("microsoft", "imap")
        return _imap_backend(
            name="microsoft_imap",
            address=address,
            password=password,
            imap_host=preset.get("imap_host") or "outlook.office365.com",
            imap_port=int(preset.get("imap_port") or 993),
            smtp_host=preset.get("smtp_host") or "smtp.office365.com",
            smtp_port=int(preset.get("smtp_port") or 587),
        )

    raise EmailNotConnectedError("microsoft", MICROSOFT_NOT_CONNECTED)


def backend_for_account(alias: str, cfg: dict[str, str]) -> Any:
    """The backend of an extra account from its settings (*cfg*, as
    ``account_config`` gives them). Also how a new password account is
    tried before Settings keeps it (``POST /api/email/accounts``)."""
    return _account_factory(alias, cfg)()


def _validated_account_type(alias: str, cfg: dict[str, str]) -> str:
    t = (cfg.get("type") or "").lower()
    if not t:
        # No TYPE: a typo'd alias, or one set up without it. Both used to
        # default to the sandbox and "send" there.
        configured = any(v for k, v in cfg.items() if k != "alias")
        raise EmailNotConnectedError(
            alias,
            _account_hint(
                alias,
                "has no TYPE (gmail, microsoft, imap, pop or sandbox)"
                if configured else "is not configured",
            ),
        )
    if t not in _KNOWN_PROVIDERS:
        raise EmailNotConnectedError(alias, _account_hint(alias, f"has an unknown type '{t}'"))
    if t == "sandbox" or (t not in ("imap", "pop") and (cfg.get("access_token") or cfg.get("refresh_token"))):
        return t
    missing = [key for key in ("address", "password") if not cfg.get(key)]
    if t in ("imap", "pop") and not (cfg.get("imap_host") or (t == "pop" and cfg.get("pop_host"))):
        missing.append(t.upper() + " host")
    if missing:
        raise EmailNotConnectedError(alias, _account_hint(alias, f"({t}) is missing {', '.join(missing)}"))
    return t


def _account_factory(alias: str, cfg: dict[str, str]) -> Callable[[], Any]:
    t = _validated_account_type(alias, cfg)
    if t == "sandbox":
        return SandboxBackend
    if t == "gmail":
        if cfg.get("access_token") or cfg.get("refresh_token"):
            from kazma_skills.native.email_manager.backends.gmail_api import (
                GmailApiBackend,
            )

            return partial(GmailApiBackend,
                access_token=cfg.get("access_token") or "pending_refresh",
                refresh_token=cfg.get("refresh_token") or "",
                client_id=cfg.get("client_id")
                or cred("EMAIL_GMAIL_CLIENT_ID", "email.gmail.client_id"),
                client_secret=cfg.get("client_secret")
                or cred("EMAIL_GMAIL_CLIENT_SECRET", "email.gmail.client_secret"),
                email_address=cfg.get("address") or "",
                account_alias=alias,
            )
        # Optional: TYPE=gmail with POP_HOST → pop
        if cfg.get("pop_host") and not cfg.get("imap_host"):
            return _pop_backend(
                name=f"gmail_pop:{alias}",
                address=cfg["address"],
                password=cfg["password"],
                pop_host=cfg["pop_host"],
                pop_port=int(cfg.get("pop_port") or "995"),
                smtp_host=cfg.get("smtp_host") or "smtp.gmail.com",
                smtp_port=int(cfg.get("smtp_port") or "587"),
            )
        return _imap_backend(
            name=f"gmail:{alias}",
            address=cfg["address"],
            password=cfg["password"],
            imap_host=cfg.get("imap_host") or "imap.gmail.com",
            imap_port=int(cfg.get("imap_port") or "993"),
            smtp_host=cfg.get("smtp_host") or "smtp.gmail.com",
            smtp_port=int(cfg.get("smtp_port") or "587"),
        )
    if t in ("microsoft", "microsoft_graph", "outlook"):
        token = cfg.get("access_token") or ""
        refresh = cfg.get("refresh_token") or ""
        if token or refresh:
            from kazma_skills.native.email_manager.backends.microsoft_graph import (
                MicrosoftGraphBackend,
            )

            return partial(MicrosoftGraphBackend,
                access_token=token or "pending_refresh",
                refresh_token=refresh,
                client_id=cfg.get("client_id")
                or cred("EMAIL_MS_CLIENT_ID", "email.microsoft.client_id"),
                client_secret=cfg.get("client_secret")
                or cred("EMAIL_MS_CLIENT_SECRET", "email.microsoft.client_secret"),
                tenant_id=cfg.get("tenant_id")
                or _env("EMAIL_MS_TENANT_ID", "common")
                or "common",
                account_alias=alias,
                address=cfg.get("address") or "",
            )
        else:
            if cfg.get("pop_host") and not cfg.get("imap_host"):
                return _pop_backend(
                    name=f"microsoft_pop:{alias}",
                    address=cfg["address"],
                    password=cfg["password"],
                    pop_host=cfg["pop_host"],
                    pop_port=int(cfg.get("pop_port") or "995"),
                    smtp_host=cfg.get("smtp_host") or "smtp.office365.com",
                    smtp_port=int(cfg.get("smtp_port") or "587"),
                )
            preset = get_preset("microsoft", "imap")
            return _imap_backend(
                name=f"microsoft_imap:{alias}",
                address=cfg["address"],
                password=cfg["password"],
                imap_host=cfg.get("imap_host")
                or preset.get("imap_host")
                or "outlook.office365.com",
                imap_port=int(cfg.get("imap_port") or "993"),
                smtp_host=cfg.get("smtp_host")
                or preset.get("smtp_host")
                or "smtp.office365.com",
                smtp_port=int(cfg.get("smtp_port") or "587"),
            )
    if t == "imap":
        return _imap_backend(
            name=f"imap:{alias}",
            address=cfg["address"],
            password=cfg["password"],
            imap_host=cfg["imap_host"],
            imap_port=int(cfg.get("imap_port") or "993"),
            smtp_host=cfg.get("smtp_host")
            or cfg["imap_host"].replace("imap", "smtp"),
            smtp_port=int(cfg.get("smtp_port") or "587"),
        )
    if t == "pop":
        host = cfg.get("pop_host") or cfg.get("imap_host") or ""
        return _pop_backend(
            name=f"pop:{alias}",
            address=cfg["address"],
            password=cfg["password"],
            pop_host=host,
            pop_port=int(cfg.get("pop_port") or "995"),
            smtp_host=cfg.get("smtp_host") or host.replace("pop", "smtp"),
            smtp_port=int(cfg.get("smtp_port") or "587"),
        )
    raise EmailNotConnectedError(
        alias, _account_hint(alias, f"has an unknown type '{t}'")
    )


def get_backend(provider: str | None = None, account: str | None = None) -> Any:
    return select_backend(provider, account)()


def select_backend(provider: str | None = None, account: str | None = None) -> Callable[[], Any]:
    """Validate the choice and defer construction until execution."""
    name = resolve_provider(provider, account)

    if name == "sandbox":
        return SandboxBackend

    if name.startswith("account:"):
        alias = name.split(":", 1)[1]
        return _account_factory(alias, account_config(alias))

    if name == "gmail":
        return _gmail_backend()

    if name == "imap":
        address = cred("EMAIL_ADDRESS") or vault_retrieve("email.generic.address")
        password = cred("EMAIL_PASSWORD", "email.imap.password")
        host = _env("EMAIL_IMAP_HOST")
        if not address or not password or not host:
            raise EmailNotConnectedError("imap", IMAP_NOT_CONNECTED)
        return _imap_backend(
            name="imap",
            address=address,
            password=password,
            imap_host=host,
            imap_port=int(_env("EMAIL_IMAP_PORT", "993") or "993"),
            smtp_host=_env("EMAIL_SMTP_HOST", host.replace("imap", "smtp")),
            smtp_port=int(_env("EMAIL_SMTP_PORT", "587") or "587"),
            smtp_starttls=_env("EMAIL_SMTP_SSL", "").lower() not in ("1", "true", "ssl"),
        )

    if name == "pop":
        address = cred("EMAIL_ADDRESS") or vault_retrieve("email.generic.address")
        password = cred("EMAIL_PASSWORD", "email.imap.password")
        host = _env("EMAIL_POP_HOST")
        if not address or not password or not host:
            raise EmailNotConnectedError("pop", POP_NOT_CONNECTED)
        return _pop_backend(
            name="pop",
            address=address,
            password=password,
            pop_host=host,
            pop_port=int(_env("EMAIL_POP_PORT", "995") or "995"),
            smtp_host=_env("EMAIL_SMTP_HOST", host.replace("pop", "smtp")),
            smtp_port=int(_env("EMAIL_SMTP_PORT", "587") or "587"),
            smtp_starttls=_env("EMAIL_SMTP_SSL", "").lower() not in ("1", "true", "ssl"),
        )

    if name == "microsoft":
        return _microsoft_backend()

    raise EmailNotConnectedError(name, f"Unknown email provider '{name}'.")


def mode_banner(backend: Any) -> str:
    """The line every email tool result starts with: which backend answered,
    and the mailbox's own address when it is known -- what "email myself"
    needs. On 2026-09-28 the agent had to read Sent Items to learn the
    owner's Microsoft address; nothing it could see named the mailbox."""
    name = getattr(backend, "name", "unknown")
    address = (
        getattr(backend, "address", "")
        or getattr(backend, "email_address", "")
        or ""
    )
    address = str(address).strip()
    return f"[{name} mode · mailbox {address}]" if address else f"[{name} mode]"
