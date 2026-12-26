"""Deleting or changing a calendar event touches that event, and never something else.

The id comes from the model, and a page or a mail it read may have put it there. Written as a path, it left the events
of the calendar: "delete this event", approved, deleted a whole calendar, or a mail. The real tools and calendars run;
only Google's and Microsoft's answers are stand-ins, and every address asked for is read."""

from __future__ import annotations

from urllib.parse import unquote

import httpx
import pytest

from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_skills.native.calendar import router, tools
from kazma_skills.native.calendar.backends.google_calendar import GoogleCalendarBackend
from kazma_skills.native.calendar.backends.outlook_calendar import OutlookCalendarBackend

EVENTS = {"google": "/calendar/v3/calendars/primary/events/", "outlook": "/v1.0/me/events/"}
IDS = ["abc_20261225T090000Z", "AAMk/AG+I=", "../../work%40group.calendar.google.com", "../messages/AAMk1",
       "../../../calendars/primary", "x?sendUpdates=all", "x#y", "x/instances", "..\\..\\x"]


@pytest.fixture
def asked(monkeypatch) -> list[tuple[str, str]]:
    kept: list[tuple[str, str]] = []

    async def answer(request: httpx.Request) -> httpx.Response:
        kept.append((request.method, request.url.raw_path.decode()))
        return httpx.Response(204) if request.method == "DELETE" else httpx.Response(200, json={"id": "abc"})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    calendars = {"google": GoogleCalendarBackend, "outlook": OutlookCalendarBackend}
    monkeypatch.setattr(router, "get_backend", lambda provider, account=None: calendars[provider]("demo-access"))
    return kept


@pytest.mark.parametrize("event_id", IDS)
@pytest.mark.parametrize("provider", EVENTS)
async def test_the_id_names_one_event_of_this_calendar(asked, provider, event_id) -> None:
    said = await tools.delete_event(event_id, provider=provider)
    await tools.update_event(event_id, {"summary": "موعد"}, provider=provider)
    assert said.startswith(f"Event {event_id} deleted"), said
    assert [method for method, _ in asked] == ["DELETE", "PATCH"]
    for _, path in asked:
        named = path.removeprefix(EVENTS[provider])
        assert path != named and "/" not in named and "?" not in named, f"outside the calendar's events: {path}"
        assert unquote(named) == event_id


@pytest.mark.parametrize("event_id", ["", " ", ".", "..", " .. "])
@pytest.mark.parametrize("provider", EVENTS)
async def test_an_id_that_names_no_event_reaches_nobody(asked, provider, event_id) -> None:
    """Dots cannot be written another way: ".." is the calendar the events are in."""
    for call in (tools.delete_event(event_id, provider=provider),
                 tools.update_event(event_id, {"summary": "x"}, provider=provider)):
        with pytest.raises(RefusedBeforeEffect, match="event_id"):
            await call
    assert not asked
