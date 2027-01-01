"""Calendar backend router — vault-backed credential resolution.

The sandbox calendar answers only when asked for by name: ``provider=sandbox``
or ``KAZMA_CALENDAR_PROVIDER=sandbox``. With nothing connected, ``auto`` raises
:class:`CalendarNotConnectedError` instead. An explicit ``provider=google`` /
``provider=outlook`` NEVER silently falls back to sandbox — that was the
2026-09-08 lie (``Calendar: sandbox, No events found`` after Gmail reconnect).
"""

from __future__ import annotations

import logging
from typing import Any
from kazma_skills.native.email_manager.credentials import account_env

logger = logging.getLogger(__name__)

#: The practice calendar of each space (process-local, in memory): one for
#: every space was one calendar every space read and wrote (Spaces S1-17).
_sandbox_instances: dict[str, Any] = {}

CALENDAR_NOT_CONNECTED = (
    "No calendar is connected, so nothing was read or changed. Tell the person: "
    "Settings → Email → Connect with Google or Microsoft (the calendar is "
    "included). The practice calendar (provider=sandbox) is seen by nobody: "
    "use it only when the person asks for it."
)
GOOGLE_NOT_CONNECTED = (
    "Google Calendar is not connected. Settings → Email → Connect with Google "
    "(Calendar scope is included) or Connect Google Calendar. Enable the Google "
    "Calendar API in the Cloud project. Gmail-only tokens cannot list events."
)
OUTLOOK_NOT_CONNECTED = (
    "Outlook Calendar is not connected. Settings → Email → Connect with "
    "Microsoft or Connect Outlook Calendar (Calendars.ReadWrite). A mail-only "
    "Graph token cannot list calendar events."
)


class CalendarNotConnectedError(RuntimeError):
    """Raised when no calendar is connected or the named provider lacks credentials."""

    def __init__(self, provider: str, hint: str) -> None:
        super().__init__(hint)
        self.provider = provider
        self.hint = hint


def detect_available_provider() -> str:
    """Return first credentialed provider, else empty string."""
    from kazma_skills.native.calendar.credentials import (
        google_connected,
        microsoft_connected,
    )

    if google_connected():
        return "google"
    if microsoft_connected():
        return "outlook"
    return ""


_MICROSOFT_ALIASES = frozenset({"microsoft", "microsoft_graph", "ms", "graph"})
_KNOWN_PROVIDERS = frozenset({"google", "outlook", "sandbox"}) | _MICROSOFT_ALIASES


def _requested_provider(provider: str | None = None) -> str:
    """The provider asked for: the call's value, else the space's default, else auto."""
    raw = (provider or "").strip().lower()
    if raw not in ("", "auto"):
        return raw
    return (account_env("KAZMA_CALENDAR_PROVIDER", "auto") or "auto").strip().lower()


def _resolve_requested(requested: str) -> str:
    if requested in ("", "auto"):
        found = detect_available_provider()
        if not found:
            raise CalendarNotConnectedError("calendar", CALENDAR_NOT_CONNECTED)
        return found
    if requested in _MICROSOFT_ALIASES:
        return "outlook"
    if requested in _KNOWN_PROVIDERS:
        return requested
    raise CalendarNotConnectedError(
        requested,
        f"Unknown calendar provider '{requested}'. Use auto, google, outlook "
        "(microsoft, microsoft_graph, ms, graph), or sandbox.",
    )


def resolve_provider(provider: str | None = None) -> str:
    """Resolve the calendar provider for this call and space."""
    return _resolve_requested(_requested_provider(provider))


def _account_backend(account: str) -> Any:
    """The calendar of the mail account chat named (``account=``: a name, an
    address, or a main account's word): the main Google or Outlook calendar,
    or an extra account's own (its sign-in's grant, kept under its name)."""
    from kazma_skills.native.email_manager.accounts import account_calendar, resolve_account

    try:
        target = resolve_account(account)
    except LookupError as exc:
        raise CalendarNotConnectedError(account, str(exc)) from None
    if target == "gmail":
        return get_backend("google")
    if target == "microsoft":
        return get_backend("outlook")
    if not target.startswith("account:"):
        raise CalendarNotConnectedError(
            account, f"{account} is a mailbox with no calendar Kazma can use."
        )
    alias = target.split(":", 1)[1]
    try:
        cal = account_calendar(alias)
    except LookupError as exc:
        raise CalendarNotConnectedError(alias, str(exc)) from None
    if cal["kind"] == "gmail":
        from kazma_skills.native.calendar.backends.google_calendar import GoogleCalendarBackend

        return GoogleCalendarBackend(
            cal["access"] or "pending_refresh", refresh_token=cal["refresh"], account_alias=alias
        )

    from kazma_skills.native.calendar.backends.outlook_calendar import OutlookCalendarBackend
    from kazma_skills.native.email_manager.credentials import cred

    return OutlookCalendarBackend(
        cal["access"] or "pending_refresh",
        refresh_token=cal["refresh"],
        client_id=cred("EMAIL_MS_CLIENT_ID", "email.microsoft.client_id"),
        client_secret=cred("EMAIL_MS_CLIENT_SECRET", "email.microsoft.client_secret"),
        tenant_id=account_env("EMAIL_MS_TENANT_ID", "common") or "common",
        account_alias=alias,
    )


def get_backend(provider: str | None = None, account: str | None = None) -> Any:
    """Return a calendar backend; fail closed when unconnected.

    *account* (a mail account's name or address) picks that account's
    calendar and wins over *provider*.

    The sandbox calendar answers only for ``provider=sandbox`` or
    ``KAZMA_CALENDAR_PROVIDER=sandbox``. A provider named by
    ``KAZMA_CALENDAR_PROVIDER`` is as explicit as one passed in: judged from
    the argument alone, ``KAZMA_CALENDAR_PROVIDER=google`` with no Google token
    quietly answered from the sandbox — the "Calendar: sandbox, No events found"
    shape of the 2026-09-08 incident (AGENTS.md §34).
    """

    if account and str(account).strip():
        return _account_backend(str(account).strip())
    requested = _requested_provider(provider)
    name = _resolve_requested(requested)

    if name == "google":
        from kazma_skills.native.calendar.credentials import (
            google_access_token,
            google_refresh_token,
        )

        token = google_access_token()
        refresh = google_refresh_token()
        if token or refresh:
            from kazma_skills.native.calendar.backends.google_calendar import (
                GoogleCalendarBackend,
            )

            return GoogleCalendarBackend(
                token or "pending_refresh", refresh_token=refresh
            )
        logger.info("[calendar] google requested but no token")
        raise CalendarNotConnectedError("google", GOOGLE_NOT_CONNECTED)

    if name == "outlook":
        from kazma_skills.native.calendar.credentials import (
            microsoft_access_token,
            microsoft_refresh_token,
        )
        from kazma_skills.native.email_manager.credentials import cred

        token = microsoft_access_token()
        refresh = microsoft_refresh_token()
        if token or refresh:
            from kazma_skills.native.calendar.backends.outlook_calendar import (
                OutlookCalendarBackend,
            )

            return OutlookCalendarBackend(
                token or "pending_refresh",
                refresh_token=refresh,
                client_id=cred("EMAIL_MS_CLIENT_ID", "email.microsoft.client_id"),
                client_secret=cred("EMAIL_MS_CLIENT_SECRET", "email.microsoft.client_secret"),
                tenant_id=cred("EMAIL_MS_TENANT_ID", "") or "common",
            )
        logger.info("[calendar] outlook requested but no token")
        raise CalendarNotConnectedError("outlook", OUTLOOK_NOT_CONNECTED)

    from kazma_core.spaces.connected_accounts import connected_space
    from kazma_skills.native.calendar.backends.sandbox import SandboxBackend

    space = connected_space()
    found = _sandbox_instances.get(space)
    if found is None:
        found = _sandbox_instances.setdefault(space, SandboxBackend())
    return found
