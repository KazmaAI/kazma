"""Which occasion stands for a repeated event, and when an earlier value held."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta

import pytest
from kazma_core.memory import recall
from kazma_core.memory.schema_v2 import ensure_primary_schema

FIRST = [
    ("When did I first visit Rome?", "متى زرت روما أول مرة؟"),
    ("When was my first trip to Rome?", "أول زيارة لي لروما متى كانت؟"),
    ("When was the first time I visited Rome?", "متى أول مرة رحت روما؟"),
    ("What date was my first visit to Rome?", "متى كانت زيارتي الأولى لروما؟"),
    ("When did we first go to Rome?", "متى رحنا روما اول مره؟"),
    ("Do you remember the first time I went to Rome?", "تذكر اول مرة رحت روما؟"),
    ("When was our first visit to Rome?", "متى كانت أول زيارة لنا إلى روما؟"),
    ("When did I go to Rome for the first time?", "متى ذهبت إلى روما للمرة الأولى؟"),
    ("When did I first travel to Rome?", "متى سافرت إلى روما لأول مرة؟"),
    ("When was my first ever trip to Rome?", "أول سفرة لي حق روما متى؟"),
    ("When did I first get to Rome?", "متى وصلت روما أول مرّة؟"),
    ("When was my first flight to Rome?", "متى كانت رحلتي الأولى إلى روما؟"),
    ("When did I first see Rome?", "متى شفت روما اول مرة؟"),
    ("When was the first visit to Rome?", "متى كانت الزيارة الأولى إلى روما؟"),
    ("When did I FIRST arrive in Rome?", "متى كانت أول رحلة لي إلى روما؟"),
    ("What year did I first visit Rome?", "في أي سنة زرت روما أول مرة؟"),
]
TRAPS = [
    ("What is my first name?", "شنو اسمي الأول؟"),
    ("Was the cafe on the first floor?", "المقهى بالدور الأول؟"),
    ("First, tell me when I visited Rome", "أول شي قول لي متى زرت روما"),
    ("What is the first thing on my list?", "ما أول شيء في قائمتي؟"),
    ("Who taught me first aid?", "من علمني الإسعافات الأولية؟"),
    ("Who came first, Omar or Sara?", "من وصل أولاً، عمر أم سارة؟"),
    ("Was I in Rome on the first of May?", "كنت بروما يوم الأول من مايو؟"),
    ("When did I fly first class to Rome?", "متى سافرت روما بالدرجة الأولى؟"),
    ("First of all, when did I visit Rome?", "أولاً، متى زرت روما؟"),
    ("Which came first, Rome or Paris?", "شنو صار أول، روما ولا باريس؟"),
    ("Did I finish first in Rome?", "هل حصلت على المركز الأول في روما؟"),
    ("Did I visit Rome in the first week?", "زرت روما أول أسبوع؟"),
    ("When did I visit Rome after my first trip to Paris?", "متى زرت روما بعد زيارتي الأولى لباريس؟"),
    ("When did I go back to Rome after the first time?", "متى زرت روما بعد أول مرة؟"),
    ("When is my first visit to Rome?", "متى رحت روما قبل أول سفرة لباريس؟"),
    ("Was Rome first on the list?", "هل كانت روما الأولى على القائمة؟"),
]
LATEST = [
    ("When did I visit Rome?", "متى زرت روما؟"),
    ("When did I last visit Rome?", "متى آخر مرة رحت روما؟"),
    ("When was my last trip to Rome?", "متى كانت زيارتي الأخيرة إلى روما؟"),
]


def at(day):
    return datetime.fromisoformat("2026-" + day).replace(tzinfo=UTC).timestamp()


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(recall, "_memory_zone", lambda: UTC)
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_primary_schema(conn)
    yield conn
    conn.close()


def visit(db, key, day, *, place="Rome", planned=False):
    meta = {"planned": day} if planned else {"happened": True, "started": day}
    stamp = at("12-01") + key
    db.execute("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,valid_from,ingested_at,"
               "metadata_json,extraction_method) VALUES(?,'user','visited','set',?,?,?,?, 'llm_inferred')",
               (str(key), place, stamp, stamp, json.dumps(meta)))
    db.commit()


def ask(db, question, monkeypatch, *seeds):
    # Hold retrieval fixed. Only one occasion per event reaches ranking.
    monkeypatch.setattr(recall, "_belief_fts", lambda *_: [])
    monkeypatch.setattr(recall, "_belief_graph_ppr", lambda *a, **kw: {})
    monkeypatch.setattr(recall, "_belief_dense_scored", lambda *_: [(str(k), 0.99) for k in seeds])
    result = recall.recall(question, conn=db, local_only=True, tenant_id="default", now=at("12-31"))
    assert not result.failed
    return result


@pytest.mark.parametrize("lang", [0, 1], ids=["en", "ar"])
@pytest.mark.parametrize("pair", FIRST + LATEST, ids=[p[0] for p in FIRST + LATEST])
def test_which_visit(db, monkeypatch, pair, lang):
    visit(db, 1, "2026-11-13")
    visit(db, 2, "2026-08-02")
    if lang:
        visit(db, 3, "2026-09-29")
    result = ask(db, pair[lang], monkeypatch, 2 if lang else 1)
    expected = "2 Aug" if pair in FIRST else "13 Nov"
    assert len(result.beliefs) == 1
    line = recall._dated_line(result.beliefs[0], "Rome")
    assert line == f"[on {expected} 2026, and {1 + lang} more] Rome"


@pytest.mark.parametrize("question", [q for pair in TRAPS for q in pair])
def test_unrelated_first_keeps_default(question):
    # Isolate the reducer from separate calendar, list and comparison readers.
    rows = {k: dict(subject="user", predicate="visited", object="Rome",
                    metadata_json=dict(started=day, happened=True))
            for k, day in (("a", "2026-08-02"), ("b", "2026-11-13"))}
    seed = recall.RecallHit("a", "Rome", 1, kind="belief")
    chosen = recall._in_order(question, [seed], rows, None, "default", 2)
    assert [h.id for h in chosen] == ["b"]


@pytest.mark.parametrize("question", ["Was I first in line?", "Were we first or second?",
                                      "كنت الأول بالطابور؟", "هل كنا في المرتبة الأولى أم الثانية؟"])
def test_a_rank_is_not_an_occurrence(question):
    from kazma_core.memory.time_words import asks_first_occurrence

    assert not asks_first_occurrence(question)


@pytest.mark.parametrize("question", [
    "When did Sara first come to Kuwait?", "When did my brother first visit us?", "When was my first marathon?",
    "When was my first dentist appointment?", "What was the first day I visited Rome?", "When was my earliest visit to Rome?",
    "When was the first dinner I had with Sara?", "متى أول مرة زرت روما السنة الأخيرة؟", "متى كان أول ماراثون ركضته؟",
    "متى كان أول ماراثون لي؟", "متى كان أول يوم دوام لي؟", "متى أول ما رحت روما؟", "كم مرة رحت روما ومتى كانت الأولى؟",
])
def test_the_first_of_anything_is_asked_for(question):
    from kazma_core.memory.time_words import asks_first_occurrence

    assert asks_first_occurrence(question)


@pytest.mark.parametrize("question", ["What day was my first trip to Rome planned for?", "What time is my first trip tomorrow?",
                                      "متى سفرتي الأولى بكرة؟", "متى أول سفرة لي بكرة؟"])
def test_a_plan_stays_when_no_visit_has_a_day(db, monkeypatch, question):
    visit(db, 1, "2027-01-01", planned=True)
    visit(db, 2, "2026-08-02", place="Paris")
    assert "1" in [h.id for h in ask(db, question, monkeypatch, 1).beliefs]


@pytest.mark.parametrize(("repeat", "long"), [(True, False), (False, True), (True, True)])
def test_visits_and_hidden_characters_count_separately(db, monkeypatch, repeat, long):
    from kazma_core.memory.episode_text import display_parts, more_note

    place = "Rome" + (" near the river" * 50 if long else "")
    visit(db, 1, "2026-11-13", place=place)
    if repeat:
        visit(db, 2, "2026-08-02", place=place)
    result = ask(db, LATEST[0][0], monkeypatch, 1)
    [hit] = result.beliefs
    # Supply the bounded preview a long text uses, retaining recall's actual event count.
    shown, hidden = display_parts(hit.content, "", one_max=100)
    assert bool(hidden) == long
    if hidden:
        hit.metadata.update(display=shown, more=hidden)
    block = recall.format_recall_block(result)
    line = next(line for line in block.splitlines() if "user visited Rome" in line)
    assert line.count(", and 1 more") == int(repeat)
    assert line.count(" more]") == int(repeat)
    assert line.count("not shown") == int(long)
    if hidden:
        assert line.endswith(more_note(hidden, hit.id, shown))


def test_only_dated_visits_count(db, monkeypatch):
    for i, day in enumerate(["2026-02-30", "", "2026-11-13", "2026-08-02"]):
        visit(db, i, day)
    visit(db, 4, "2026-01-01", planned=True)
    result = ask(db, FIRST[0][0], monkeypatch, 4, 1, 0)
    # The first is one with a day; an undated visit and a plan keep the lines they have without "first".
    assert {h.id for h in result.beliefs} == {"1", "3", "4"}
    block = recall.format_recall_block(result)
    assert "[on 2 Aug 2026, and 1 more]" in block and "[was planned for 1 Jan 2026]" in block
    assert block.count("user visited Rome") == 3 and "[since Dec 2026] user visited Rome" in block


@pytest.mark.parametrize("question", ["Where did I stay on my first trip to Rome?", "وين سكنت في أول زيارة لي لروما؟",
                                      "What time is my first trip tomorrow?", "متى أول سفرة لي بكرة؟"])
def test_first_moves_nothing_but_the_occasion(db, monkeypatch, question):
    """What else was found stays: where the user stayed (no day of its own), a plan beside a past trip."""
    visit(db, 1, "2026-11-13")
    visit(db, 2, "2026-08-02")
    visit(db, 3, "", place="Hotel Forum in Rome")
    visit(db, 4, "2027-01-01", place="Paris", planned=True)
    hits = {h.id for h in ask(db, question, monkeypatch, 1, 3, 4).beliefs}
    assert {"3", "4"} < hits and len(hits) == 3


@pytest.mark.parametrize("question", [
    "When was my first aid course?", "When was my first floor painted?", "When did I visit Rome, not the first time, the last time?",
    "When did I first visit Rome and when did I last visit Paris?", "متى زرت روما آخر مرة، مو أول مرة؟",
    "متى كانت زيارتي لروما الأخيرة وليست الأولى؟", "متى كان أول أسبوع من رمضان؟", "متى زرت روما، مو أول مرة، الأخيرة؟"])
def test_another_first_or_the_last_too_is_read_as_before(question):
    from kazma_core.memory.time_words import asks_first_occurrence

    assert not asks_first_occurrence(question)


@pytest.mark.parametrize(("vague", "line"), [
    ("2026", "[on 15 Jan 2026, and 1 more, possibly earlier]"), ("2026-01", "[on 15 Jan 2026, and 1 more, possibly earlier]"),
    ("2025", "[in 2025, and 1 more]")])
def test_a_vague_day_is_not_before_an_exact_one_in_it(db, monkeypatch, vague, line):
    visit(db, 1, "2026-01-15")
    visit(db, 2, vague)
    assert line in recall.format_recall_block(ask(db, FIRST[0][0], monkeypatch, 1, 2))


@pytest.mark.parametrize("read", [True, False])
def test_unread_occasions_are_not_claimed(db, read):
    """No database beside a shared one, or a failed read: an earlier visit may be there."""
    visit(db, 1, "2026-11-13")
    rows = {r["id"]: r for r in db.execute("SELECT * FROM beliefs")}
    if not read:
        db.execute("ALTER TABLE beliefs RENAME TO gone")
    for conn in (None, db):
        [hit] = recall._in_order(FIRST[0][0], [recall.RecallHit("1", "Rome", 1, kind="belief")], dict(rows), conn, "default", 2)
        assert bool(hit.metadata.get("possibly_earlier")) is (conn is None or not read)


@pytest.mark.parametrize("mixed", [False, True])
def test_limit_before_filtering_by_place(db, monkeypatch, mixed):
    for i in range(recall._OCCASIONS_READ + 1):
        visit(db, i, str(date(2024, 1, 1) + timedelta(days=i)), place="Paris" if mixed and i == 2 else "Rome")
    seed = recall._OCCASIONS_READ
    result = ask(db, FIRST[0][1], monkeypatch, seed)
    assert result.beliefs[0].id == "1"
    assert result.beliefs[0].metadata["more_events"] == seed - 1 - int(mixed)
    assert "possibly earlier" in recall.format_recall_block(result)
    assert "possibly earlier" not in recall.format_recall_block(ask(db, LATEST[1][0], monkeypatch, seed))


def test_exact_limit_and_one_less(db, monkeypatch):
    monkeypatch.setattr(recall, "_OCCASIONS_READ", 3)
    visit(db, 1, "2026-11-13")
    visit(db, 2, "2026-08-02")
    assert "possibly earlier" not in recall.format_recall_block(ask(db, FIRST[0][0], monkeypatch, 1))
    visit(db, 3, "2026-12-01", place="Paris")
    assert "possibly earlier" in recall.format_recall_block(ask(db, FIRST[0][0], monkeypatch, 1))


def test_first_in_period(db, monkeypatch):
    for i, day in enumerate(["2025-10-05", "2026-08-02", "2026-11-13"]):
        visit(db, i, day)
    result = ask(db, "When did I first visit Rome in 2026?", monkeypatch, 2)
    assert [h.id for h in result.beliefs] == ["1"]
    assert result.beliefs[0].metadata["more_events"] == 1


@pytest.mark.parametrize("start,label", [
    ("2026-09-13", "13 Sep 2026"), ("2026-09", "Sep 2026"), ("2025", "2025"),
    ("", "Oct 2026"), ("2026-10-21", "Oct 2026"), ("2026-02-30", "Oct 2026"),
])
def test_past_and_before_that(db, start, label):
    meta = json.dumps({"started": start, "day_source": {"method": "user_stated"}} if start else {})
    db.execute("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,valid_from,valid_until,"
               "ingested_at,metadata_json,extraction_method,supersedes_id) VALUES "
               "('then','user','lives_in','functional','Rome',?,?,0,?,'user_stated',NULL),"
               "('now','user','lives_in','functional','Paris',?,NULL,0,'{}','user_stated','then')",
               (at("10-04"), at("10-20"), meta, at("10-20")))
    db.commit()
    rows = {r["id"]: r for r in db.execute("SELECT * FROM beliefs")}
    hits = [recall.RecallHit(k, recall._format_belief_text(r), 1, kind="belief") for k, r in rows.items()]
    result = recall.RecallResult(recall._finish_beliefs(hits, rows, None), [])
    recall._date_hits(result, conn=db, tenant_id="default", now=at("12-31"))
    block = recall.format_recall_block(result)
    span = f"{label} to Oct 2026"
    assert f"[{span}] user lives in Rome" in block
    assert f"[since Oct 2026] user lives in Paris; before that: Rome ({span})" in block
    if label == "13 Sep 2026":
        for q in ("Where did I live in September, before Paris?", "وين كنت ساكن في سبتمبر قبل باريس؟"):
            assert recall._held_in(rows["then"], recall._time_ask(q, at("12-31")))
