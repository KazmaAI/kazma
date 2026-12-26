"""Microsoft Outlook calendar backend via MS Graph.

Tokens come from :mod:`kazma_skills.native.calendar.credentials` (vault +
env, including the Microsoft mail grant when it includes Calendars.*).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

from kazma_core.http_tls import shared_ssl_context

logger = logging.getLogger(__name__)

_GRAPH = "https://graph.microsoft.com/v1.0/me"
_refresh_lock = asyncio.Lock()


def _keep_refreshed_tokens(
    access: str, new_refresh: str, used_refresh: str, scope: str, alias: str = ""
) -> None:
    """Store a refreshed calendar grant (vault I/O: run off the loop).

    An extra account's (*alias*) goes to its own keys only -- its mail and
    calendar share that grant. For the main account, the calendar and the
    mailbox each get the new tokens only while they hold this very grant (a
    mail sign-in copies the same tokens to the calendar;
    ``refreshed_grants``). A calendar refresh used to write them
    unconditionally -- back after the owner disconnected Microsoft mail, and
    over a mailbox signed in as another account.
    """
    if alias:
        from kazma_skills.native.email_manager.accounts import persist_account_tokens

        persist_account_tokens(alias, access, new_refresh, replaces=used_refresh)
        return
    from kazma_skills.native.email_manager.refreshed_grants import keep_refreshed_microsoft_grant

    keep_refreshed_microsoft_grant(used_refresh, access, new_refresh, scope)


def _when(moment: dict[str, Any], all_day: bool) -> str:
    """Graph's time as the other calendars say it. Its zone stands beside the
    time (UTC, unless asked otherwise): dropped, 12:00 was read as the
    person's own noon. A whole day is midnight UTC whatever the zone: a date."""
    text = str(moment.get("dateTime") or "")
    day, _, clock = text.partition("T")
    if all_day and clock.startswith("00:00"):
        return day
    return f"{text.split('.')[0]}Z" if clock and moment.get("timeZone") == "UTC" else text


def _sides(times: dict[str, str]) -> dict[str, Any]:
    """Start and end as Graph takes them: dates are midnights, marked a whole day."""
    whole_day = all(len(at) == 10 for at in times.values())
    return {"isAllDay": whole_day} | {
        side: {"dateTime": f"{at}T00:00:00" if whole_day else at, "timeZone": "UTC"} for side, at in times.items()}


class OutlookCalendarBackend:
    """Microsoft Outlook calendar via MS Graph."""

    name = "outlook"

    def __init__(
        self,
        access_token: str,
        refresh_token: str = "",
        client_id: str = "",
        client_secret: str = "",
        tenant_id: str = "common",
        account_alias: str = "",
    ) -> None:
        self._token = access_token
        self._refresh = refresh_token
        self._client_id = client_id
        self._client_secret = client_secret
        self._tenant = tenant_id or "common"
        # An extra account's calendar (email_manager.accounts) keeps its
        # refreshes under its own name.
        self._alias = account_alias or ""
        if self._alias:
            self.name = f"outlook:{self._alias}"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    async def _ensure_token(self) -> None:
        if self._token and self._token != "pending_refresh":
            return
        await self._do_refresh()

    async def _do_refresh(self) -> bool:
        if not self._refresh or not self._client_id:
            return False
        import httpx

        async with _refresh_lock:
            token_url = (
                f"https://login.microsoftonline.com/{self._tenant}/oauth2/v2.0/token"
            )
            data = {
                "client_id": self._client_id,
                "grant_type": "refresh_token",
                "refresh_token": self._refresh,
            }
            if self._client_secret:
                data["client_secret"] = self._client_secret
            try:
                async with httpx.AsyncClient(timeout=30.0, verify=shared_ssl_context()) as c:
                    r = await c.post(token_url, data=data)
                    payload = r.json() if r.content else {}
                    if r.status_code >= 400:
                        logger.warning(
                            "[calendar.outlook] token refresh failed: %s",
                            payload.get("error_description") or r.status_code,
                        )
                        return False
                    access = payload.get("access_token") or ""
                    if not access:
                        return False
                    used_refresh = self._refresh
                    new_refresh = payload.get("refresh_token") or self._refresh
                    self._token = access
                    self._refresh = new_refresh
                    await asyncio.to_thread(
                        _keep_refreshed_tokens,
                        access,
                        new_refresh,
                        used_refresh,
                        str(payload.get("scope") or ""),
                        self._alias,
                    )
                    return True
            except Exception as exc:
                logger.warning("[calendar.outlook] token refresh failed: %s", exc)
                return False

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        import httpx

        await self._ensure_token()
        async with httpx.AsyncClient(timeout=30.0, verify=shared_ssl_context()) as c:
            r = await c.request(
                method, url, headers=self._headers(), params=params, json=json
            )
            if r.status_code == 401 and await self._do_refresh():
                r = await c.request(
                    method, url, headers=self._headers(), params=params, json=json
                )
            r.raise_for_status()
            if r.status_code == 204 or not r.content:
                return None
            return r.json()

    async def list_events(
        self, time_min: str, time_max: str, max_results: int = 25
    ) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            f"{_GRAPH}/calendarview",
            params={
                "startDateTime": time_min,
                "endDateTime": time_max,
                "$top": str(max_results),
                "$orderby": "start/dateTime",
            },
        )
        items = (data or {}).get("value", [])
        return [self._norm(e) for e in items]

    async def create_event(
        self,
        summary: str,
        start: str,
        end: str,
        location: str = "",
        description: str = "",
    ) -> dict[str, Any]:
        body = {
            "subject": summary,
            "body": {"contentType": "Text", "content": description},
            "location": {"displayName": location},
            **_sides({"start": start, "end": end}),
        }
        return self._norm(await self._request("POST", f"{_GRAPH}/events", json=body))

    async def update_event(
        self, event_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if "summary" in fields:
            body["subject"] = fields["summary"]
        if "description" in fields:
            body["body"] = {"contentType": "Text", "content": fields["description"]}
        if "location" in fields:
            body["location"] = {"displayName": fields["location"]}
        if times := {side: fields[side] for side in ("start", "end") if side in fields}:
            body |= _sides(times)
        return self._norm(
            await self._request("PATCH", f"{_GRAPH}/events/{quote(event_id, safe='')}", json=body)
        )

    async def delete_event(self, event_id: str) -> bool:
        import httpx

        await self._ensure_token()
        async with httpx.AsyncClient(timeout=30.0, verify=shared_ssl_context()) as c:
            r = await c.delete(f"{_GRAPH}/events/{quote(event_id, safe='')}", headers=self._headers())
            if r.status_code == 401 and await self._do_refresh():
                r = await c.delete(
                    f"{_GRAPH}/events/{quote(event_id, safe='')}", headers=self._headers()
                )
            return r.status_code in (204, 200)

    async def find_free_slots(
        self, date: str, duration_minutes: int = 30
    ) -> list[dict[str, str]]:
        import asyncio

        from kazma_skills.native.calendar.backends.base import free_slots, operator_zone, workday

        zone = await asyncio.to_thread(operator_zone)
        start, end = workday(date, zone)
        # Every event overlapping the working day: the provider's window
        # query returns those that began before it too (FA-112).
        events = await self.list_events(start.isoformat(), end.isoformat(), max_results=100)
        return free_slots(events, day=date, duration_minutes=duration_minutes, zone=zone)

    @staticmethod
    def _norm(e: dict[str, Any]) -> dict[str, Any]:
        start, end = (_when(e.get(side) or {}, bool(e.get("isAllDay"))) for side in ("start", "end"))
        loc = ((e.get("location") or {}).get("displayName")) or ""
        desc = ((e.get("body") or {}).get("content")) or ""
        return {
            "id": e.get("id", ""),
            "summary": e.get("subject", "(no title)"),
            "start": start,
            "end": end,
            "location": loc,
            "description": desc,
            "provider": "outlook",
        }
