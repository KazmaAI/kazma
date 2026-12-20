from __future__ import annotations

from kazma_core.x_api.governance import REASONS, explain, hold_together


def test_two_holds_survive_in_both_languages():
    combined = hold_together(REASONS["pause_auto"], REASONS["check_failed"])
    assert REASONS["pause_auto"] in combined and REASONS["check_failed"] in combined
    reasons = explain("awaiting_approval", combined, updated=1, now=2)
    assert [r["code"] for r in reasons] == ["pause_auto", "check_failed"]
    assert all(r["en"] and r["ar"] for r in reasons)


def test_limits_and_age():
    reasons = explain("skipped", "[x.daily] daily auto-reply cap reached (10) · [x.person] already replied", updated=1, now=2)
    assert [r["url"].split("#")[-1] for r in reasons] == ["xr-day", "xr-target"]
    for age, code in ((599, "drafting"), (600, "stale_draft")):
        assert explain("drafting", "", updated=1, now=age+1)[0]["code"] == code
    assert explain("failed", "Old details", updated=1, now=2)[0]["ar"] == "Old details"
