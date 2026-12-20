"""A draft that fails a check waits for the owner: they decide, not the check.

Live, 19 December 2026: a joke to @KazmaAI got a draft whose "stance" check
failed, and the page offered only Retry. The owner: "there is no any approve
even the draft is solid". Only the safety check, which X's rules need, still
ends a draft.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from kazma_core.x_api import verification
from kazma_core.x_api.governance import REASONS

from tests._x_world import approve, at, poll
from tests.test_x_owner_override import _no_override_left, _turn, as_it_was, auto, x  # noqa: F401 - fixtures


def _failing(monkeypatch, *names: str) -> None:
    async def verify(_draft, _subject, **_kw):
        return tuple(verification.CheckResult(name, "fail" if name in names else "pass", f"The {name} is off.", "Harbor")
                     for name in verification.CHECK_NAMES)

    monkeypatch.setattr(verification, "verify_candidate", verify)


@pytest.mark.parametrize("check", ["stance", "target", "context", "evidence"])
async def test_a_draft_that_fails_a_check_can_be_approved(auto, monkeypatch, check):
    _failing(monkeypatch, check)
    auto.cfg = replace(auto.cfg, mode="draft")
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    rows = await poll(auto)
    row = auto.store.get(ident)
    assert rows[0]["action"] == "awaiting_approval" and auto.posted == [], row.reason
    # It says so before anyone approves, and which check it was and why.
    assert REASONS["check_failed"] in row.reason and f"{check}: The {check} is off." in row.reason
    assert (await approve(auto, ident)).action == "posted"
    assert [post["text"] for post in auto.posted] == [row.draft_text]


@pytest.mark.parametrize("failing", [("safety",), ("safety", "stance")])
async def test_a_draft_that_fails_the_safety_check_cannot(auto, monkeypatch, failing):
    _failing(monkeypatch, *failing)
    auto.cfg = replace(auto.cfg, mode="draft")
    ident = auto.say(at(10), "@KazmaAI please explain Harbor")
    assert (await poll(auto))[0]["action"] == "failed"
    assert "safety: The safety is off." in auto.store.get(ident).reason
    assert (await approve(auto, ident)).action == "skipped" and auto.posted == []


async def test_it_never_goes_out_by_itself(as_it_was, monkeypatch):  # noqa: F811 - the fixture
    """With the owner's override on, a second draft that fails too waits."""
    _failing(monkeypatch, "stance")
    _turn(True)
    ident = as_it_was.say(at(10), "@KazmaAI راح اصلحك يا Harbor .. انت حيل خربان 😂")
    assert (await poll(as_it_was))[0]["action"] == "awaiting_approval"
    row = as_it_was.store.get(ident)
    assert as_it_was.posted == [] and "owner_override" not in row.decision
    assert (await approve(as_it_was, ident)).action == "posted"


def test_the_words_are_in_both_languages():
    said = REASONS["check_failed"]
    assert "approve" in said and any("؀" <= char <= "ۿ" for char in said)
