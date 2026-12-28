"""Phase 7 — soul confirm→re-apply endpoint (the operator trigger)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kazma_core.safety.commitment.store import get_commitment
from kazma_core.skills.self_improvement import (
    apply_agent_mutation, mint_soul_commitment,
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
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


@pytest.mark.parametrize("remove", ["turn", "chat", "keep", "legacy", "replace", "absent", "prior", "word", "overlap", "merged_word", "draft_word"])
def test_confirmation_follows_the_turn(client, tmp_path, monkeypatch, remove):
    from kazma_core.memory import forget
    from kazma_core.safety.commitment.store import _connect, list_pending_soul
    from kazma_core.skills import self_improvement as si

    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    old = "Include the date in reports."
    agent = "reports-" + remove
    lesson = "Use headings. " * 42 + "End clearly."
    assert len(lesson) == 600 and si._lesson_fits(lesson)
    earlier = lesson[:-1] + "!" if remove in ("overlap", "merged_word") else old
    if remove in ("replace", "prior", "word", "overlap", "merged_word"):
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
    if remove == "legacy":
        assert forget.keep_turn_out("brief", 9, "private-question", tenant_id="default")
        assert list_pending_soul()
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
    if remove not in ("replace", "absent"):
        assert response.status_code == 409 and response.json()["code"] == "turn_forgotten"
        assert not si._held_lessons(agent, None)
        if remove == "word":
            assert not get_commitment(first).goal_text
    else:
        assert response.is_success and si._held_lessons(agent, None) == [lesson]
        assert si.forget_lessons_from(["brief"], 3, turn_uid="brief-3") == 1
