"""Phase 2 — authorize_effect remind-act decisions (Commitment §3.4 / §3.7).

The schedule-path capstone: the gate anchors relative phrases to memory events
and rewrites the tool args to the correct fire_at — so the CoPilot wrong-date
schedule becomes impossible. Clarify cases persist a needs_clarify commitment.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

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


# Local day offset and clock from Tuesday 29 December, with an unrelated dated fact.
# The first fifteen pairs carry another time, day or a negative in the errand.
NAMED = """
0 15:00|Remind me at 3 to check the 5 pm booking|ذكرني الساعة ٣ أتأكد من حجز الساعة ٥ العصر
2 14:00|Remind me Thursday to get Friday tickets at 8|ذكرني الخميس أحجز تذاكر الجمعة الساعة ٨
0 16:00|Remind me at 4pm to cancel Friday's class|ذكريني الساعة ٤ العصر ألغي درس الجمعة
0 19:00|At 7 pm remind me to ask about the 8 pm show|الساعة ٧ المسا ذكرني أسأل عن عرض الساعة ٨
0 13:00|Remind me after lunch to move my 3pm call|ذكرني بعد الغدا أغير مكالمة الساعة ٣
0 21:00|Remind me tonight at 9 not to lock the gate|ذكرني الليلة الساعة ٩ ما أسكر الباب
3 15:00|Remind me Friday at 3 pm to pack for Sunday|ذكرني يوم الجمعة الساعة ٣ العصر أجهز حق الأحد
0 18:30|At half past six remind me to confirm the 9pm train|٦ ونص المغرب ذكريني أتأكد من قطار الساعة ٩
6 09:00|Remind me next Monday at 9 am to cancel Tuesday's pickup|ذكرني الاثنين الجاي الساعة ٩ الصبح ألغي مشوار الثلاثاء
0 22:00|Remind me at the end of the day not to mute my phone|ذكرني آخر اليوم لا أحط التلفون صامت
0 17:30|Remind me at 17:30 to call about the morning shift|ذكرني الساعة ١٧:٣٠ أسأل عن شفت الصبح
0 12:00|At noon remind me to buy food for Saturday|الظهر ذكرني أشتري أكل حق السبت
0 20:00|Remind me at 8pm to pay for the 11 pm ferry|ذكرني الساعة ٨ مساء أدفع للعبارة الساعة ١١
7 10:00|Remind me January 5 at 10 am to reserve a room for January 8|ذكرني يوم ٥ يناير الساعة ١٠ صباحاً أحجز غرفة ليوم ٨ يناير
0 14:00|Remind me this afternoon not to unplug the router|ذكرني العصر لا أفصل الراوتر
0 17:00|Remind me at 5pm to send the photos|ذكرني الساعة ٥ العصر أرسل الصور
0 20:00|Tonight at 8 remind me to water the herbs|الليلة الساعة ٨ ذكرني أسقي الزرع
0 16:00|I need a reminder at 4 pm today to see Rami|أبي تذكير اليوم الساعة ٤ العصر أشوف رامي
3 15:00|Remind me on Friday at 3pm to take the bins out|ذكّرني يوم الجُمُعة السّاعة ٣ العصر أطلع الزبالة
6 09:00|Next Monday at 9am remind me to pay the fee|يوم الإثنين الساعة ٩ الصبح ذكرني أدفع الرسوم
7 10:00|Remind me on January 5 at 10am to get stamps|ذكرني في ٥ يناير الساعة ١٠ صباحًا أشتري طوابع
1 19:00|Remind me tomorrow evening to fold laundry|ذكريني باچر المسا أطوي الملابس
1 08:00|Remind me tomorrow morning to feed the birds|ذكرني غداً صباحاً أطعم الطيور
0 20:00|Set a reminder for 8pm to walk|حط لي تذكير الساعة ٨ مساءً أمشي
0 21:00|Remind me tonight at 9 to read|ذكرني الليلة الساعة ٩ أقرأ
0 14:00|Remind me after lunch to reply to Mariam|ذكرني بعد الغداء أرد على مريم
0 15:30|Remind me this afternoon to collect the package|ذكريني العصر آخذ الطرد
0 18:00|This evening remind me to call the office|المغرب ذكرني أكلم المكتب
0 20:30|Remind me tonight to print the form|ذكرني العشا أطبع الورقة
0 22:30|Remind me at night to charge my phone|ذكرني بالليل أشحن تلفوني
0 21:30|Remind me at the end of the day to check my mail|ذكرني آخر اليوم أشيك على البريد
0 12:00|Remind me at noon to buy bread|ذكّرني الظهر أشتري خبز
0 17:30|Remind me 17:30 to sign out|ذكرني ١٧:٣٠ أسجل خروج
0 18:30|Remind me at half past six to ring Fahad|ذكّرني ٦ ونص المغرب أدق على فهد
0 18:30|At 6:30 p.m. remind me to tidy up|الساعة ٦:٣٠ مساءً ذكريني أرتب
0 17:00|Remind me at 5 to take a break|ذكرني الساعة ٥ أرتاح
0 16:30|Remind me today to stop by the bank|ذكرني اليوم أمر على البنك
1 07:30|Remind me tomorrow at 7:30am to swim|ذكرني بكرة الساعة ٧:٣٠ الصبح أسبح
1 21:00|Remind me tomorrow night at 9 to switch off the lights|ذكرني باجر بالليل الساعة ٩ أطفي الليتات
2 14:00|Remind me the day after tomorrow at 2pm to get gas|ذكرني بعد غد الساعة ٢ الظهر أعبي بنزين
2 08:00|Day after tomorrow at 8am remind me to exercise|عقب باچر الساعة ٨ الصبح ذكرني أتمرن
4 18:00|Remind me Saturday evening to send the quote|ذكرني السبت المسا أرسل السعر
5 13:00|Remind me on Sunday after lunch to check the garage|ذكرني الأحد بعد الغدا أشيك على الكراج
1 15:00|Remind me Wednesday afternoon to shop|ذكرني الأربعاء العصر أتسوق
7 08:00|Remind me next Tuesday at 8 am to take the bus|ذكرني الثلاثاء القادم الساعة ٨ صباحاً أركب الباص
2 16:00|Remind me on the 31st at 4 pm to close the books|ذكرني يوم ٣١ الساعة ٤ العصر أقفل الحسابات
3 19:00|Set a reminder on the 1st at 7pm to visit grandma|ذكرني يوم ١ الساعة ٧ مساء أزور جدتي
8 09:00|Remind me on 6 January at 9am to buy shoes|ذكرني ٦ يناير الساعة ٩ الصبح أشتري حذاء
9 20:00|Remind me on the 7th of January at 8pm to make dinner|ذكرني ٧ من يناير الساعة ٨ بالليل أسوي العشا
10 14:00|Remind me Jan 8 at 2pm to collect the keys|ذكرني يوم ٨ يناير الساعة ٢ الظهر أستلم المفاتيح
"""
# No basis for the proposed instant, even when the clock matches.
GUARDED = """
yes please|نعم لو سمحت
ok do it|تمام سويها
sure go ahead|إي تفضل
please do|نعم سوّها
confirmed|موافق
remind me about the copilot reset|ذكرني بتجديد copilot
remind me at 5pm about copilot quota|ذكرني الساعة ٥ العصر عن حصة copilot
at 5 remind me to check copilot|الساعة ٥ ذكرني أشيك على copilot
remind me today about copilot renewal|ذكرني اليوم عن تجديد copilot
remind me tomorrow about copilot|ذكرني باجر عن copilot
"""


def test_named_reminder_times(monkeypatch):
    from collections import Counter
    from zoneinfo import ZoneInfo

    from kazma_core.safety.commitment import authorize, resolve_remind, store

    zone = ZoneInfo("Asia/Kuwait")
    monkeypatch.setattr(authorize, "_operator_zone", lambda: zone)
    monkeypatch.setattr(store, "create_commitment", lambda *a, **kw: "test")
    now = datetime(2026, 12, 29, 10, tzinfo=zone)
    memory = [{"predicate": "passport_expires", "object": "2027-02-20"},
              {"predicate": "copilot_next_reset", "object": "2027-03-01"}]
    plain, controls = NAMED.strip().splitlines(), GUARDED.strip().splitlines()
    assert (len(plain), len(controls)) == (50, 10)
    failures = []
    for hours in (0, 24, 12):
        for guarded, rows in ((False, plain), (True, controls)):
            counts = Counter()
            for row in rows:
                when, *pair = (("0 17:00|" if guarded else "") + row).split("|")
                day, clock = when.split()
                hour, minute = map(int, clock.split(":"))
                due = now.replace(hour=hour, minute=minute) + timedelta(days=int(day))
                assert len(pair) == 2
                for text in pair:
                    sent = due + timedelta(hours=hours)
                    result = authorize_effect("schedule_task", {"timing": sent.isoformat()}, user_text=text,
                                              request_at=now.astimezone(timezone.utc), memory_beliefs=memory,
                                              cfg={"mode": "balanced"})
                    outcome = result.decision
                    booked = None
                    if outcome == "allow":
                        booked = datetime.fromisoformat(result.rewritten_args["timing"])
                        outcome = "right" if not guarded and booked == due else "wrong"
                    counts[outcome] += 1
                    if hours and not guarded:
                        # A mismatch takes the old chat path, including any rewrite.
                        old = resolve_remind(text, request_at=now, memory_beliefs=memory, zone=zone)
                        assert result.reason != "absolute timing (user_asserted)", text
                        assert booked == old.fire_at or result.decision == "clarify" and len(result.options) == 3, text
                    elif guarded:
                        assert outcome == ("clarify" if row == controls[-1] else "deny"), text
                    elif outcome != "right" or result.reason != "absolute timing (user_asserted)":
                        failures.append(text)
            print(hours, guarded, counts)
    assert not failures, failures


def test_only_the_reminders_own_time_counts(monkeypatch):
    from zoneinfo import ZoneInfo

    from kazma_core.safety.commitment import authorize, store
    from kazma_core.safety.commitment.relative_time import validate_timing_against_memory
    from kazma_core.safety.prompt_fence import format_untrusted_block

    zone = ZoneInfo("Asia/Kuwait")
    monkeypatch.setattr(authorize, "_operator_zone", lambda: zone)
    monkeypatch.setattr(store, "create_commitment", lambda *a, **kw: "test")
    now = datetime(2026, 12, 29, 10, tzinfo=timezone.utc)  # 13:00 local
    for text, good, bad in (
        ("remind me at 5pm to leave", "29T17:00", "29T17:01"),
        ("remind me tonight at 8 to take out the trash", "29T20:00", "30T08:00"),
        ("I need a reminder at 4 pm today to call John", "29T16:00", "30T16:00"),
        ("remind me on Friday at 3pm to call mom", "01T15:00", "08T15:00"),
        ("remind me next Monday at 9am to send the report", "04T09:00", "04T21:00"),
        ("remind me on January 5 at 10am to renew the car insurance", "05T10:00", "06T10:00"),
        ("remind me tomorrow evening to pack", "30T19:00", "30T10:00"),
        ("remind me tomorrow morning to pay the rent", "30T08:00", "30T13:00"),
        ("ذكرني الساعة ٨ مساء أطلع الزبالة", "29T20:00", "29T21:00"),
        ("ذكرني يوم الجمعة الساعة ٣ العصر أكلم أمي", "01T15:00", "01T03:00"),
        ("ذكرني الليلة الساعة ٩ آخذ الدوا", "29T21:00", "30T21:00"),
        ("ذكرني يوم الاثنين الساعة ٩ الصبح أرسل التقرير", "04T09:00", "04T21:00"),
        ("ذكرني بعد الغدا أكلم دانة", "29T14:00", "29T20:00"),
        ("ذكرني العصر أكلم دانة", "29T16:00", "29T19:00"),
        ("remind me at 3 to call Sara about the 5 pm meeting", "29T15:00", "29T17:00"),
        ("remind me on Thursday to book a table for Friday at 8", "31T11:00", "01T20:00"),
        ("ذكرني الخميس أحجز حق الجمعة الساعة ٨", "31T11:00", "01T20:00"),
        ("remind me tomorrow at 5", "30T05:00", "30T06:00"),
        ("ذكرني باچر الساعة ٥", "30T17:00", "30T17:30"),
        ("ذكرني بالجمعة ٦ ونص المغرب", "01T18:30", "01T18:00"),
        ("remind me Friday at half past six", "01T06:30", "01T06:00"),
        ("remind me at 5", "29T17:00", "29T05:00"),
        ("remind me on the 5th", "05T01:00", "06T01:00"),
        ("remind me Friday at noon", "01T12:00", "01T17:00"),
        ("ذكرني الجمعة الساعة الثامنة مساءً", "01T20:00", "01T08:00"),
        ("ذكرني الجمعة الساعة ٨ ص", "01T08:00", "01T20:00"),
        ("remind me this evening", "29T19:00", "29T14:00"),
        ("remind me on Friday 9am: call the bank", "01T09:00", "01T11:00"),
        ("ذكرني الجمعة الساعة ٩ الصبح: أكلم البنك", "01T09:00", "01T11:00"),
        ("Reminder: this Friday around 3pm", "01T15:00", "01T05:00"), ("Before I forget, remind me on Friday not to park here", "01T10:00", "02T10:00"),
        ("remind me on the 1st of the month at 9am", "01T09:00", "01T10:00"),
        *((text + " الجمعة الجاية العصر", "01T15:00", "01T05:00") for text in ("لا تنسى تذكرني", "قبل لا أنسى ذكرني", "لا تخليني أنسى، ذكرني")),
        ("ذكرني يوم الجمعة: على الساعة ٤ إلا ربع العصر كل شي جاهز", "01T15:45", "01T16:00"),
        ("yes, the 8th of January at 09:00", "08T09:00", "08T21:00"), ("don't forget to remind me on Tuesday at 9am", "05T09:00", "12T09:00"),  # Tuesday's nine has passed.
        ("remind me on Friday to call Ali at 4pm", "01T16:00", "01T10:00"),
    ):
        for stamp, expected in ((good, "user_asserted"), (bad, "conflict")):
            timing = ("2026-12-" if stamp[:2] >= "29" else "2027-01-") + stamp
            args = dict(user_text=text, request_at=now, memory_beliefs=COPILOT)
            assert validate_timing_against_memory(timing, zone=zone, **args)[0] == expected, (text, timing)
            result = authorize_effect("schedule_task", {"timing": timing}, **args, cfg={"mode": "balanced"})
            if stamp == good:
                assert result.decision == "allow" and result.rewritten_args["timing"] == timing + ":00+03:00"
            else:
                assert result.decision == "deny" and "conflicts with memory" in result.reason, text
    for text in ("remind me to check the 5 pm meeting", "ذكرني أراجع موعد الساعة ٥", "not at 5pm", "مو الساعة ٥",
                 "my flight is at 5pm, remind me to pack", "ذكرني إن الطيارة الساعة ٥ العصر", "yes", "تمام"):
        assert validate_timing_against_memory("2026-12-29T17:00", COPILOT, user_text=text,
                                              request_at=now, zone=zone)[0] == "conflict", text
    sent_on = format_untrusted_block("Remind me on Friday at 3pm to pay", source="forwarded_message")
    for text in (sent_on, "yes\n" + sent_on, "don't remind me on Friday at 3pm", "لا تذكرني الجمعة الساعة ٣ العصر", "Friday at 3pm Ali visits, remind me to bake",
                 *("remind me on " + when for when in (
                     "Friday or Saturday", "Friday and Saturday", "Friday next month", "Friday after next", "Friday week", "Friday until 3",
                     "Friday between 3 and 5", "Friday from 3 to 5", "Friday before 3pm", "Friday not at 3pm", "Friday at three past five",
                     "Friday at three thirty", "Friday 3 things", "January 1 2028", "the 1st of March", "the 1st of every month", "Friday in two weeks", "Friday 1530")),
                 *("ذكرني الجمعة " + when for when in (
                     "أو السبت", "كل شهر", "اللي بعدها", "بين ٣ و٥", "من ٣ إلى ٥", "قبل الساعة ٣", "بعد الساعة ٣", "عقب العصر", "مو الساعة ٣",
                     "الأسبوع الجاي", "الساعة ٣ وعشر", "الساعة ٣ إلا خمس", "نص الليل", "أكلم علي الساعة ٤ العصر"))):
        assert validate_timing_against_memory("2027-01-01T15:00", COPILOT, user_text=text,
                                              request_at=now, zone=zone)[0] == "conflict", text
    for text, stamp in (("at 1am", "2026-12-29T22:00Z"), *((when, "2027-01-05T09:00") for when in ("remind me on the 5th of next month at 9am", "ذكرني يوم ٥ من الشهر الساعة ٩ الصبح", "ذكرني يوم ٥ الشهر الجاي الساعة ٩ الصبح"))):
        assert validate_timing_against_memory(stamp, COPILOT, user_text=text, request_at=now.replace(hour=21), zone=zone)[0] == "user_asserted", text
    # Words that give a time by themselves keep it: "at 9" isn't 21:00.
    for text in ("remind me tomorrow at 9 to call Sara", "ذكرني باجر الساعة ٩ أكلم سارة", "remind me tomorrow to book a table for Friday at 8", "remind me on the 30th of next month"):
        result = authorize_effect("schedule_task", {"timing": "2026-12-30T21:00"}, user_text=text, request_at=now,
                                  memory_beliefs=COPILOT, cfg={"mode": "balanced"})
        assert "2026-12-30T21:00" not in str(result.rewritten_args), text
    for mode in ("autonomous", "strict"):
        assert authorize_effect("schedule_task", {"timing": "2026-12-29T17:00"}, user_text="remind me at 5pm",
                                request_at=now, memory_beliefs=COPILOT, cfg={"mode": mode}).decision == "deny"


def test_named_time_on_reminder_edit(monkeypatch):
    from kazma_core.safety.commitment import authorize, constraints

    monkeypatch.setattr(authorize, "_operator_zone", lambda: timezone.utc)
    monkeypatch.setattr(constraints, "cron_pending_jobs", lambda **kw: [{"job_id": "mine"}])
    for text in ("at 5pm", "الساعة ٥ العصر"):
        for mode, hour, expected in (("balanced", 17, "allow"), ("balanced", 18, "deny"), ("autonomous", 17, "deny")):
            result = authorize_effect("edit_scheduled", {"job_id": "mine", "timing": f"2026-08-11T{hour}:00"},
                                      user_text=text, request_at=REQUEST_AT, thread_id="t", memory_beliefs=COPILOT,
                                      cfg={"mode": mode})
            assert result.decision == expected, (text, mode, hour, result.reason)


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
    assert decide("2026-08-12T09:02:01Z").decision == decide("2026-08-12T08:57:59Z").decision == "clarify"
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
