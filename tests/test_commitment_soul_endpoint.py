"""Phase 7 — soul confirm→re-apply endpoint (the operator trigger)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kazma_core.memory import forget
from kazma_core.safety.commitment.store import _connect, get_commitment, list_pending_soul
from kazma_core.skills import self_improvement as si
from kazma_core.skills.self_improvement import (
    apply_agent_mutation, mint_soul_commitment,
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "ops.db"))
    monkeypatch.setenv("KAZMA_SELF_IMPROVEMENT", "1")
    monkeypatch.setenv("KAZMA_COMMITMENT_SOUL_REQUIRES_CONFIRM", "1")
    from kazma_ui.commitment_api import create_commitment_router

    app = FastAPI()
    app.include_router(create_commitment_router())
    return TestClient(app)


def test_pending_lists_minted_soul(client):
    cid = mint_soul_commitment("learn tool X", agent_id="a1")
    assert cid is not None
    r = client.get("/api/commitment/soul/pending")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    assert body["pending"][0]["commitment_id"] == cid
    assert body["pending"][0]["agent_id"] == "a1"


@pytest.mark.parametrize(("rule", "exception"), [
    ("Keep every report short. ", "Except in the yearly report."),
    ("اختصر كل تقرير. ", "إلا في التقرير السنوي."),
])
def test_the_whole_lesson_is_shown_before_the_yes(client, rule, exception):
    lesson = rule * 30 + exception
    assert mint_soul_commitment(lesson, agent_id="a1")
    assert client.get("/api/commitment/soul/pending").json()["pending"][0]["delta_preview"] == lesson


def test_confirm_flips_and_reapplies(client):
    cid = mint_soul_commitment("learn tool X", agent_id="a1")
    # unconfirmed → held
    assert apply_agent_mutation("a1", "learn tool X", commitment_id=cid) is False
    # confirm via the endpoint → flips + re-applies
    r = client.post(f"/api/commitment/soul/{cid}/confirm")
    assert r.status_code == 200
    body = r.json()
    assert body["confirmed"] is True
    assert body["applied"] is True
    assert get_commitment(cid).status == "committed"
    # no longer pending
    assert client.get("/api/commitment/soul/pending").json()["count"] == 0


def test_reject_aborts(client):
    cid = mint_soul_commitment("bad delta", agent_id="a1")
    r = client.post(f"/api/commitment/soul/{cid}/reject")
    assert r.status_code == 200
    assert r.json()["rejected"] is True
    assert get_commitment(cid).status == "aborted"
    assert client.get("/api/commitment/soul/pending").json()["count"] == 0


def test_confirm_not_found(client):
    # AUD-104: a refusal answers its own status (it was a 200).
    r = client.post("/api/commitment/soul/cmt_nonexistent/confirm")
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"


@pytest.mark.parametrize("word", ["Saffron", "زعفران"])
def test_forget_worker_card(client, monkeypatch, word):
    from kazma_core.spaces import scope
    monkeypatch.setattr(scope, "_enforced", True)
    with scope.bind_scope("alpha", scope.OWNER_ACCOUNT_ID):
        lesson = f"Name {word} first in every report."
        cid = mint_soul_commitment("[SelfImprovement] " + lesson, worker_name="writer")
        key = si._lesson_id("alpha", "worker:writer", "soul", lesson)
        replacement = mint_soul_commitment("List dates first.", worker_name="writer", replaces="[SelfImprovement] " + lesson)
        items = si.lesson_items("alpha")
        assert (result := forget.forget_mentions(word, tenant_id="alpha"))["ok"], result
        assert (key, lesson) in items and get_commitment(replacement).status == "aborted"
        assert client.post(f"/api/commitment/soul/{cid}/confirm").status_code == 409
        assert not (get_commitment(cid).slots or get_commitment(cid).goal_text or si.worker_lessons("writer"))


@pytest.mark.parametrize("remove", "turn chat keep legacy replace two absent prior word overlap merged_word draft_word".split())
def test_confirmation_follows_the_turn(client, remove):
    old, agent = "Include the date in reports.", "reports-" + remove
    lesson = "Use headings. " * 42 + "End clearly."
    assert len(lesson) == 600 and si._lesson_fits(lesson)
    earlier = lesson[:-1] + "!" if remove in ("overlap", "merged_word") else old
    if remove in ("replace", "two", "prior", "word", "overlap", "merged_word"):
        first = mint_soul_commitment(earlier, agent_id=agent, source={"chat": "earlier", "turn": 1})
        assert client.post(f"/api/commitment/soul/{first}/confirm").is_success
        if remove == "word":
            with _connect() as db:
                db.execute("UPDATE commitments SET goal_text=?, slots_json=? WHERE commitment_id=?",
                           (old, '{"agent_id":"reports-word","delta":"Include the date in reports."}', first))
    source = {"chat": "brief", "turn": 3, **({} if remove == "legacy" else {"turn_uid": "brief-3"})}
    assert not apply_agent_mutation(agent, lesson, source=source, replaces=old, question="private-question")
    pending, = list_pending_soul()
    assert "private-question" not in str(pending.slots)
    if remove == "two":
        other = "Write dates with the day first."
        cid = mint_soul_commitment(other, agent_id=agent, replaces=old, source={"chat": "other", "turn": 1})
        assert client.post(f"/api/commitment/soul/{cid}/confirm").is_success
    elif remove == "legacy":
        assert forget.keep_turn_out("brief", 9, "private-question", tenant_id="default") and list_pending_soul()
    elif remove == "keep":
        assert forget.keep_turn_out("brief", 3, "question", tenant_id="default", turn_uid="brief-3")
    elif remove in ("turn", "chat"):
        si.forget_lessons_from(["brief"], 3 if remove == "turn" else None, turn_uid="brief-3")
        assert not list_pending_soul()
    elif remove in ("prior", "overlap"):
        si.forget_lessons_from(["earlier"])
    elif remove.endswith("word"):
        si.forget_lessons([key for key, value in si.lesson_items() if value == (lesson if remove == "draft_word" else earlier)])
    if remove in ("turn", "chat", "prior", "overlap") or remove.endswith("word"):
        assert get_commitment(pending.commitment_id).status == "aborted"
    response = client.post(f"/api/commitment/soul/{pending.commitment_id}/confirm")
    ended = get_commitment(pending.commitment_id)
    assert not ended.slots and not ended.goal_text
    if remove == "two":
        assert response.is_success and si._held_lessons(agent, None) == [other, lesson], response.json()
        assert si.forget_lessons_from(["earlier"]) == 2
    elif remove not in ("replace", "absent"):
        assert response.status_code == 409 and response.json()["code"] == "turn_forgotten" and not si._held_lessons(agent, None)
        if remove == "word":
            assert not get_commitment(first).goal_text
    else:
        assert response.is_success and si._held_lessons(agent, None) == [lesson]
        assert si.forget_lessons_from(["brief"], 3, turn_uid="brief-3") == 1


@pytest.mark.parametrize("changed", [False, True, "gone"])
@pytest.mark.parametrize("text", ["Write dates with the day first.", "اكتب التاريخ مبتدئًا باليوم."])
def test_a_second_chat_that_taught_the_same_keeps_its_lesson(client, text, changed):
    def confirm(cid):
        assert client.post(f"/api/commitment/soul/{cid}/confirm").is_success
    confirm(mint_soul_commitment(text, agent_id="dates", source={"chat": "first", "turn": 1}))
    if changed == "gone":
        si.forget_lessons_from(["first"])
    assert not apply_agent_mutation("dates", text, source={"chat": "second", "turn": 1}, replaces=text)
    if changed == "gone":  # forgotten while the refiner was repeating it
        assert not list_pending_soul() and not si._held_lessons("dates", None)
        return
    card, = list_pending_soul()
    if changed:
        confirm(mint_soul_commitment("Use headings.", agent_id="dates", replaces=text, source={"chat": "third", "turn": 1}))
        confirm(card.commitment_id)
    si.forget_lessons_from(["first"])
    if not changed:
        confirm(card.commitment_id)
    assert text in si._held_lessons("dates", None)
