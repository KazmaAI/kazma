"""A post booked by Kazma's older scheduler (``scheduled_fire._fire_post_inner``, ``fire_legacy_schedule``).

Such a booking names no account anyone checked, so nothing goes out for it by itself: it waits in X Studio until
its owner releases it, and then it goes out once. A mistake here is public: a post sent twice, or one sent after
its owner cancelled it. The real functions and stores run; X, and the chat the notice goes to, are stand-ins.
"""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from kazma_core.x_api import scheduled_fire
from kazma_core.x_api.client import XApiError

from tests.test_x_publication_service import env  # noqa: F401 -- the fixture

TEXT = "Our autumn news"


@pytest.fixture
def older(env, monkeypatch):  # noqa: F811
    """One older booking that is due, as a poll found it (``post``), and what its owner was told."""
    service, store, _, scheduled, state = env
    for name in ("KAZMA_X_SCHEDULE", "KAZMA_X_POST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(scheduled_fire, "get_x_scheduled_store", lambda: scheduled)
    told: list[str] = []

    async def chat(target, text, backend=None):
        told.append(text)
        return f"sent:{target}"

    monkeypatch.setattr(importlib.import_module("kazma_core.tools.send_message"), "send_message", chat)
    scheduled.add(text=TEXT, fire_at=time.time() - 5, delivery_target="telegram:1")
    (post,) = scheduled.list_due()
    return SimpleNamespace(service=service, store=store, scheduled=scheduled, state=state, told=told, post=post,
                           row=lambda: scheduled.get(post.id),
                           operations=lambda: store.list_operations(tenant_id="default"))


async def _every_way_again(older) -> None:
    """The copy an earlier poll still holds, and two whole polls."""
    await scheduled_fire._fire_post(older.post)
    await scheduled_fire._fire_due_posts()
    await scheduled_fire._fire_due_posts()


async def test_an_older_booking_waits_for_its_owner_who_is_told_so_once(older) -> None:
    await scheduled_fire._fire_post(older.post)
    await _every_way_again(older)

    assert older.state["calls"] == []
    (waiting,) = older.operations()
    assert (waiting["state"], waiting["outcome"]) == ("awaiting_approval", "not_sent")
    assert older.row().status == "held"
    # Nothing was sent: "it may be on X, do not book it again" would send its owner to look for it.
    (notice,) = older.told
    assert "was not published" in notice and TEXT in notice and "UNKNOWN" not in notice


async def test_two_polls_at_the_same_moment_are_one(older) -> None:
    elsewhere = older.scheduled.add(text=TEXT, fire_at=time.time() + 600, tenant_id="another-space")
    await asyncio.gather(*(scheduled_fire._fire_post(older.post) for _ in range(4)))
    assert older.state["calls"] == [] and len(older.operations()) == 1 and len(older.told) == 1
    assert older.scheduled.get(elsewhere, tenant_id="another-space").status == "pending"


async def test_stopped_before_the_list_knows_of_it_the_next_pass_makes_no_second_one(older, monkeypatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(older.service, "_project_pending", lambda: {})
        await scheduled_fire._fire_post(older.post)
    await _every_way_again(older)
    _waits_and_can_be_released(older)


@pytest.mark.parametrize("x_answers, status", [
    (None, "fired"),
    (XApiError("Forbidden", status=403), "failed"),
    (XApiError("X API timed out. Did not retry.", transient=True), "outcome_unknown"),
], ids=["published", "refused", "no answer"])
async def test_released_by_its_owner_it_goes_out_once_whatever_x_answers(older, x_answers, status) -> None:
    await scheduled_fire._fire_post(older.post)
    (waiting,) = older.operations()
    assert older.service.update_schedule(waiting["id"], expected_version=waiting["version"], action="reschedule",
                                         due_at=time.time() + 60)
    with older.store._connection() as conn:  # a minute later
        conn.execute("UPDATE x_operations SET due_at = ? WHERE id = ?", (time.time() - 1, waiting["id"]))
    older.state["error"] = x_answers

    await scheduled_fire._fire_due_posts()
    older.state["error"] = None
    await _every_way_again(older)

    assert older.state["calls"] == [(TEXT, "")]
    row = older.row()
    assert row.status == status and row.tweet_id == ("901" if status == "fired" else "")
    assert bool(row.error) is (status != "fired")


async def test_cancelled_between_the_poll_and_the_send_it_stays_cancelled(older) -> None:
    assert older.service.cancel_schedule(older.post.id)
    older.scheduled.add(text="Another one", fire_at=time.time() + 600)  # taken over: that brings no cancelled one back
    await scheduled_fire._fire_post(older.post)
    await _every_way_again(older)
    assert older.state["calls"] == [] and [row["text"] for row in older.operations()] == ["Another one"]
    assert older.told == []
    assert older.row().status == "cancelled"


@pytest.mark.parametrize("off, why", [("connector", "connector disabled"), ("KAZMA_X_POST", "connector disabled"),
                                      ("KAZMA_X_SCHEDULE", "scheduling disabled")])
async def test_switched_off_it_fails_and_does_not_go_out_when_x_is_back_on(older, monkeypatch, off, why) -> None:
    on = older.state["cfg"]
    with monkeypatch.context() as patch:
        if off != "KAZMA_X_SCHEDULE":  # the variable is read into the settings, which are a stand-in here
            older.state["cfg"] = replace(on, enabled=off != "connector", kill_switch=off == "KAZMA_X_POST")
        if off != "connector":
            patch.setenv(off, "0")
        await scheduled_fire._fire_post(older.post)
    older.state["cfg"] = on
    assert older.row().status == "failed" and why in older.row().error

    await _every_way_again(older)
    assert older.state["calls"] == [] and older.row().status == "failed"


async def test_interrupted_in_the_middle_and_fired_again_it_never_goes_out(older, monkeypatch) -> None:
    """Kazma stops while the booking is being taken over; the next start polls again."""
    entered, go_on = threading.Event(), threading.Event()

    def cut_off(**given):
        entered.set()
        go_on.wait(timeout=30)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(older.scheduled, "fence_legacy", cut_off)
        firing = asyncio.create_task(scheduled_fire._fire_post(older.post))
        assert await asyncio.to_thread(entered.wait, 30)
        firing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await firing
        go_on.set()

    await _every_way_again(older)
    _waits_and_can_be_released(older)


def _waits_and_can_be_released(older) -> None:
    """Nothing was sent, and that is known: "unknown" could never be released, nor the same words booked again."""
    assert older.state["calls"] == [] and older.row().status == "held"
    (waiting,) = older.operations()
    assert (waiting["state"], waiting["outcome"]) == ("awaiting_approval", "not_sent")
    assert older.service.update_schedule(waiting["id"], expected_version=waiting["version"], action="reschedule",
                                         due_at=time.time() + 60)


async def test_an_error_in_the_middle_leaves_it_waiting_for_its_owner(older, monkeypatch) -> None:
    """The store answers with an error once, after the booking was claimed."""
    async def nothing() -> None:
        return None

    def locked(**given):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(older.service, "fire_due_operations", nothing)
        patch.setattr(older.scheduled, "fence_legacy", locked)
        await scheduled_fire._fire_due_posts()
    await _every_way_again(older)
    _waits_and_can_be_released(older)


async def test_an_error_before_the_claim_leaves_another_kazmas_send_unknown(older, monkeypatch) -> None:
    """The poll found it, then another Kazma on the same data claimed it: whether that one sent it is not known here."""
    def claimed_elsewhere():
        older.scheduled.claim_send(older.post.id, tenant_id="default")
        raise RuntimeError("the settings cannot be read")

    with monkeypatch.context() as patch:
        patch.setattr(scheduled_fire._config, "get_x_config", claimed_elsewhere)
        patch.setattr(older.scheduled, "list_due", lambda: [older.post])
        patch.setattr(older.service, "fire_due_operations", lambda: asyncio.sleep(0))
        await scheduled_fire._fire_due_posts()
    await _every_way_again(older)
    assert older.state["calls"] == [] and older.row().status == "outcome_unknown"


async def test_a_send_an_older_kazma_never_finished_is_not_offered_as_unsent(older) -> None:
    """It may be on X already. After an upgrade the account is checked only later; until then every poll passes the
    row, and the second one called it "held, not sent": released, it would be public twice."""
    checked = older.state["cfg"]
    older.scheduled.claim_send(older.post.id, tenant_id="default")
    older.state["cfg"] = replace(checked, account_id="")
    await _every_way_again(older)
    assert older.row().status == "outcome_unknown"

    older.state["cfg"] = checked
    await _every_way_again(older)
    (kept,) = older.operations()
    assert kept["state"] == "outcome_unknown"
    assert not older.service.update_schedule(kept["id"], expected_version=kept["version"], action="reschedule",
                                             due_at=time.time() + 60)
    assert older.state["calls"] == []
