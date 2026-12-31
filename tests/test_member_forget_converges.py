"""The S2-12 review, finding 4: a member's forget (N36) is never left
unfinished.

* The forget of a leaving or removed member's entry is journaled BEFORE the
  membership changes, so a stop or a failure after the change leaves an
  entry the forget convergence applies.
* The convergence pass also forgets any ``member_*`` entry whose account is
  no longer a member of that space: a forget that was never journaled (an
  older build), and a deleted account.
* A refused change journals nothing. Only a completed departure reaches
  a returning member's old facts.
* The removed member's notice says their facts were forgotten only once
  they were.

Controls: the flow of before (no journal before the change, no sweep of
departed entries) leaves the facts for good.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

import pytest
from kazma_core.config_store import get_config_store
from kazma_core.memory import forget, forget_journal
from kazma_core.spaces import identity, people
from kazma_core.spaces.scope import OWNER_ACCOUNT_ID

from tests.test_memory_speakers import OMAR, SARA, TEAM, _current, _say, team  # noqa: F401
from tests.test_space_membership import _both_said_where_they_live, _entry_facts, _members


def _broken(*_a: Any, **_k: Any) -> dict[str, Any]:
    raise sqlite3.OperationalError("database is locked")


def _converge(team) -> None:  # noqa: F811 -- the fixture
    forget.converge(team.db)
    team.db.commit()


def _snapshot(db):
    return [dict(row) for row in db.execute("SELECT * FROM beliefs WHERE tenant_id = ? AND subject = ?",
                                            (TEAM, f"member_{SARA}"))]


def _restore(db, rows):
    # Overlay just the old facts so the new generation is present at replay too.
    with db:
        for row in rows:
            db.execute(f"INSERT OR REPLACE INTO beliefs ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                       tuple(row.values()))
        db.execute("DELETE FROM memory_forget_applied")


def test_return_after_restore(team, monkeypatch):  # noqa: F811
    _both_said_where_they_live(team)
    _say(SARA, "home", "I live in Muscat.", space="sara-own")
    old = _snapshot(team.db)
    assert len(old) == 1
    assert people.leave_space(TEAM, by=SARA)["facts"] == 1
    people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    _say(SARA, "returned", "أنا ساكنة في الكويت", at=time.time())
    new = _snapshot(team.db)
    assert len(new) == 1 and new[0]["object"] == "الكويت"
    _restore(team.db, old)
    mirrored = []
    monkeypatch.setattr("kazma_core.memory.state_backend.remirror_belief_by_id",
                        lambda conn, bid: mirrored.append(bid))
    result = forget_journal.apply_pending(team.db)
    assert _snapshot(team.db) == new, result
    assert result["applied"] == 1 and not result["pending"]
    assert mirrored == [old[0]["id"]]
    assert _current(team.db, "lives_in", space="sara-own") == {"user": "Muscat"}
    assert _entry_facts(team.db, OMAR) == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_two_departures(team, monkeypatch, reverse):  # noqa: F811
    _both_said_where_they_live(team)
    old = _snapshot(team.db)
    people.leave_space(TEAM, by=SARA)
    people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    _say(SARA, "second", "I live in Dubai.", at=time.time())
    old.extend(_snapshot(team.db))
    assert len(old) == 2
    people.remove_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    _say(SARA, "third", "I live in Muscat.", at=time.time())
    new = _snapshot(team.db)
    assert len(new) == 1
    _restore(team.db, old)
    entries = forget_journal.pending(team.db)
    assert len(entries) == 2
    assert all(json.loads(e.detail)["committed_at"] >= e.at for e in entries)
    if reverse:
        monkeypatch.setattr(forget_journal, "pending", lambda conn: entries[::-1])
    assert forget_journal.apply_pending(team.db)["applied"] == 2
    assert _snapshot(team.db) == new
    cutoffs = [forget_journal.departure_cutoffs(e, identity.read_registry()) for e in (entries, entries[::-1])]
    last = max(json.loads(e.detail)["committed_at"] for e in entries)
    assert cutoffs == [{(TEAM, f"member_{SARA}"): last}] * 2, "the last departure counts, whatever the journal's order"


def test_a_return_during_the_leave_keeps_the_new_fact(team, monkeypatch):  # noqa: F811
    _both_said_where_they_live(team)
    confirm = forget_journal.confirm_departure

    def back_at_once(*args):
        confirm(*args)
        people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
        _say(SARA, "again", "I live in Dubai.", at=time.time())

    monkeypatch.setattr(forget_journal, "confirm_departure", back_at_once)
    people.leave_space(TEAM, by=SARA)
    assert [r["object"] for r in _snapshot(team.db)] == ["Dubai"]


def test_crash_after_publication(team, monkeypatch):  # noqa: F811
    _both_said_where_they_live(team)
    publish = people._changed

    def crash(change):
        publish(change)
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(people, "_changed", crash)
        with pytest.raises(SystemExit):
            people.leave_space(TEAM, by=SARA)
    assert SARA not in _members()
    assert "committed_at" not in json.loads(forget_journal.pending(team.db)[0].detail)
    people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    _say(SARA, "again", "I live in Riyadh.", at=time.time())
    with team.db:
        team.db.execute("INSERT INTO entities (id, tenant_id, type, name) VALUES (?, ?, 'person', 'Sara')",
                        (f"member_{SARA}", TEAM))
    assert forget_journal.apply_pending(team.db)["applied"] == 1
    assert team.db.execute("SELECT 1 FROM entities WHERE id = ?", (f"member_{SARA}",)).fetchone()
    assert [r["object"] for r in _snapshot(team.db)] == ["Riyadh"]
    assert json.loads(forget_journal.entries_of("entry")[0].detail)["committed_at"]


def test_sweep_after_return(team):  # noqa: F811
    _both_said_where_they_live(team)
    old = _snapshot(team.db)
    people.remove_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    _say(SARA, "again", "I live in Riyadh.", at=time.time())
    new = _snapshot(team.db)
    assert len(new) == 1
    _restore(team.db, old)
    with team.db:
        for row in old + new:
            team.db.execute("INSERT INTO beliefs_archive VALUES (?, ?, ?, ?)",
                            (row["id"], TEAM, json.dumps(row, default=str), row["ingested_at"]))
        forget_journal.mark_applied(team.db, forget_journal.pending(team.db)[0].seq)
    assert not forget_journal.pending(team.db)
    assert forget._forget_departed_entries(team.db) == {"forgotten": 1}
    assert _snapshot(team.db) == new
    archived = dict(team.db.execute("SELECT id, original_belief_json FROM beliefs_archive"))
    assert json.loads(archived[old[0]["id"]]) == {}
    assert json.loads(archived[new[0]["id"]])["object"] == "Riyadh"
    assert forget._forget_departed_entries(team.db) == {"forgotten": 0}
    with team.db:
        team.db.execute("UPDATE beliefs_archive SET original_belief_json = ? WHERE id = ?",
                        (json.dumps(old[0], default=str), old[0]["id"]))
    assert forget._forget_departed_entries(team.db) == {"forgotten": 1}, "found in the archive alone"


def test_an_old_turn_read_after_the_return_teaches_nothing(team):  # noqa: F811
    said = time.time()
    people.leave_space(TEAM, by=SARA)
    people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    for at, facts in ((said, 0), (time.time(), 1)):
        _say(SARA, f"turn-{facts}", "I live in Kuwait City.", at=at)
        assert _entry_facts(team.db, SARA) == facts


def test_the_receipt_counts_with_an_older_identity_store(team):  # noqa: F811
    _both_said_where_they_live(team)
    old, registry = _snapshot(team.db), get_config_store().get(identity.REGISTRY_KEY)
    people.leave_space(TEAM, by=SARA)
    get_config_store().set(identity.REGISTRY_KEY, registry)
    _restore(team.db, old)
    assert SARA in _members() and forget_journal.apply_pending(team.db)["applied"] == 1
    assert _entry_facts(team.db, SARA) == 0


def test_an_abandoned_departure_owes_no_forget(team, monkeypatch):  # noqa: F811
    with monkeypatch.context() as patch, pytest.raises((people.PeopleRefused, sqlite3.Error)):
        patch.setattr(people, "_changed", _broken)
        people.remove_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    people.remove_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
    _converge(team)
    assert forget_journal.health()["pending"] == 0 and people.notices_for(SARA)[-1]["forgotten"]


def test_unproven_and_legacy_entries(team):  # noqa: F811
    _both_said_where_they_live(team)
    people.leave_space(TEAM, by=OMAR)
    receipt = forget_journal.entries_of("entry")[0].detail
    for space, detail in ((TEAM, ""), (TEAM, receipt), ("sara-own", receipt)):
        forget_journal.append("entry", tenant_id=space, session_key=f"member_{SARA}", detail=detail)
    replay = forget_journal.apply_pending(team.db)
    assert replay == {"applied": 0, "pending": 0, "failed": [], "skipped": 3}, "a restore is not held up"
    assert forget._forget_departed_entries(team.db)["forgotten"] == 0
    assert _entry_facts(team.db, SARA) == 1
    identity.remove_member(TEAM, SARA)
    assert forget_journal.apply_pending(team.db)["applied"] == 1  # legacy, now absent
    assert _entry_facts(team.db, SARA) == 0


def test_delete_receipts_only_for_shared_spaces(team):  # noqa: F811
    _both_said_where_they_live(team)
    _say(SARA, "home", "I live in Muscat.", space="sara-own")
    identity.create_space("Other", created_by=OWNER_ACCOUNT_ID, space_id="other")
    identity.add_member("other", SARA)
    old = _snapshot(team.db)
    people.delete_person(SARA, by=OWNER_ACCOUNT_ID)
    _restore(team.db, old)
    entries = forget_journal.pending(team.db)
    assert {e.tenant_id for e in entries} == {TEAM, "other"}
    assert all(json.loads(e.detail)["committed_at"] for e in entries)
    assert people.broken_at() is None
    assert forget_journal.apply_pending(team.db)["applied"] == 2
    assert _entry_facts(team.db, SARA) == 0
    assert _current(team.db, "lives_in", space="sara-own") == {"user": "Muscat"}


@pytest.mark.parametrize("sweep", [False, True])
def test_rejoin_during_cleanup(team, monkeypatch, sweep):  # noqa: F811
    _both_said_where_they_live(team)
    identity.remove_member(TEAM, SARA)
    cleanup = forget.forget_entry

    def after_check(*args, **kwargs):
        people.add_member(TEAM, SARA, by=OWNER_ACCOUNT_ID)
        _say(SARA, "during", "I live in Dubai.", at=1_780_001_000.)
        return cleanup(*args, **kwargs)

    monkeypatch.setattr(forget, "forget_entry", after_check)
    if sweep:
        assert forget._forget_departed_entries(team.db)["forgotten"] == 1
    else:
        forget_journal.append("entry", tenant_id=TEAM, session_key=f"member_{SARA}")
        assert forget_journal.apply_pending(team.db)["applied"] == 1
    assert [r["object"] for r in _snapshot(team.db)] == ["Dubai"]


def test_a_forget_that_failed_after_the_change_is_finished_by_convergence(team, monkeypatch) -> None:  # noqa: F811 -- the fixture
    _both_said_where_they_live(team)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(forget, "forget_entry", _broken)
        with pytest.raises(people.PeopleRefused) as refused:
            people.leave_space(TEAM, by=SARA)
    assert refused.value.code == "forget_failed" and SARA not in _members()
    assert _entry_facts(team.db, SARA) == 1, "the change happened; the forget did not"
    pending = [e for e in forget_journal.pending(team.db) if e.kind == "entry"]
    assert [(e.tenant_id, e.session_key) for e in pending] == [(TEAM, f"member_{SARA}")], "journaled first"
    _converge(team)
    assert _entry_facts(team.db, SARA) == 0


def test_control_the_flow_of_before_leaves_the_facts_for_good(team, monkeypatch) -> None:  # noqa: F811 -- the fixture
    _both_said_where_they_live(team)
    monkeypatch.setattr(people, "_journal_entry_forget", lambda *_a: None)
    monkeypatch.setattr(forget, "_forget_departed_entries", lambda *_a, **_k: {"forgotten": 0})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(forget, "forget_entry", _broken)
        with pytest.raises(people.PeopleRefused):
            people.leave_space(TEAM, by=SARA)
    _converge(team)
    assert _entry_facts(team.db, SARA) == 1


def test_a_departed_entry_never_journaled_is_forgotten_by_convergence(team, monkeypatch) -> None:  # noqa: F811 -- the fixture
    """An older build's leave, or a deleted account: no journal entry, the
    facts still there, the person no longer in the space."""
    _both_said_where_they_live(team)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(people, "_journal_entry_forget", lambda *_a: None)
        patch.setattr(forget, "forget_entry", lambda *_a, **_k: {"ok": True, "facts": []})
        people.delete_person(OMAR, by=OWNER_ACCOUNT_ID)
    assert _entry_facts(team.db, OMAR) == 1
    _converge(team)
    assert _entry_facts(team.db, OMAR) == 0
    assert _entry_facts(team.db, SARA) == 1, "a member's entry stays"


def test_a_refused_change_journals_nothing_and_a_member_keeps_their_facts(team) -> None:  # noqa: F811 -- the fixture
    _both_said_where_they_live(team)
    before = len(forget_journal.pending(team.db))
    with pytest.raises(people.PeopleRefused):
        people.remove_member(TEAM, SARA, by=OMAR)  # not the owner, not the admin
    assert len(forget_journal.pending(team.db)) == before, "nothing journaled"
    # An entry journaled for a change that did not happen forgets nothing.
    forget_journal.append("entry", tenant_id=TEAM, session_key=f"member_{SARA}")
    _converge(team)
    assert SARA in _members() and _entry_facts(team.db, SARA) == 1


def test_the_removed_members_notice_says_forgotten_only_once_it_is(team) -> None:  # noqa: F811 -- the fixture
    _both_said_where_they_live(team)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(forget, "forget_entry", _broken)
        with pytest.raises(people.PeopleRefused):
            people.remove_member(TEAM, OMAR, by=OWNER_ACCOUNT_ID)
    assert [n["forgotten"] for n in people.notices_for(OMAR)] == [False]
    _converge(team)
    assert [n["forgotten"] for n in people.notices_for(OMAR)] == [True]


def test_with_spaces_off_the_sweep_forgets_nothing(team, monkeypatch) -> None:  # noqa: F811 -- the fixture
    from kazma_core.spaces import scope

    _both_said_where_they_live(team)
    identity.remove_member(TEAM, OMAR)
    monkeypatch.setattr(scope, "_enforced", False)
    assert forget._forget_departed_entries(team.db) == {"forgotten": 0}
    assert _entry_facts(team.db, OMAR) == 1
