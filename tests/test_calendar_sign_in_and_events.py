"""The calendar is connected only when it is, and an event lands at the hour the person asked for.

What goes wrong for the owner otherwise: Settings says "connected" and tomorrow's reminder reads nothing; "at three"
becomes six o'clock in Kuwait; Kazma answers "updated" when Google said no, or makes the same meeting twice. The real
routes, tools, calendars and vault run; only Google's and Microsoft's answers are stand-ins."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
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
CUT = Mock(side_effect=httpx.ReadTimeout("no answer"))
SAID, DAYS = {"summary": "عيد", "location": "بيت", "description": "غداء"}, {"start": "2027-01-06", "end": "2027-01-07"}
STARTS = {
    "google_calendar": ("/api/calendar/oauth/google/start", "/api/email/oauth/gmail/callback", "calendar_oauth"),
    "gmail": ("/api/email/oauth/gmail/start", "/api/email/oauth/gmail/callback", "email_oauth"),
    "ms_calendar": ("/api/calendar/oauth/microsoft/start", "/api/email/oauth/microsoft/callback", "calendar_oauth"),
    "microsoft": ("/api/email/oauth/microsoft/start", "/api/email/oauth/microsoft/callback", "email_oauth"),
}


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


@pytest.fixture
def settings_page(tmp_path, monkeypatch):
    """The real sign-in and status routes over a real vault of the test's own."""
    from kazma_ui import calendar_api, email_api

    for name in [n for n in os.environ if n.startswith(("EMAIL_", "GOOGLE_", "MS_", "KAZMA_CALENDAR"))]:
        monkeypatch.delenv(name)
    for name, value in (("KAZMA_VAULT_KEY", "k" * 64), ("KAZMA_PUBLIC_URL", ORIGIN), ("EMAIL_MS_CLIENT_ID", "standin"),
                        ("EMAIL_GMAIL_CLIENT_ID", "a.apps.googleusercontent.com"), ("EMAIL_GMAIL_CLIENT_SECRET", "b")):
        monkeypatch.setenv(name, value)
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


def _google(*, scope: str = f"openid {CALENDAR}", calendar: int = 200):
    events = {"items": []} if calendar == 200 else {"error": {"errors": [{"reason": "insufficientPermissions"}]}}
    given = {"/token": {"access_token": "demo-access", "refresh_token": "demo-refresh", "scope": scope},
             "/oauth2/v2/userinfo": {"email": "noura@example.com"}}
    return lambda r: httpx.Response(200 if r.url.path in given else calendar, json=given.get(r.url.path, events))


def test_a_connected_calendar_is_still_connected_after_a_restart(settings_page, outside) -> None:
    outside.answer = _google()
    told = _sign_in(settings_page, "google_calendar")
    assert told["calendar_oauth"] == ["ok"] and told["email"] == ["noura@example.com"]
    _forget_the_process()
    status = settings_page.get("/api/calendar/status").json()
    assert status["google_connected"] and status["google_address"] == "noura@example.com"
    assert {"_token": "demo-access", "_refresh": "demo-refresh"}.items() <= vars(router.get_backend("google")).items()


NOT_CONNECTED = {
    "the person left the calendar box unticked": (_google(scope="openid", calendar=403), "Calendar"),
    "Google refused the code": (lambda _r: httpx.Response(400, json={"error_description": "Bad code"}), "Bad code"),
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
@pytest.mark.parametrize("answer", [CUT, lambda _r: httpx.Response(502, text="<html>")], ids=["cut", "a page"])
def test_a_silent_provider_brings_the_person_back_with_a_reason(settings_page, outside, which, answer) -> None:
    outside.answer = answer
    told = _sign_in(settings_page, which)
    assert told[STARTS[which][2]] == ["error"] and "nothing was connected" in told["msg"][0]


def test_a_vault_that_keeps_nothing_is_not_a_connection(settings_page, outside, monkeypatch) -> None:
    outside.answer = _google()
    monkeypatch.setattr(vault_mod.SecretVault, "store", Mock(side_effect=OSError("disk is full")))
    told = _sign_in(settings_page, "google_calendar")
    assert told["calendar_oauth"] == ["error"] and "not kept" in told["msg"][0]


@pytest.fixture
def calendars(monkeypatch, outside):
    """The real calendars, signed in; the operator's clock is set by ``KAZMA_TZ``."""
    from kazma_core.config_store import get_config_store

    get_config_store().delete("cron.timezone")
    monkeypatch.setenv("KAZMA_TZ", "Asia/Kuwait")
    made = {"google": GoogleCalendarBackend("demo-access"), "outlook": OutlookCalendarBackend("demo-access"),
            "sandbox": SandboxBackend()}
    monkeypatch.setattr(router, "select_backend", lambda provider, account=None: lambda: made[account or provider])
    return made


def _instants(moment: dict[str, str]) -> set[datetime]:
    """Google reads the offset in the time, Microsoft documents only the zone beside it: both have to agree."""
    said = datetime.fromisoformat(moment["dateTime"])
    beside = said.replace(tzinfo=ZoneInfo(moment["timeZone"]))
    return {beside.astimezone(timezone.utc), (said if said.tzinfo else beside).astimezone(timezone.utc)}


@pytest.mark.parametrize("change", ["create", "update", "start", "end"])
@pytest.mark.parametrize("provider", ["google", "outlook"])
@pytest.mark.parametrize(("zone", "start", "end", "utc"), [
    ("Asia/Kuwait", "2027-07-01T15:00", "2027-07-01T16:00", "2027-07-01T12:00+00:00"),
    ("Asia/Kuwait", "2027-01-05T15:00:00", "2027-01-05T16:00:00", "2027-01-05T12:00+00:00"),
    ("Europe/London", "2027-07-01T15:00", "2027-07-01T16:00", "2027-07-01T14:00+00:00"),
    ("Europe/London", "2027-01-05T15:00", "2027-01-05T16:00", "2027-01-05T15:00+00:00"),
    ("Europe/London", "2027-07-01T15:00:00+03:00", "2027-07-01T16:00:00+03:00", "2027-07-01T12:00+00:00"),
    ("Asia/Kuwait", "2027-07-01T15:00+03:00", "2027-07-01T12:30Z", "2027-07-01T12:00+00:00"),
], ids=["Kuwait, summer", "Kuwait, winter", "London, summer", "London, winter", "an offset", "two offsets"])
async def test_an_event_is_at_the_hour_the_person_said(
        calendars, outside, monkeypatch, change, provider, zone, start, end, utc) -> None:
    monkeypatch.setenv("KAZMA_TZ", zone)
    both = {"start": start, "end": end}
    if change == "create":
        said = await tools.create_event("موعد الطبيب", start, end, account=provider)
        assert said.startswith("Event created") and "ev1" in said
    else:  # one side alone, or both
        await tools.update_event("ev1", {change: start} if change in both else both, account=provider)
    (body,) = (json.loads(r.content) for r in outside.asked)
    moved = body[change if change in both else "start"]
    assert _instants(moved) == {datetime.fromisoformat(utc)}, moved
    assert change in both or max(_instants(body["start"])) < min(_instants(body["end"]))
    assert not body.get("isAllDay", moved.get("date", change != "create")), "a whole-day event would stay one, and refuse the hour"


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


@pytest.mark.parametrize(("provider", "words", "days"), [
    ("google", SAID, {side: {"date": day} for side, day in DAYS.items()}),
    ("outlook", {"subject": "عيد", "location": {"displayName": "بيت"}, "body": {"contentType": "Text", "content": "غداء"}},
     {"isAllDay": True, **{side: {"dateTime": f"{day}T00:00:00", "timeZone": "UTC"} for side, day in DAYS.items()}}),
])
async def test_an_event_has_the_words_and_the_whole_day_it_was_given(calendars, outside, provider, words, days) -> None:
    """A whole day is a date to Google and a marked midnight to Microsoft; both refuse one that is given an hour."""
    await tools.create_event(**SAID, **DAYS, provider=provider)
    await tools.update_event("ev1", SAID, provider=provider)
    await tools.update_event("ev1", {**DAYS, "location": None}, provider=provider)
    made, worded, moved = (json.loads(r.content) for r in outside.asked)
    assert provider == "outlook" or [moved[side].pop("dateTime", "kept") for side in DAYS] == [None, None], "an hour stays"
    assert (made, worded, moved) == (words | days, words, days)
    assert all(r.url.path.endswith("/events/ev1") for r in outside.asked[1:]), "another event was changed"


@pytest.mark.parametrize("fields", [{}, {"title": "Dentist"}, {"summary": "x", "when": "2027-01-05T15:00"}])
async def test_a_change_the_calendar_cannot_make_is_never_called_updated(calendars, outside, fields) -> None:
    with pytest.raises(RefusedBeforeEffect, match="summary, start, end, location, description"):
        await tools.update_event("ev1", fields, provider="google")
    assert not outside.asked


@pytest.fixture
def run(calendars):
    """The two tools as the agent runs them, through the real registry."""
    registry = LocalToolRegistry()
    for tool in (tools.create_event, tools.update_event):
        registry.register_function(tool.__name__, tool)
    async def call(change: str, provider: str) -> dict:
        given = {"create_event": {"summary": "موعد", "start": "2027-01-05T15:00", "end": "2027-01-05T16:00"},
                 "update_event": {"event_id": "ev1", "fields": {"summary": "موعد"}}}[change]
        return await registry.execute(change, {**given, "provider": provider, "_hitl_approved": True})
    return call


@pytest.mark.parametrize("answer", [CUT, *(lambda _r, code=code: httpx.Response(code, json={"error": {"code": code}})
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
    outside.answer = lambda r: httpx.Response(401 if "demo" in r.headers["authorization"] else 200, json={"id": "ev1"})
    assert not (await run("create_event", "google"))["is_error"]
    assert [r.headers["authorization"] for r in outside.asked] == ["Bearer demo-access", "Bearer renewed"]


async def test_an_event_that_is_not_there_was_not_updated(run) -> None:
    await run("create_event", "sandbox")
    result = await run("update_event", "sandbox")
    assert result["is_error"] and "Event updated" not in result["content"], result["content"]


async def test_outlooks_hours_say_they_are_utc(calendars, outside) -> None:
    """Microsoft names UTC beside the time: listed bare, 12:00 was told to a person whose meeting is at 15:00."""
    twelve, one, sixth, seventh = ({"dateTime": f"2027-01-0{at}:00:00.0000000", "timeZone": "UTC"}
                                   for at in ("5T12", "5T13", "6T00", "7T00"))
    outside.answer = lambda _r: httpx.Response(200, json={"value": [
        {"id": "a", "subject": "اجتماع", "start": twelve, "end": one},
        {"id": "b", "subject": "عيد", "isAllDay": True, "start": sixth, "end": seventh}]})
    listed = await tools.list_events(provider="outlook")
    assert "2027-01-05T12:00:00Z → 2027-01-05T13:00:00Z" in listed and "2027-01-06 → 2027-01-07" in listed
