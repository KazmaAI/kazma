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


def fact(db, key, stamp, start="", kind="set", subject="user"):
    meta = {"started": start} if start else {}
    if start and kind == "set":
        meta["happened"] = True
    db.execute("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,valid_from,ingested_at,metadata_json) "
               "VALUES(?,?,?,?,?,?,?,?)", (key, subject, "visited" if kind == "set" else "lives_in",
                                            kind, key, stamp, stamp, json.dumps(meta)))


def test_local_midnights(db):
    start, end = at("12-15"), at("12-16")
    for question in SAID:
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
    fact(db, topic, end - 1)
    for i in range(55):
        turn(db, str(i), end + i, f"{topic} {i}")
        fact(db, f"{topic} {i}", end + i)
    ask = recall._time_ask(question, end + 3600)
    assert recall._period_turns(db, "default", ask)[0].id == "right"
    result = recall.recall(question, conn=db, local_only=True, tenant_id="default", now=end + 3600, limit=1)
    assert not result.failed
    assert [h.id for h in result.episodes] == ["right"]
    assert [h.id for h in result.beliefs] == [topic]
    assert "Saturday" not in recall.format_recall_block(result)


def test_uncertain_times_and_unchanged_periods(db):
    end = at("12-16")
    near = recall.RecallHit("edge", "", 1, metadata={"at": end})
    for q in ("What did I say around yesterday about the garden?", "شنو قلت حوالي أمس عن الحوش؟",
              "What did I say about the garden?"):
        assert recall._turns_in_time([near], recall._time_ask(q, end + 1)) == [near]
    ask = SimpleNamespace(start=at("12-15"), end=end, period=True, said=True, exact=False)
    assert recall._turns_in_time([near], ask) == [near]
    ask.exact = True
    near.metadata["zone"] = None
    assert recall._turns_in_time([near], ask) == [near]
    assert recall._facts_in_time([near], {"edge": {"valid_from": end, "zone": None}}, ask) == [near]


def test_uncertain_row_cannot_displace_a_known_day(db):
    end = at("12-16")
    for key, stamp in (("edge", end), ("right", end - 1)):
        turn(db, key, stamp, f"garden {key}")
        fact(db, f"garden {key}", stamp)
    db.execute("UPDATE episodes SET metadata_json = ? WHERE id='edge'", ('{"zone":null}',))
    db.execute("UPDATE beliefs SET metadata_json = ? WHERE id='garden edge'", ('{"zone":null}',))
    for limit in (1, 2):
        result = recall.recall(SAID[0], conn=db, local_only=True, tenant_id="default", now=end + 1, limit=limit)
        assert [h.id for h in result.episodes] == ["right", "edge"][:limit]
        assert [h.id for h in result.beliefs] == ["garden right", "garden edge"][:limit]
    # A stronger word match outside the day cannot set the gap for the day.
    db.execute("UPDATE episodes SET user_text='garden fence' WHERE id='edge'")
    result = recall.recall("What did I say yesterday about the garden fence?", conn=db, local_only=True,
                           tenant_id="default", now=end + 10, limit=1)
    assert [h.id for h in result.episodes] == ["right"]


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
    rows = [dict(id=key, user_text="garden", created_at=t, valid_from=t, subject="user",
                 predicate="visited", object="garden") for key, t in (("wrong", end), ("right", end - 1))]
    monkeypatch.setattr(state_backend, "get_state_backend", lambda: SimpleNamespace(name="fake", available=True))
    monkeypatch.setattr(state_backend, "written_elsewhere", lambda row: True)
    monkeypatch.setattr(state_backend, "search_state_episodes", lambda *a, **kw: rows)
    monkeypatch.setattr(state_backend, "search_state_beliefs", lambda *a, **kw: rows)
    token = recall._ASK.set(ask)
    try:
        turns, facts = recall._merge_remote_state_hits(SAID[0], tenant_id="default", limit=1,
                                                       episodes=[], beliefs=[], explain=False, local_conn=db)
    finally:
        recall._ASK.reset(token)
    assert [h.id for h in turns] == [h.id for h in facts] == ["right"]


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
    for date, following in [("03-08", "03-09"), ("11-01", "11-02")]:
        assert memory_list._read_when("2026-" + date, now=at("12-16"), zone=zone) == (
            at(date, zone), at(following, zone))
