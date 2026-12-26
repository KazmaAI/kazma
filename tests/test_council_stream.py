"""The council page's live stream never misses a change.

* It subscribes to the council's bell before it reads, so a change made
  between its first read and its subscribing is still sent: a council that
  ends as the stream opens is sent as ended (control: one that ends after
  the stream opened is sent as ended).
* On every heartbeat it reads again, so a change whose bell never rang
  (another process wrote it) is sent within one heartbeat.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from kazma_core.council import engine, store


def _run(coro):
    return asyncio.run(coro)


class _Request:
    """A page that stays. *meanwhile* runs once, when the stream has sent its
    first state and has not begun to wait: it asks for the page just there."""

    def __init__(self, meanwhile=None) -> None:
        self._meanwhile = meanwhile

    async def is_disconnected(self) -> bool:
        meanwhile, self._meanwhile = self._meanwhile, None
        if meanwhile is not None:
            await asyncio.to_thread(meanwhile)
        return False


def _stream_route():
    from unittest.mock import MagicMock

    from kazma_ui.council_api import create_council_router

    router = create_council_router(MagicMock())
    return next(r for r in router.routes if getattr(r, "path", "") == "/api/council/{council_id}/stream")


async def _events(cid: str, request: _Request) -> list[str]:
    """The name of every event up to the stream's own end, in order. The limit
    is only for a stream that never ends."""
    response = await _stream_route().endpoint(council_id=cid, request=request, after=0)
    out = []
    async with asyncio.timeout(30):
        async for frame in response.body_iterator:
            out.append(frame if isinstance(frame, str) else frame.decode())
    return [line.partition(":")[2].strip() for line in "".join(out).splitlines() if line.startswith("event:")]


def _council(cid: str, token: str) -> None:
    store.create_council(tenant="default", asker="owner", council_id=cid, title="t", subject="s",
                         language="en", seats=[{"letter": x, "provider": "p", "model": "m"} for x in "AB"],
                         max_rounds=0, cap_usd=1.0, cap_tokens=1_000_000, close_reserve_usd=0.0,
                         close_reserve_tokens=0, sealed_view="", settings={}, driver=token)


@pytest.fixture
def council():
    """A council that runs, and the write that ends it."""
    cid, token = "cstream" + uuid.uuid4().hex[:8], store.new_driver_token()
    _council(cid, token)
    yield cid, lambda: store.finish_council(cid, "done", "closed", token=token)
    store.forget_token(token)


@pytest.mark.parametrize(("read_no", "events"), [
    (1, ["state", "ended"]),  # after the route's "is there such a council?"
    (2, ["state", "state", "ended"]),  # after the stream read its first state: only the bell tells it
])
def test_a_council_that_ends_as_the_stream_opens_is_sent_as_ended(council, monkeypatch, read_no, events):
    cid, end = council
    real_read = engine.read
    reads = []

    async def read(council_id, *, after=0):
        state = await real_read(council_id, after=after)
        reads.append(council_id)
        if len(reads) == read_no:
            await asyncio.to_thread(end)
        return state

    monkeypatch.setattr(engine, "read", read)
    assert _run(_events(cid, _Request())) == events


def test_control_a_council_that_ends_after_the_stream_opened_is_sent_as_ended(council):
    """The bell wakes the stream: no heartbeat (15 s) comes before the end."""
    cid, end = council
    assert _run(_events(cid, _Request(end))) == ["state", "state", "ended"]


def test_a_change_whose_bell_never_rang_is_sent_at_the_next_heartbeat(council, monkeypatch):
    import kazma_ui.council_api as api
    from kazma_core.council import live

    # Written as another process would: no bell rings here.
    monkeypatch.setattr(live, "changed", lambda council_id: None)
    monkeypatch.setattr(api, "_HEARTBEAT_S", 0.2)
    cid, end = council
    assert _run(_events(cid, _Request(end))) == ["state", "heartbeat", "state", "ended"]
