"""Phase 2 — authorize_effect remind-act decisions (Commitment §3.4 / §3.7).

The schedule-path capstone: the gate anchors relative phrases to memory events
and rewrites the tool args to the correct fire_at — so the CoPilot wrong-date
schedule becomes impossible. Clarify cases persist a needs_clarify commitment.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kazma_core.safety.commitment import authorize_effect
from kazma_core.safety.commitment.store import get_commitment

REQUEST_AT = datetime(2026, 8, 11, 10, 0, 0, tzinfo=timezone.utc)
COPILOT = [{"predicate": "copilot_next_reset", "object": "2026-09-01"}]
GROK = [{"predicate": "grok_next_reset", "object": "2026-08-15"}]


@pytest.fixture
def ops_db(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))


def test_copilot_incident_path_rewrites_to_correct_date(ops_db):
    """THE capstone: 'before the copilot reset in 2 days' → args rewritten to
    Sep 1 − 2d = Aug 30, regardless of what the model put in timing. This is
    the schedule half of the incident, now unbreakable."""
    d = authorize_effect(
        "schedule_task",
        {"timing": "2026-08-13T10:00:00+00:00", "prompt": "reset soon"},  # model's WRONG date
        user_text="remind me before the copilot monthly reset in 2 days",
        request_at=REQUEST_AT, memory_beliefs=COPILOT,
        thread_id="t1", turn_id="turn1",
    )
    assert d.decision == "allow"
    assert d.rewritten_args is not None
    assert d.rewritten_args["timing"].startswith("2026-08-30"), (
        "fire_at must be Sep 1 − 2d = Aug 30, not the model's invented Aug 13"
    )
    assert d.rewritten_args["prompt"] == "reset soon"  # non-timing args preserved
    # commitment persisted as ready (caller flips to committed on execution)
    assert d.commitment_id
    c = get_commitment(d.commitment_id)
    assert c is not None and c.status == "ready" and c.act == "remind"
    assert c.slots["fire_at"].startswith("2026-08-30")


def test_ambiguous_nearby_event_clarifies_and_persists(ops_db):
    """'in 2 days' with a nearby memory event (grok, 4d) is ambiguous → clarify,
    and a needs_clarify commitment is persisted (24h TTL)."""
    d = authorize_effect(
        "schedule_task", {"timing": "2d", "prompt": "x"},
        user_text="remind me in 2 days",
        request_at=REQUEST_AT, memory_beliefs=GROK,
        thread_id="t1",
    )
    assert d.decision == "clarify"
    assert d.rewritten_args is None
    assert d.clarify_question
    assert d.commitment_id
    c = get_commitment(d.commitment_id)
    assert c.status == "needs_clarify"
    assert c.expires_at is not None  # TTL set


def test_from_now_with_no_nearby_event_allows_and_rewrites(ops_db):
    """'in 5 days' + copilot (16d away, outside window) → allow, rewrite to
    request_at + 5d."""
    d = authorize_effect(
        "schedule_task", {"timing": "5d"},
        user_text="remind me in 5 days",
        request_at=REQUEST_AT, memory_beliefs=COPILOT,
    )
    assert d.decision == "allow"
    assert d.rewritten_args["timing"].startswith("2026-08-16")  # Aug 11 + 5d


def test_arabic_remind_anchors_to_event(ops_db):
    """AR phrasing resolves identically to EN (Phase 0 corpus parity)."""
    d = authorize_effect(
        "schedule_task", {"timing": "2d"},
        user_text="ذكرني قبل يومين من إعادة تعيين copilot",
        request_at=REQUEST_AT, memory_beliefs=COPILOT,
    )
    assert d.decision == "allow"
    assert d.rewritten_args["timing"].startswith("2026-08-30")


def test_non_remind_act_stays_audit_only(ops_db):
    """Acts without a resolver yet (memory_store → store_fact) remain audit-only
    — no commitment persisted, no rewrite. The memory corruption half is already
    gated at mutate_belief."""
    d = authorize_effect(
        "memory_store", {"text": "remember x"},
        user_text="remember that I like tea",
        request_at=REQUEST_AT, memory_beliefs=COPILOT,
    )
    assert d.decision == "allow"
    assert d.rewritten_args is None
    assert d.commitment_id is None  # audit-only, nothing persisted


def test_remind_without_resolution_inputs_is_audit_only(ops_db):
    """Phase 1 callers (no user_text/memory) get audit-only even for remind —
    this is the LocalToolRegistry.execute choke's behavior."""
    d = authorize_effect("schedule_task", {"timing": "2d"})
    assert d.decision == "allow"
    assert d.rewritten_args is None
    assert d.commitment_id is None


@pytest.mark.parametrize("text", [
    "remind me 2 days before the copilot reset",
    "ذكرني قبل يومين من إعادة تعيين copilot",
])
@pytest.mark.parametrize("timing", ["in 45 days", "2026-09-01T00:00:00+00:00"])
def test_timing_cannot_replace_conflicting_event_dates(ops_db, text, timing):
    beliefs = [*COPILOT, dict(COPILOT[0], object="2026-09-10")]
    decision = authorize_effect(
        "schedule_task", {"timing": timing}, user_text=text,
        request_at=REQUEST_AT, memory_beliefs=beliefs,
    )
    assert decision.decision == "deny"
    assert "conflicting dates" in decision.reason
    assert decision.rewritten_args is None
    draft = get_commitment(decision.commitment_id)
    assert draft.conflicts == [{
        "predicate": "copilot_next_reset",
        "implied_date": "2026-09-01",
        "stored_date": "2026-09-10",
    }]


@pytest.mark.parametrize("mode", ["balanced", "strict"])
@pytest.mark.parametrize("text", [
    "Remind me tomorrow to reserve a table for Friday at 8",
    "ذكرني باجر أحجز طاولة حق الجمعة الساعة ٨",
])
def test_two_readings_ask_before_rewriting(ops_db, monkeypatch, text, mode):
    from zoneinfo import ZoneInfo

    from kazma_core.safety.commitment import authorize

    monkeypatch.setattr(authorize, "_operator_zone", lambda: ZoneInfo("Asia/Kuwait"))
    for proposed, times in [("07:00", ["07:00", "08:00"]), ("13:00", ["08:00", "13:00"])]:
        d = authorize_effect("schedule_task", {"timing": "2026-08-12T" + proposed},
                             user_text=text, request_at=REQUEST_AT, cfg={"mode": mode},
                             memory_beliefs=[dict(COPILOT[0], object="2027-01-01")])
        assert d.decision == "clarify", d.reason
        assert d.question_kind == "remind_when" and d.rewritten_args is None and all(t in d.reason for t in times)
        assert get_commitment(d.commitment_id).status == "needs_clarify"
        a, b, cancel = d.options
        assert [o["label"] for o in (a, b)] == [f"2026-08-12 {t} Asia/Kuwait" for t in times]
        assert [o["slots_patch"] for o in (a, b)] == [{"timing": f"2026-08-12T{t}:00+03:00"} for t in times]
        assert cancel["id"] == "cancel" and cancel["slots_patch"] is None


def test_time_choice_only_for_a_real_replacement(ops_db, monkeypatch):
    from kazma_core.safety.commitment import authorize

    monkeypatch.setattr(authorize, "_operator_zone", lambda: timezone.utc)

    def decide(timing, text="Remind me tomorrow at 9 to call Sara", mode="balanced", beliefs=COPILOT):
        return authorize_effect("schedule_task", {"timing": timing}, user_text=text,
                                request_at=REQUEST_AT, memory_beliefs=beliefs, cfg={"mode": mode})

    for t in ("09:00", "09:02", "08:58"):
        d = decide("2026-08-12T" + t)
        assert d.decision == "allow" and d.rewritten_args["timing"].startswith("2026-08-12T09:00")
    assert decide("2026-08-12T09:02:01Z").decision == "clarify"
    assert decide("2026-08-12T08:57:59Z").decision == "clarify"
    assert decide("2026-08-12T12:00", "yes").decision == "deny"
    assert decide("2026-08-10T09:00").rewritten_args["timing"].startswith("2026-08-12T09:00")
    for d in (decide("2h"), decide("every mon at 09:00", "Remind me every Monday at 9"),
              decide("2026-08-12T12:00", mode="yolo")):
        assert d.decision == "allow" and not d.rewritten_args
    assert decide("2026-08-12T12:00", mode="autonomous").rewritten_args["timing"].startswith("2026-08-12T09:00")
    assert decide("2026-08-12T12:00", beliefs=[]).rewritten_args["timing"].startswith("2026-08-12T12:00")


@pytest.mark.parametrize("text, kept, asked", [
    ("Remind me tomorrow to call the bank", ["12T07:00", "12T21:30"], ["13T09:00"]),
    ("Remind me in two days to call the bank", ["13T09:00"], ["12T09:00"]),
    ("Remind me tomorrow morning to pay the rent", ["12T08:00"], ["12T20:00", "13T08:00"]),
    ("Remind me in 24 hours to call the bank", ["12T11:00"], ["12T09:00"]),
    ("ذكرني باجر أكلم البنك", ["12T07:00", "12T21:30"], ["13T09:00"]),
    ("ذكرني باجر الصبح أدفع الإيجار", ["12T08:00"], ["12T20:00", "13T08:00"]),
    ("ذكرني بعد 24 ساعة أكلم البنك", ["12T11:00"], ["12T09:00"]),
])
def test_a_day_without_an_hour_takes_the_proposed_hour(ops_db, monkeypatch, text, kept, asked):
    """Who says "tomorrow" names no hour, so an hour of that day is no second reading."""
    from zoneinfo import ZoneInfo

    from kazma_core.safety.commitment import authorize

    monkeypatch.setattr(authorize, "_operator_zone", lambda: ZoneInfo("Asia/Kuwait"))
    for mode in ("balanced", "strict"):
        for at in kept + asked:
            d = authorize_effect("schedule_task", {"timing": f"2026-08-{at}"}, user_text=text,
                                 request_at=REQUEST_AT.replace(hour=8), cfg={"mode": mode},
                                 memory_beliefs=[dict(COPILOT[0], object="2027-01-01")])
            if at in asked:
                assert d.decision == "clarify", (mode, at, d.reason)
            else:
                assert d.decision == "allow" and d.rewritten_args["timing"] == f"2026-08-{at}:00+03:00", (mode, at)


def test_half_hours_are_read_and_never_asked():
    from kazma_core.safety.commitment.relative_time import _clock_in_text

    for said, clock in {"الساعة ٩ ونص الصبح": (9, 30), "الساعة ٨ والنصف مساء": (20, 30), "الساعة ٩ إلا ربع": (8, 45), "at 9.30am": (9, 30)}.items():
        assert _clock_in_text("ذكرني باجر " + said) == clock


@pytest.mark.parametrize("text", [
    "باجر عقب الدوام ذكرني أأكد الموعد بعد يومين",
    "باجر بعد الدوام ذكرني أأكد الموعد بعد يومين",
    "Tomorrow after work remind me to confirm the appointment in two days",
])
def test_after_work_keeps_tomorrow(text):
    from kazma_core.safety.commitment.relative_time import resolve_remind

    assert resolve_remind(text, request_at=REQUEST_AT).fire_at == REQUEST_AT.replace(day=12)
