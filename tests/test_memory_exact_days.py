"""One local period for evidence, expanded lists and memory_list."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from kazma_core.memory import memory_list, recall
from kazma_core.memory.schema_v2 import ensure_primary_schema

KUWAIT = ZoneInfo("Asia/Kuwait")
SAID = ("What did I tell you yesterday about the garden?", "شنو قلت لك أمس عن الحوش؟",
        "ماذا قلت أمس عن الحديقة؟")


def at(day, zone=KUWAIT):
    return datetime.fromisoformat("2026-" + day).replace(tzinfo=zone).timestamp()


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(recall, "_memory_zone", lambda: KUWAIT)
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_primary_schema(conn)
    yield conn
    conn.close()


def turn(db, key, stamp, text, session=None, number=1):
    db.execute("INSERT INTO episodes(id,session_id,turn_number,user_text,created_at) VALUES(?,?,?,?,?)",
               (key, session or key, number, text, stamp))
    db.commit()


def fact(db, key, stamp, start="", kind="set", subject="user"):
    meta = {"started": start} if start else {}
    if start and kind == "set":
        meta["happened"] = True
    db.execute("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,valid_from,ingested_at,metadata_json) "
               "VALUES(?,?,?,?,?,?,?,?)", (key, subject, "visited" if kind == "set" else "lives_in",
                                            kind, key, stamp, stamp, json.dumps(meta)))
    db.commit()  # SQLite 3.46 takes no new function inside a write to a text index


def test_local_midnights(db):
    start, end = at("12-15"), at("12-16")
    for question in (*SAID, "What did we talk about yesterday?"):
        ask = recall._time_ask(question, end + 3600)
        assert ask.said and (ask.start, ask.end) == (start, end)
        hits = [recall.RecallHit(str(i), "", 1, metadata={"at": t})
                for i, t in enumerate([start - 1, start, end - 1, end])]
        rows = {h.id: {"valid_from": h.metadata["at"]} for h in hits}
        assert recall._turns_in_time(hits, ask) == hits[1:3]
        assert recall._facts_in_time(hits, rows, ask) == hits[1:3]
        assert not recall._turns_in_time(hits[:1], ask)


@pytest.mark.parametrize("question", SAID)
def test_crowded_day_and_follow_up(db, question):
    end = at("12-16")
    topic = "garden الحوش الحديقة"
    turn(db, "right", end - 1, topic, "chat")
    turn(db, "after", end, "Yes, book it for Saturday at 10.", "chat", 2)
    fact(db, f"{topic} beside the old gate", end - 1)
    for i in range(55):
        turn(db, str(i), end + i, f"{topic} {i}")
        fact(db, f"{topic} {i}", end + i)
    ask = recall._time_ask(question, end + 3600)
    assert recall._period_turns(db, "default", ask)[0].id == "right"
    result = recall.recall(question, conn=db, local_only=True, tenant_id="default", now=end + 3600, limit=1)
    assert not result.failed
    assert [h.id for h in result.episodes] == ["right"]
    assert [h.id for h in result.beliefs] == [f"{topic} beside the old gate"]
    assert "Saturday" not in recall.format_recall_block(result)


def test_uncertain_times_and_unchanged_periods(db):
    end = at("12-16")
    near = recall.RecallHit("edge", "", 1, metadata={"at": end})
    for q in ("What did I say around yesterday about the garden?", "شنو قلت حوالي أمس عن الحوش؟",
              "What did I say about the garden?"):
        assert recall._turns_in_time([near], recall._time_ask(q, end + 1)) == [near]
    ask = SimpleNamespace(start=at("12-15"), end=end, period=True, said=True, exact=False)
    assert recall._turns_in_time([near], ask) == [near]


def test_a_full_day_keeps_its_turn_beside_stronger_matches_after_midnight(db):
    end = at("12-16")
    turn(db, "right", end - 3600, "garden beside the old gate")
    for i in range(55):
        turn(db, f"same{i}", end - 60 + i, "paint")
        turn(db, f"after{i}", end + i, "garden fence")
    result = recall.recall("What did I say yesterday about the garden fence?", conn=db, local_only=True,
                           tenant_id="default", now=end + 60, limit=1)
    assert [h.id for h in result.episodes] == ["right"]


def test_a_waiting_change_and_an_older_value_are_not_that_days_words(db):
    end, flat, old = at("12-16"), "garden الحوش", "old garden"
    fact(db, old, at("12-01"), kind="state")
    fact(db, flat, end - 1, kind="state")
    db.execute("UPDATE beliefs SET valid_until=? WHERE id=?", (end - 1, old))
    db.execute("UPDATE beliefs SET supersedes_id=? WHERE id=?", (old, flat))
    db.execute("INSERT INTO memory_changes(id,kind,subject,predicate,old_belief_id,new_value,created_at) "
               "VALUES('mc','pending','user','lives_in',?,'Porto',?)", (flat, end))
    for question, shown in ((SAID[0], False), (SAID[1], False), ("What did I tell you about the garden?", True)):
        hits = recall.recall(question, conn=db, local_only=True, tenant_id="default", now=end + 9).beliefs
        meta = {h.id: h.metadata for h in hits}[flat]
        assert ("before" in meta, "waiting" in meta) == (shown, shown)


def test_active_state_reported_months_later(db):
    fact(db, "flat", at("12-05"), "2026-07-31", "state")
    july = memory_list.list_memories(tenant_id="default", when="2026-07", conn=db)
    assert july.total == 1 and july.lines[0]["date"] == "31 Jul 2026"
    assert memory_list.list_memories(tenant_id="default", when="2026-07-30", conn=db).total == 0


def test_mirror_and_summary_respect_the_day(db, monkeypatch):
    from kazma_core.memory import state_backend

    end = at("12-16")
    ask = recall._time_ask(SAID[0], end + 1)
    assert not recall._overlaps((at("12-14"), at("12-21")), ask)
    assert recall._overlaps((at("11-30"), at("12-07")), recall._time_ask("What did I say from 1 to 14 December?", end))
    rows = [dict(id=key, user_text="garden", created_at=t, valid_from=t, subject="user", predicate="visited",
                 object="garden") for key, t in (*((f"wrong{i}", end + i) for i in range(60)), ("right", end - 1))]

    def search(*_a, limit, between=None, **_kw):
        return [r for r in rows if not between or between[0] <= r["created_at"] < between[1]][:limit]

    monkeypatch.setattr(state_backend, "get_state_backend", lambda: SimpleNamespace(name="fake", available=True))
    monkeypatch.setattr(state_backend, "written_elsewhere", lambda row: True)
    monkeypatch.setattr(state_backend, "search_state_episodes", search)
    monkeypatch.setattr(state_backend, "state_episodes_between", lambda *w, limit, **kw: search(limit=limit, between=w))
    monkeypatch.setattr(state_backend, "search_state_beliefs", lambda *a, **kw: rows)
    for question, shown in ((SAID[0], {"right"}), ("What did I tell you last month about the garden?", set())):
        token = recall._ASK.set(recall._time_ask(question, end + 1))
        try:
            found = recall._merge_remote_state_hits(question, tenant_id="default", limit=1, episodes=[], beliefs=[],
                                                    explain=False, local_conn=db)
            primary = recall._primary_period_rows(question, "default", 1)
        finally:
            recall._ASK.reset(token)
        assert [{h.id for h in hits} for hits in found] == [shown, shown] and {r["id"] for r in primary} == shown


@pytest.mark.parametrize("question,day,zone", [
    ("What did I tell you last week?", "12-08", KUWAIT), ("شنو قلت لك الأسبوع اللي فات؟", "12-08", KUWAIT),
    ("What did I say yesterday or the day before?", "12-14", KUWAIT), ("شنو قلت لك أمس ولا أول أمس؟", "12-14", KUWAIT),
    ("What did I say 2 days ago?", "12-12", KUWAIT), ("Where was I yesterday?", "12-16", KUWAIT),
    (SAID[0], "12-14", UTC), (SAID[1], "12-14", UTC)])
def test_a_loose_time_or_an_unset_zone_keeps_the_day_beside_it(db, monkeypatch, question, day, zone):
    monkeypatch.setattr(recall, "_memory_zone", lambda: zone)
    monkeypatch.delenv("KAZMA_TZ", raising=False)
    row = recall.RecallHit("beside", "", 1, metadata={"at": at(day, zone)})
    ask = recall._time_ask(question, at("12-16", zone) + 9)
    window = recall._statement_window(ask)
    assert recall._turns_in_time([row], ask) == [row] and recall._in_period(at(day, zone), window)


def test_month_and_year_keep_their_margin(db):
    for question, edge in (("What did I say in October about the garden?", at("11-01")),
                           ("شنو قلت في سنة ٢٠٢٥ عن الحوش؟", at("01-01"))):
        ask = recall._time_ask(question, at("12-16"))
        assert ask and ask.said and ask.end == edge
        near = recall.RecallHit("edge", "", 1, metadata={"at": edge})
        assert recall._turns_in_time([near], ask) == [near]


@pytest.mark.parametrize("question", ["List every market I visited in July", "عطني كل الأسواق اللي زرتها في يوليو",
                                     "اذكر كل الأسواق التي زرتها في يوليو", "List every market I visited"])
def test_siblings_before_counting(db, question):
    for key, day in (("fish", "07-12"), ("spice", "08-01"), ("fruit", "07-31")):
        fact(db, key, at("12-05"), "2026-" + day)
    fact(db, "other", at("12-05"), "2026-07-15", subject="someone")
    rows = {"fish": db.execute("SELECT * FROM beliefs WHERE id='fish'").fetchone()}
    ask = recall._time_ask(question, at("12-16"))
    token = recall._ASK.set(ask)
    listing = recall._LISTING.set(True)
    try:
        seed = recall.RecallHit("fish", "fish", 1, kind="belief")
        hits = recall._in_order(question, [seed], rows, db, "default", 2)
    finally:
        recall._LISTING.reset(listing)
        recall._ASK.reset(token)
    assert [h.id for h in hits] == (["fish", "spice", "fruit"] if question.endswith("visited") else ["fish", "fruit"])
    assert hits[-1].source == "belief_sibling"


@pytest.mark.parametrize("zone", [UTC, KUWAIT])
@pytest.mark.parametrize("day", [28, 29, 30, 31])
def test_late_statement_and_local_start(db, monkeypatch, zone, day):
    monkeypatch.setattr(recall, "_memory_zone", lambda: zone)
    date = f"07-{day}"
    fact(db, "home", at("12-05", zone), "2026-" + date, "state")
    row = dict(db.execute("SELECT * FROM beliefs").fetchone())
    start = at(date, zone)
    first = SimpleNamespace(start=start, end=start + 3600)
    assert not recall._held_in(row, SimpleNamespace(start=start - 3600, end=start))
    assert recall._held_in(row, first)
    assert not recall._held_in(dict(row, valid_until=start), first)
    turn(db, "midnight", start, "New keys")
    monkeypatch.setattr(memory_list, "LIST_PAGE", 1)
    kw = dict(tenant_id="default", when="2026-" + date, conn=db, zone=zone)
    page = memory_list.list_memories(**kw)
    assert page.total == 2 and page.next_offset == 1 and page.lines[0]["id"] == "home"
    assert memory_list.list_memories(**kw, offset=1).lines[0]["id"] == "midnight"


def test_iso_day_ends_at_next_local_midnight():
    zone = ZoneInfo("America/New_York")
    assert not any(memory_list._read_when(w, now=0, zone=zone) for w in ("2026-02-30", "2026-00", "2026-01..2026-13"))
    for date, following in [("03-08", "03-09"), ("11-01", "11-02")]:
        assert memory_list._read_when("2026-" + date, now=at("12-16"), zone=zone) == (
            at(date, zone), at(following, zone))
