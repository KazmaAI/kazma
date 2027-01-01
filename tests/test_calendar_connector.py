"""Google/Outlook calendar must not silently sandbox.

Live 2026-09-08: after a Gmail reconnect, list_events(provider=google)
returned ``Calendar: sandbox, No events found``. The router only read
env GOOGLE_CALENDAR_TOKEN and its vault stub always returned "".
"""

from __future__ import annotations

import inspect
from unittest.mock import patch

import pytest

from tests._tool_answer import answer


def test_practice_guidance_and_disconnected_labels():
    from pathlib import Path
    from kazma_skills.native.calendar import router, tools
    from kazma_skills.native.email_manager.backends.sandbox import _seed_path
    from kazma_ui.i18n.catalog.settings import TRANSLATIONS

    template = (Path(__file__).parents[1] / "kazma-ui/kazma_ui/templates/settings.html").read_text("utf-8")
    for status in ("emailStatus", "calendarStatus"):
        line = next(line for line in template.splitlines() if f"{status}.active_provider" in line)
        assert "settings.email_not_connected" in line and "!== 'none'" in line
    for key in ("email_auto_hint", "calendar_desc"):
        words = TRANSLATIONS["settings." + key]
        assert "by name" in words["en"] and "بالاسم" in words["ar"]
    assert "nobody is invited" in router.CALENDAR_NOT_CONNECTED
    assert "falls back" not in tools.__doc__ and "sandbox first" not in _seed_path().read_text("utf-8")


def test_router_has_no_vault_stub() -> None:
    from kazma_skills.native.calendar import router

    src = inspect.getsource(router)
    assert "vault_retrieve  # type: ignore" not in src
    assert "for simplicity we support env-first" not in src
    assert "CalendarNotConnectedError" in src


def test_gmail_oauth_requests_calendar_scope() -> None:
    from kazma_skills.native.email_manager.oauth_gmail import GMAIL_SCOPES

    assert "https://www.googleapis.com/auth/calendar" in GMAIL_SCOPES


def test_ms_oauth_requests_calendars_scope() -> None:
    from kazma_skills.native.email_manager.oauth_ms import SCOPES as DEVICE
    from kazma_skills.native.email_manager.oauth_ms_browser import SCOPES as BROWSER

    assert "Calendars.ReadWrite" in DEVICE
    assert "Calendars.ReadWrite" in BROWSER


def test_gmail_token_without_calendar_scope_is_not_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds

    monkeypatch.setattr(creds, "_email_cred", lambda env, vault="": {
        "EMAIL_GMAIL_ACCESS_TOKEN": "gmail-only",
        "EMAIL_GMAIL_SCOPES": "https://www.googleapis.com/auth/gmail.modify",
    }.get(env) or {
        "email.gmail.access_token": "gmail-only",
        "email.gmail.scopes": "https://www.googleapis.com/auth/gmail.modify",
    }.get(vault, ""))
    assert creds.google_access_token() == ""


def test_gmail_token_with_calendar_scope_is_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds

    monkeypatch.setattr(creds, "_email_cred", lambda env, vault="": {
        "EMAIL_GMAIL_ACCESS_TOKEN": "shared",
        "EMAIL_GMAIL_SCOPES": "https://www.googleapis.com/auth/gmail.modify https://www.googleapis.com/auth/calendar",
        "GOOGLE_CALENDAR_TOKEN": "",
        "GOOGLE_OAUTH_TOKEN": "",
    }.get(env) or {
        "email.gmail.access_token": "shared",
        "email.gmail.scopes": "https://www.googleapis.com/auth/gmail.modify https://www.googleapis.com/auth/calendar",
        "calendar.google.access_token": "",
    }.get(vault, ""))
    assert creds.google_access_token() == "shared"


def test_explicit_google_without_token_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds
    from kazma_skills.native.calendar.router import (
        CalendarNotConnectedError,
        get_backend,
    )

    monkeypatch.setattr(creds, "google_access_token", lambda: "")
    monkeypatch.setattr(creds, "google_refresh_token", lambda: "")
    monkeypatch.setattr(creds, "google_connected", lambda: False)
    with pytest.raises(CalendarNotConnectedError) as exc:
        get_backend("google")
    assert "sandbox" not in str(exc.value).lower()
    assert "Connect" in str(exc.value)


def test_auto_without_an_account_refuses_and_the_sandbox_answers_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds
    from kazma_skills.native.calendar import router as cal_router

    monkeypatch.delenv("KAZMA_CALENDAR_PROVIDER", raising=False)
    monkeypatch.setattr(creds, "google_connected", lambda: False)
    monkeypatch.setattr(creds, "microsoft_connected", lambda: False)
    monkeypatch.setattr(cal_router, "_sandbox_instances", {})
    assert cal_router.detect_available_provider() == ""
    with pytest.raises(cal_router.CalendarNotConnectedError) as exc:
        cal_router.get_backend("auto")
    assert exc.value.provider == "calendar"
    assert exc.value.hint == cal_router.CALENDAR_NOT_CONNECTED
    assert cal_router.get_backend("sandbox").name == "sandbox"


@pytest.mark.parametrize(
    ("forced", "provider"),
    [("google", "google"), ("outlook", "outlook"), ("microsoft", "outlook")],
)
def test_a_provider_forced_by_the_environment_fails_closed(
    monkeypatch: pytest.MonkeyPatch, forced: str, provider: str
) -> None:
    """``KAZMA_CALENDAR_PROVIDER`` names a provider as explicitly as an
    argument does. Judged from the argument alone, a forced provider with no
    token answered from the sandbox — the 2026-09-08 shape."""
    from kazma_skills.native.calendar import credentials as creds
    from kazma_skills.native.calendar import router as cal_router

    for name in ("google_access_token", "google_refresh_token",
                 "microsoft_access_token", "microsoft_refresh_token"):
        monkeypatch.setattr(creds, name, lambda: "")
    monkeypatch.setattr(creds, "google_connected", lambda: False)
    monkeypatch.setattr(creds, "microsoft_connected", lambda: False)
    monkeypatch.setattr(cal_router, "_sandbox_instances", {})

    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", forced)
    with pytest.raises(cal_router.CalendarNotConnectedError) as exc:
        cal_router.get_backend()
    assert exc.value.provider == provider

    # Negative control: with nothing forced, auto fails closed too; only named sandbox answers.
    monkeypatch.delenv("KAZMA_CALENDAR_PROVIDER")
    with pytest.raises(cal_router.CalendarNotConnectedError) as exc:
        cal_router.get_backend()
    assert exc.value.provider == "calendar"
    assert exc.value.hint == cal_router.CALENDAR_NOT_CONNECTED
    assert cal_router.get_backend("sandbox").name == "sandbox"


def test_vault_google_token_selects_google(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds
    from kazma_skills.native.calendar.router import get_backend

    monkeypatch.setattr(creds, "google_access_token", lambda: "ya29.tok")
    monkeypatch.setattr(creds, "google_refresh_token", lambda: "1//rt")
    monkeypatch.setattr(creds, "google_connected", lambda: True)
    backend = get_backend("auto")
    assert backend.name == "google"


@pytest.mark.asyncio
async def test_list_events_google_without_token_is_honest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kazma_skills.native.calendar import credentials as creds
    from kazma_skills.native.calendar.tools import list_events

    monkeypatch.setattr(creds, "google_access_token", lambda: "")
    monkeypatch.setattr(creds, "google_refresh_token", lambda: "")
    monkeypatch.setattr(creds, "google_connected", lambda: False)
    out = await answer(list_events(provider="google"))
    assert out.startswith("Error:")
    assert "sandbox" not in out.lower()
    assert "Connect Calendar" in out or "Connect with Google" in out


def test_calendar_oauth_reuses_gmail_callback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMAIL_GMAIL_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setenv("EMAIL_GMAIL_CLIENT_SECRET", "secret")
    from kazma_skills.native.calendar.oauth_google import start_google_calendar_oauth

    r = start_google_calendar_oauth("http://127.0.0.1:9090")
    assert r["ok"] is True
    assert "gmail/callback" in r["redirect_uri"]
    assert "auth%2Fcalendar" in r["authorize_url"] or "auth/calendar" in r["authorize_url"]


def test_gmail_callback_dispatches_calendar_state() -> None:
    from kazma_ui import email_api

    src = inspect.getsource(email_api.gmail_oauth_callback)
    assert "google_calendar" in src
    assert "finish_google_calendar_oauth" in src


def test_calendar_disconnect_sends_csrf_header() -> None:
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1]
        / "kazma-ui"
        / "kazma_ui"
        / "static"
        / "js"
        / "settings_integrations.js"
    ).read_text(encoding="utf-8")

    def body(signature: str) -> str:
        start = src.index(signature)
        return src[start : src.index("\n        },", start)]

    # Both calendars' disconnects go through one sender, which carries the
    # header the protected router requires.
    sender = body("async _disconnectCalendar(")
    assert "fetch(opts.url" in sender and "X-Requested-With" in sender
    for fn, url in (
        ("disconnectGoogleCalendar", "/api/calendar/oauth/google/disconnect"),
        ("disconnectOutlookCalendar", "/api/calendar/oauth/microsoft/disconnect"),
    ):
        own = body(f"async {fn}()")
        assert url in own and "this._disconnectCalendar(" in own, fn


def test_calendar_api_mounted() -> None:
    from kazma_ui import calendar_api

    paths = [getattr(r, "path", "") for r in calendar_api.router.routes]
    assert any("/status" in p for p in paths)
    # The sign-in starts with a POST from the page (2026-11-11).
    posts = [getattr(r, "path", "") for r in calendar_api.protected_router.routes]
    assert "/api/calendar/oauth/google/start" in posts


def test_ms_device_client_id_reads_vault() -> None:
    from kazma_skills.native.email_manager import oauth_ms

    src = inspect.getsource(oauth_ms._client_id)
    assert "cred(" in src
    assert "email.microsoft.client_id" in src


def test_the_gmail_callback_takes_a_calendar_attempt_too() -> None:
    """The Google Calendar sign-in comes back through the Gmail callback: one
    take names both providers, and the attempt says which it was."""
    from kazma_core.security.oauth_attempts import begin, take

    s = begin("google_calendar", redirect_uri="http://localhost/cb")
    meta = take(s, bound_state=s, providers=("gmail", "google_calendar"))
    assert meta["provider"] == "google_calendar"


@pytest.mark.asyncio
async def test_gmail_finish_persists_calendar_when_scope_granted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kazma_skills.native.email_manager import oauth_gmail as og

    monkeypatch.setenv("EMAIL_GMAIL_CLIENT_ID", "cid")
    monkeypatch.setenv("EMAIL_GMAIL_CLIENT_SECRET", "sec")
    # The attempt the callback took (oauth_attempts.take).
    state = {
        "provider": "gmail",
        "redirect_uri": "http://127.0.0.1:9090/api/email/oauth/gmail/callback",
    }
    stored: dict[str, str] = {}

    def fake_store(name: str, value: str, category: str = "email") -> bool:
        stored[name] = value
        return True

    monkeypatch.setattr(og, "vault_store", fake_store)
    monkeypatch.setattr(
        "kazma_skills.native.calendar.credentials._vault_store",
        fake_store,
    )
    monkeypatch.setattr(
        "kazma_skills.native.email_manager.credentials.vault_store",
        fake_store,
    )

    class FakeResp:
        def __init__(self, status: int, data: dict, text: str = ""):
            self.status_code = status
            self.content = b"1"
            self.text = text or "{}"
            self._data = data

        def json(self):
            return self._data

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            return FakeResp(
                200,
                {
                    "access_token": "at",
                    "refresh_token": "rt",
                    "scope": (
                        "https://www.googleapis.com/auth/gmail.modify "
                        "https://www.googleapis.com/auth/calendar openid"
                    ),
                },
            )

        async def get(self, url, *a, **k):
            u = str(url)
            if "calendar" in u:
                return FakeResp(200, {"items": []})
            if "gmail.googleapis.com" in u:
                return FakeResp(200, {"emailAddress": "user@company.com"})
            if "drive/v3/about" in u:
                return FakeResp(200, {"user": {}})
            if "tokeninfo" in u:
                return FakeResp(
                    200,
                    {
                        "scope": (
                            "https://www.googleapis.com/auth/gmail.modify "
                            "https://www.googleapis.com/auth/calendar"
                        )
                    },
                )
            return FakeResp(200, {"email": "user@company.com"})

    with patch("httpx.AsyncClient", return_value=FakeClient()):
        r = await og.finish_gmail_oauth("code123", state)
    assert r["ok"] is True
    assert r.get("calendar_ok") is True
    assert stored.get("calendar.google.access_token") == "at"
    assert stored.get("calendar.google.refresh_token") == "rt"


def _connect_both(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds

    for fn, val in (
        ("google_access_token", "g-tok"), ("google_refresh_token", ""), ("google_connected", True),
        ("microsoft_access_token", "m-tok"), ("microsoft_refresh_token", ""), ("microsoft_connected", True),
    ):
        monkeypatch.setattr(creds, fn, lambda v=val: v)


@pytest.mark.asyncio
async def test_all_calendar_tools_use_env_default_for_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import tools
    from kazma_skills.native.calendar.backends import google_calendar, outlook_calendar

    seen: list[str] = []

    def _stub(label: str):
        class _B:
            name = label
            def __init__(self, *a, **k) -> None: seen.append(label)
            async def list_events(self, *a, **k): return []
            async def create_event(self, *a, **k): return {"id": "ev1", "provider": label}
            async def update_event(self, *a, **k): return {"id": "ev1", "provider": label}
            async def delete_event(self, *a, **k): return True
            async def find_free_slots(self, *a, **k): return []
        return _B

    _connect_both(monkeypatch)
    monkeypatch.setattr(google_calendar, "GoogleCalendarBackend", _stub("google"))
    monkeypatch.setattr(outlook_calendar, "OutlookCalendarBackend", _stub("outlook"))
    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", "outlook")
    for call in (
        tools.list_events(), tools.update_event("ev1", {"summary": "Moved"}),
        tools.create_event("Sync", "2027-01-05T15:00:00Z", "2027-01-05T15:30:00Z"),
        tools.delete_event("ev1"), tools.find_free_slots("2027-01-05"),
    ):
        out = await answer(call)
        assert "(outlook)" in out or "Calendar: outlook" in out, out
    assert seen == ["outlook"] * 5


def test_named_provider_and_account_win_over_env_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds, router as cal_router
    from kazma_skills.native.email_manager import accounts

    _connect_both(monkeypatch)
    monkeypatch.setattr(cal_router, "_sandbox_instances", {})
    monkeypatch.setattr(accounts, "resolve_account", lambda n: "gmail" if n == "gmail" else "account:work")
    monkeypatch.setattr(accounts, "account_calendar", lambda a: {"kind": "gmail", "access": "w", "refresh": ""})
    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", "outlook")
    assert [cal_router.resolve_provider(v) for v in ("auto", "", None)] == ["outlook"] * 3
    assert creds.status_summary()["active_provider"] == "outlook"
    assert [cal_router.get_backend(p).name for p in ("auto", "google", "sandbox")] == ["outlook", "google", "sandbox"]
    assert [cal_router.get_backend("auto", account=a).name for a in ("work", "gmail")] == ["google:work", "google"]
    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", "auto")
    assert cal_router.resolve_provider("auto") == creds.status_summary()["active_provider"] == "google"
    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", "gogle")
    assert creds.status_summary()["active_provider"] == "none"


@pytest.mark.asyncio
async def test_disconnected_env_default_is_refused_for_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds, router as cal_router
    from kazma_skills.native.calendar.tools import list_events

    _connect_both(monkeypatch)
    monkeypatch.setattr(creds, "microsoft_access_token", lambda: "")
    monkeypatch.setattr(creds, "microsoft_connected", lambda: False)
    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", "outlook")
    for arg in (None, "", "auto"):
        with pytest.raises(cal_router.CalendarNotConnectedError) as exc:
            cal_router.get_backend(arg)
        assert exc.value.provider == "outlook" and exc.value.hint == cal_router.OUTLOOK_NOT_CONNECTED
    assert await answer(list_events()) == f"Error: {cal_router.OUTLOOK_NOT_CONNECTED}"


@pytest.mark.asyncio
async def test_unknown_calendar_provider_is_refused_in_call_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import router as cal_router
    from kazma_skills.native.calendar.tools import create_event

    monkeypatch.setattr(cal_router, "_sandbox_instances", {})
    cases = ((None, ("gogle", "gmail")), ("gogle", (None, "", "auto")))
    for env_val, args in cases:
        monkeypatch.delenv("KAZMA_CALENDAR_PROVIDER", raising=False)
        if env_val:
            monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", env_val)
        for arg in args:
            bad = env_val or arg
            for fn in (cal_router.resolve_provider, cal_router.get_backend):
                with pytest.raises(cal_router.CalendarNotConnectedError) as exc:
                    fn(arg)
                assert exc.value.provider == bad and f"Unknown calendar provider '{bad}'" in exc.value.hint
        call = create_event("S", "2027-01-05T15:00:00Z", "2027-01-05T15:30:00Z", provider=args[0] or "auto")
        assert (await answer(call)).startswith("Error: Unknown calendar provider 'gogle'")
        assert not cal_router._sandbox_instances


def test_other_space_does_not_inherit_owners_calendar_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_core.spaces import scope
    from kazma_skills.native.calendar import router as cal_router
    from kazma_skills.native.email_manager import credentials as mail_creds

    _connect_both(monkeypatch)
    monkeypatch.setattr(scope, "_enforced", True)
    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", "outlook")
    space_vault: dict[str, str] = {}
    monkeypatch.setattr(mail_creds, "_raw_retrieve", lambda name: space_vault.get(name, ""))
    with scope.bind_scope(scope.OWNER_SPACE_ID, scope.OWNER_ACCOUNT_ID):
        assert cal_router.resolve_provider("auto") == "outlook"
    with scope.bind_scope("s111111111111", "member-1"):
        assert cal_router.resolve_provider("auto") == "google"
        space_vault["space:s111111111111:env.KAZMA_CALENDAR_PROVIDER"] = "sandbox"
        assert cal_router.resolve_provider("auto") == "sandbox"


_CAL_ARGS = {
    "create_event": {"summary": "S", "start": "2027-01-05T15:00:00Z", "end": "2027-01-05T15:30:00Z"},
    "update_event": {"event_id": "ev1", "fields": {"summary": "Moved"}},
    "delete_event": {"event_id": "ev1"},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ("create_event", "update_event", "delete_event"))
async def test_calendar_mutators_refuse_before_card_when_unconnected(monkeypatch: pytest.MonkeyPatch, name) -> None:
    from kazma_core.safety.call_preflight import call_refusal, needs_preflight
    from kazma_skills.native.calendar import credentials as creds, router as cal_router

    monkeypatch.delenv("KAZMA_CALENDAR_PROVIDER", raising=False)
    for fn in ("google_access_token", "google_refresh_token", "microsoft_access_token", "microsoft_refresh_token"):
        monkeypatch.setattr(creds, fn, lambda: "")
    monkeypatch.setattr(creds, "google_connected", lambda: False)
    monkeypatch.setattr(creds, "microsoft_connected", lambda: False)
    monkeypatch.setattr(cal_router, "_sandbox_instances", {})
    assert needs_preflight(name)
    args = dict(_CAL_ARGS[name])
    assert await call_refusal(name, args) == cal_router.CALENDAR_NOT_CONNECTED
    assert await call_refusal(name, {**args, "provider": "google"}) == cal_router.GOOGLE_NOT_CONNECTED
    assert await call_refusal(name, {**args, "provider": "sandbox"}) is None
    monkeypatch.setenv("KAZMA_CALENDAR_PROVIDER", "sandbox")
    assert await call_refusal(name, args) is None
    assert not cal_router._sandbox_instances
    assert cal_router.get_backend() is cal_router.get_backend("sandbox")


@pytest.mark.asyncio
async def test_calendar_readers_say_hint_when_unconnected(monkeypatch: pytest.MonkeyPatch) -> None:
    from kazma_skills.native.calendar import credentials as creds, router as cal_router, tools

    monkeypatch.delenv("KAZMA_CALENDAR_PROVIDER", raising=False)
    monkeypatch.setattr(creds, "google_connected", lambda: False)
    monkeypatch.setattr(creds, "microsoft_connected", lambda: False)
    monkeypatch.setattr(cal_router, "_sandbox_instances", {})
    assert await answer(tools.list_events()) == f"Error: {cal_router.CALENDAR_NOT_CONNECTED}"
    assert await answer(tools.find_free_slots("2027-01-05")) == f"Error: {cal_router.CALENDAR_NOT_CONNECTED}"
