"""The calendar is connected only when it is, and an event lands at the hour the person asked for.

What goes wrong for the owner otherwise: Settings says "connected" and tomorrow's reminder reads nothing; "at three"
becomes six o'clock in Kuwait; Kazma answers "updated" when Google said no, or makes the same meeting twice. The real
routes, tools, calendars and vault run; only Google's and Microsoft's answers are stand-ins."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.security import vault as vault_mod

from kazma_skills.native.calendar import router, tools
from kazma_skills.native.calendar.backends.google_calendar import GoogleCalendarBackend
from kazma_skills.native.calendar.backends.outlook_calendar import OutlookCalendarBackend
from kazma_skills.native.calendar.backends.sandbox import SandboxBackend

ORIGIN = "http://testserver"
CALENDAR = "https://www.googleapis.com/auth/calendar"
STARTS = {
    "google_calendar": ("/api/calendar/oauth/google/start", "/api/email/oauth/gmail/callback", "calendar_oauth"),
    "gmail": ("/api/email/oauth/gmail/start", "/api/email/oauth/gmail/callback", "email_oauth"),
    "outlook_calendar": ("/api/calendar/oauth/microsoft/start", "/api/email/oauth/microsoft/callback", "calendar_oauth"),
    "microsoft": ("/api/email/oauth/microsoft/start", "/api/email/oauth/microsoft/callback", "email_oauth"),
}
Answer = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def outside(monkeypatch):
    """Google and Microsoft: ``outside.answer`` decides, ``outside.asked`` keeps every request."""
    here = SimpleNamespace(asked=[], answer=lambda _request: httpx.Response(200, json={"id": "ev1"}))

    async def handle(request: httpx.Request) -> httpx.Response:
        here.asked.append(request)
        return here.answer(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kw: real(transport=httpx.MockTransport(handle)))
    return here


# ── signing in ───────────────────────────────────────────────────────────


@pytest.fixture
def settings_page(tmp_path, monkeypatch):
    """The real sign-in and status routes over a real vault of the test's own."""
    from kazma_ui import calendar_api, email_api

    for name in [n for n in os.environ if n.startswith(("EMAIL_", "GOOGLE_", "MS_", "KAZMA_CALENDAR"))]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("KAZMA_VAULT_KEY", "k" * 64)
    monkeypatch.setenv("KAZMA_PUBLIC_URL", ORIGIN)
    monkeypatch.setenv("EMAIL_GMAIL_CLIENT_ID", "standin.apps.googleusercontent.com")
    monkeypatch.setenv("EMAIL_GMAIL_CLIENT_SECRET", "standin-secret")
    monkeypatch.setenv("EMAIL_MS_CLIENT_ID", "standin-azure-app")
    vault = vault_mod.SecretVault(db_path=str(tmp_path / "vault.db"))
    monkeypatch.setattr(vault_mod, "get_vault", lambda: vault)
    app = FastAPI()
    for routes in (email_api.router, email_api.protected_router, calendar_api.router, calendar_api.protected_router):
        app.include_router(routes)
    yield TestClient(app, raise_server_exceptions=False)
    vault.close()
    _forget_the_process()


def _forget_the_process() -> None:
    """What a restart leaves: the vault, and none of the tokens the process held."""
    for name in [n for n in os.environ if n.startswith(("GOOGLE_CALENDAR", "MS_CALENDAR", "EMAIL_GMAIL_A",
                                                        "EMAIL_GMAIL_R", "EMAIL_GMAIL_SCOPES", "EMAIL_MS_A"))]:
        os.environ.pop(name)


def _sign_in(page: TestClient, which: str) -> dict[str, list[str]]:
    """The person's click, the provider's consent page, and back: what Settings is told."""
    start, callback, _flag = STARTS[which]
    begun = page.post(start, json={}, headers={"origin": ORIGIN, "x-requested-with": "XMLHttpRequest"})
    state = parse_qs(urlsplit(begun.json()["authorize_url"]).query)["state"][0]
    back = page.get(callback, params={"code": "consent-code", "state": state}, follow_redirects=False)
    assert back.status_code == 302, f"an error page in place of Settings: {back.status_code} {back.text[:200]}"
    return parse_qs(urlsplit(back.headers["location"]).query)


def _google(*, scope: str = f"openid {CALENDAR}", calendar: int = 200) -> Answer:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "demo-access", "refresh_token": "demo-refresh",
                                             "scope": scope})
        if "userinfo" in request.url.path:
            return httpx.Response(200, json={"email": "noura@example.com"})
        denied = {"error": {"status": "PERMISSION_DENIED", "errors": [{"reason": "insufficientPermissions"}]}}
        return httpx.Response(calendar, json={"items": []} if calendar == 200 else denied)
    return answer


def test_a_connected_calendar_is_still_connected_after_a_restart(settings_page, outside) -> None:
    outside.answer = _google()
    told = _sign_in(settings_page, "google_calendar")
    assert told["calendar_oauth"] == ["ok"] and told["email"] == ["noura@example.com"]
    _forget_the_process()
    status = settings_page.get("/api/calendar/status").json()
    assert status["google_connected"] and status["google_address"] == "noura@example.com"
    calendar = router.get_backend("google")
    assert (calendar._token, calendar._refresh) == ("demo-access", "demo-refresh")


def _cut(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("no answer", request=request)


NOT_CONNECTED = {
    "the person left the calendar box unticked": (_google(scope="openid", calendar=403), "Calendar"),
    "Google refused the code": (lambda _r: httpx.Response(
        400, json={"error": "invalid_grant", "error_description": "Bad code"}), "Bad code"),
    "Google gave no token": (lambda _r: httpx.Response(200, json={}), "access_token"),
}


@pytest.mark.parametrize("why", NOT_CONNECTED)
def test_a_sign_in_that_gave_no_calendar_says_why_and_connects_nothing(settings_page, outside, why) -> None:
    outside.answer, said = NOT_CONNECTED[why]
    told = _sign_in(settings_page, "google_calendar")
    assert told["calendar_oauth"] == ["error"] and said in told["msg"][0]
    assert not settings_page.get("/api/calendar/status").json()["google_connected"]
    with pytest.raises(router.CalendarNotConnectedError):
        router.get_backend("google")


@pytest.mark.parametrize("which", STARTS)
@pytest.mark.parametrize("answer", [_cut, lambda _r: httpx.Response(502, text="<html>")], ids=["cut", "a page"])
def test_a_provider_that_does_not_answer_brings_the_person_back_with_a_reason(
        settings_page, outside, which, answer) -> None:
    outside.answer = answer
    told = _sign_in(settings_page, which)
    assert told[STARTS[which][2]] == ["error"] and "nothing was connected" in told["msg"][0]


def test_a_vault_that_keeps_nothing_is_not_a_connection(settings_page, outside, monkeypatch) -> None:
    outside.answer = _google()

    def full(*_args, **_kw) -> None:
        raise OSError("disk is full")

    monkeypatch.setattr(vault_mod.SecretVault, "store", full)
    told = _sign_in(settings_page, "google_calendar")
    assert told["calendar_oauth"] == ["error"] and "not kept" in told["msg"][0]


# ── creating and changing an event ───────────────────────────────────────


@pytest.fixture
def calendars(monkeypatch, outside):
    """The real calendars, signed in; the operator's clock is set by ``KAZMA_TZ``."""
    from kazma_core.config_store import get_config_store

    get_config_store().delete("cron.timezone")
    monkeypatch.setenv("KAZMA_TZ", "Asia/Kuwait")
    made = {"google": GoogleCalendarBackend("demo-access"), "outlook": OutlookCalendarBackend("demo-access"),
            "sandbox": SandboxBackend()}
    monkeypatch.setattr(router, "get_backend", lambda provider, account=None: made[provider])
    return made


def _sent(outside) -> dict:
    assert len(outside.asked) == 1, f"asked {len(outside.asked)} times"
    return json.loads(outside.asked[0].content)


def _instants(moment: dict[str, str]) -> set[datetime]:
    """What a provider may understand: Google takes the offset in the time, Microsoft documents only the zone named
    beside it. Both must be the same moment."""
    said = datetime.fromisoformat(moment["dateTime"])
    beside = said.replace(tzinfo=ZoneInfo(moment["timeZone"]))
    return {beside.astimezone(timezone.utc), (said if said.tzinfo else beside).astimezone(timezone.utc)}


@pytest.mark.parametrize("change", ["create", "update"])
@pytest.mark.parametrize("provider", ["google", "outlook"])
@pytest.mark.parametrize(("zone", "start", "end", "utc"), [
    ("Asia/Kuwait", "2027-07-01T15:00", "2027-07-01T16:00", "2027-07-01T12:00+00:00"),
    ("Asia/Kuwait", "2027-01-05T15:00:00", "2027-01-05T16:00:00", "2027-01-05T12:00+00:00"),
    ("Europe/London", "2027-07-01T15:00", "2027-07-01T16:00", "2027-07-01T14:00+00:00"),
    ("Europe/London", "2027-01-05T15:00", "2027-01-05T16:00", "2027-01-05T15:00+00:00"),
    ("Europe/London", "2027-07-01T15:00:00+03:00", "2027-07-01T16:00:00+03:00", "2027-07-01T12:00+00:00"),
    ("Asia/Kuwait", "2027-07-01T15:00+03:00", "2027-07-01T12:30Z", "2027-07-01T12:00+00:00"),
    ("Asia/Kuwait", "2027-07-01", "2027-07-02", "2027-06-30T21:00+00:00"),
], ids=["Kuwait, summer", "Kuwait, winter", "London, summer", "London, winter", "an offset", "two offsets", "a whole day"])
async def test_an_event_is_at_the_hour_the_person_said(
        calendars, outside, monkeypatch, change, provider, zone, start, end, utc) -> None:
    monkeypatch.setenv("KAZMA_TZ", zone)
    if change == "create":
        said = await tools.create_event("موعد الطبيب", start, end, provider=provider)
        assert said.startswith("Event created")
    else:
        await tools.update_event("ev1", {"start": start, "end": end}, provider=provider)
    body = _sent(outside)
    assert _instants(body["start"]) == {datetime.fromisoformat(utc)}, body["start"]
    assert max(_instants(body["start"])) < min(_instants(body["end"]))


@pytest.mark.parametrize(("start", "end", "why"), [
    ("2027-01-05T16:00", "2027-01-05T15:00", "after the start"),
    ("2027-01-05", "2027-01-05", "next day"),
    ("غدًا الساعة ٣", "2027-01-05T15:00", "غدًا الساعة ٣"),
])
@pytest.mark.parametrize("provider", ["google", "outlook", "sandbox"])
async def test_a_time_that_cannot_be_is_refused_before_anything_is_sent(calendars, outside, provider, start, end, why):
    for call in (tools.create_event("اجتماع", start, end, provider=provider),
                 tools.update_event("ev1", {"start": start, "end": end}, provider=provider)):
        with pytest.raises(RefusedBeforeEffect, match=why):
            await call
    assert not outside.asked


async def test_only_the_fields_the_person_named_change(calendars, outside) -> None:
    await tools.update_event("ev1", {"summary": "اجتماع الفريق", "location": None}, provider="google")
    assert _sent(outside) == {"summary": "اجتماع الفريق"}, "a field nobody named was cleared"


@pytest.mark.parametrize("fields", [{}, {"title": "Dentist"}, {"summary": "x", "when": "2027-01-05T15:00"}])
async def test_a_change_the_calendar_cannot_make_is_never_called_updated(calendars, outside, fields) -> None:
    with pytest.raises(RefusedBeforeEffect, match="summary, start, end, location, description"):
        await tools.update_event("ev1", fields, provider="google")
    assert not outside.asked


@pytest.fixture
def run(calendars):
    """The two tools as the agent runs them, through the real registry."""
    registry = LocalToolRegistry()
    registry.register_function("create_event", tools.create_event)
    registry.register_function("update_event", tools.update_event)

    async def call(change: str, provider: str) -> dict:
        given = {"create_event": {"summary": "موعد", "start": "2027-01-05T15:00", "end": "2027-01-05T16:00"},
                 "update_event": {"event_id": "ev1", "fields": {"summary": "موعد"}}}[change]
        return await registry.execute(change, {**given, "provider": provider, "_hitl_approved": True})

    return call


@pytest.mark.parametrize("answer", [_cut, *(lambda _r, code=code: httpx.Response(code, json={"error": {"code": code}})
                                            for code in (400, 403, 404, 500))],
                         ids=["no answer", "400", "403", "404", "500"])
@pytest.mark.parametrize("change", ["create_event", "update_event"])
@pytest.mark.parametrize("provider", ["google", "outlook"])
async def test_a_change_not_confirmed_is_an_error_and_is_sent_once(run, outside, provider, change, answer) -> None:
    outside.answer = answer
    result = await run(change, provider)
    assert result["is_error"] and result["effect_uncertain"], result
    assert "Event created" not in result["content"] and "Event updated" not in result["content"]
    assert len(outside.asked) == 1, "a change whose outcome nobody knows was made again"


async def test_an_expired_token_is_renewed_and_the_event_is_made_once(run, outside, calendars, monkeypatch) -> None:
    async def renew() -> bool:
        calendars["google"]._token = "renewed"
        return True

    monkeypatch.setattr(calendars["google"], "_do_refresh", renew)
    outside.answer = lambda r: httpx.Response(200 if r.headers["authorization"] == "Bearer renewed" else 401,
                                              json={"id": "ev1"})
    assert not (await run("create_event", "google"))["is_error"]
    assert [r.headers["authorization"] for r in outside.asked] == ["Bearer demo-access", "Bearer renewed"]


async def test_an_event_that_is_not_there_was_not_updated(run) -> None:
    result = await run("update_event", "sandbox")
    assert result["is_error"] and "Event updated" not in result["content"], result["content"]


async def test_outlooks_hours_say_they_are_utc(calendars, outside) -> None:
    """Microsoft answers UTC and names it beside the time: listed bare, 12:00 was told to a person whose meeting is
    at 15:00. A whole day has no hour and stays a date."""
    def moment(at: str) -> dict[str, str]:
        return {"dateTime": f"{at}.0000000", "timeZone": "UTC"}

    outside.answer = lambda _r: httpx.Response(200, json={"value": [
        {"id": "a", "subject": "اجتماع", "start": moment("2027-01-05T12:00:00"), "end": moment("2027-01-05T13:00:00")},
        {"id": "b", "subject": "عيد", "isAllDay": True, "start": moment("2027-01-06T00:00:00"),
         "end": moment("2027-01-07T00:00:00")}]})
    listed = await tools.list_events(provider="outlook")
    assert "2027-01-05T12:00:00Z → 2027-01-05T13:00:00Z" in listed and "2027-01-06 → 2027-01-07" in listed
