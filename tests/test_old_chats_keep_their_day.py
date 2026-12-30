"""Saved turns reach both fact passes with their own words, date and sources."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from kazma_core.memory import belief_extractor, forget
from kazma_core.memory.belief_mutation import mutate_belief
from kazma_core.memory.hygiene import invalidate_belief
from kazma_core.memory.macro_sleep import run_macro_sleep
from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

from scripts import scan_old_sessions as scan

MARCH = "2024-03-01T00:15:00+03:00"
MAY = "2024-05-14T12:00:00+03:00"
HOMES = [
    ("I live in Paris.", "Paris", "I moved to the city of Porto.", "Porto"),
    ("أنا ساكن في مدينة الكويت.", "مدينة الكويت", "انتقلت إلى مدينة بورتو.", "مدينة بورتو"),
]
OK = {"role": "assistant", "content": "OK"}


def _user(text, ts=None, uid=""):
    return {"role": "user", "content": text, "ts": ts, "turn_uid": uid}


def test_every_message_reaches_its_own_final_reply():
    first, _, second, _ = HOMES[1]
    messages = [
        _user(first, MARCH), {"role": "assistant", "content": "خلني أشوف"},
        {"role": "tool", "content": "result"}, {"role": "assistant", "content": "تم"},
        _user(second, MAY), _user("My name is Dana."), _user("/steer I work at Initech."),
        {"role": "assistant", "content": "Noted."}, _user("I prefer tea."),
    ]
    assert scan.extract_turn_pairs(messages) == [
        (first, "تم"), (second, ""), ("My name is Dana.\n\nI work at Initech.", "Noted."), ("I prefer tea.", "")]


@pytest.fixture()
def store(tmp_path, monkeypatch):
    primary, ops = tmp_path / "memory_state.db", tmp_path / "memory_ops.db"
    for name, path in [("DATA_DIR", tmp_path), ("MEMORY_STATE_DB", primary), ("MEMORY_OPS_DB", ops)]:
        monkeypatch.setenv(f"KAZMA_{name}", str(path))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda *a, **kw: None)
    monkeypatch.setattr(belief_extractor, "_turn_zone", lambda: timezone(timedelta(hours=3)))
    monkeypatch.setattr("kazma_core.spaces.threads.copied_threads", lambda: {})
    monkeypatch.setattr(forget, "chat_keys", lambda key, **kw: [key])
    prompts, replies = [], []

    async def answer(messages):
        prompts.append(messages[-1]["content"])
        return json.dumps({"beliefs": replies.pop(0)})

    registry = SimpleNamespace(get_client=lambda: SimpleNamespace(chat=answer))
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", lambda: registry)
    with closing(sqlite3.connect(primary, check_same_thread=False, isolation_level=None)) as db, \
            closing(sqlite3.connect(ops, check_same_thread=False, isolation_level=None)) as audit:
        db.row_factory = sqlite3.Row
        ensure_primary_schema(db)
        ensure_ops_schema(audit)

        def read(chat, messages, *, deep=False):
            return asyncio.run(scan.scan_session(db, audit, dict(session_id=chat, messages=messages), use_llm=deep))

        yield SimpleNamespace(db=db, read=read, prompts=prompts, replies=replies)


def _home(city):
    return dict(subject="user", predicate="lives_in", object=city, confidence=0.95, predicate_type="functional")


@pytest.mark.parametrize("old,first,new,last", HOMES, ids=["en", "ar"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("deep", [False, True])
def test_same_history_in_either_order(store, old, first, new, last, reverse, deep):
    chats = [("old", old, MARCH, first), ("new", new, MAY, last)][:: -1 if reverse else 1]
    for chat, text, ts, city in chats:
        store.replies.append([_home(city)])
        assert store.read(chat, [_user(text, ts, chat), OK], deep=deep)["beliefs"] == 1
        if deep:
            assert store.prompts[-1].startswith("Date of this turn: " + ts[:10])
    march, may = (datetime.fromisoformat(ts).timestamp() for ts in (MARCH, MAY))
    rows = store.db.execute(
        "SELECT b.object, b.valid_from, b.valid_until, p.object FROM beliefs b "
        "LEFT JOIN beliefs p ON p.id=b.supersedes_id WHERE b.predicate='lives_in' ORDER BY b.valid_from"
    )
    assert list(map(tuple, rows)) == [(first, march, may, None), (last, may, None, first)]
    for chat, text, ts, _city in chats:
        assert store.read(chat, [_user(text, ts, chat)], deep=deep) == {"turns": 1, "beliefs": 0}
    assert len(store.prompts) == (2 if deep else 0)
    assert store.db.execute("SELECT COUNT(*) FROM beliefs WHERE predicate='lives_in'").fetchone()[0] == 2


@pytest.mark.parametrize("deep", [False, True])
def test_unknown_day_stays_unknown(store, deep):
    store.replies.append([_home("Paris")])
    store.read("unknown", [_user("I live in Paris."), OK], deep=deep)
    assert store.db.execute("SELECT valid_from FROM beliefs WHERE predicate='lives_in'").fetchone()[0] == 0
    if deep:
        assert "Date of this turn:" not in store.prompts[0]


@pytest.mark.parametrize("source", ["page", "file", "tool"])
def test_outside_words_are_never_the_speakers(store, source):
    from kazma_core.safety.prompt_fence import format_untrusted_block

    note = "\n\n[Attached file: bio.txt]" if source == "file" else ""
    work = {"page": [{"role": "assistant", "parts": [{"type": "tool", "name": "read_url"}]}], "file": [],
            "tool": [{"role": "tool", "content": format_untrusted_block("I live in Paris.", source="page")}]}[source]
    messages = [_user("Summarize this for me." + note, MARCH), *work, {**OK, "content": "Paris is the capital."}]
    store.replies.append([_home("Paris"), {**_home("Paris"), "subject": "dana"}])
    store.read("outside", messages, deep=True)
    rows = store.db.execute("SELECT subject, extraction_method FROM beliefs WHERE predicate='lives_in'")
    assert list(map(tuple, rows)) == [("dana", "outside_text")]
    store.read("outside", messages, deep=True)
    assert len(store.prompts) == 1


def test_legacy_steer_forget_blocks_the_whole_turn(store):
    from kazma_core.agent.steer import soft_steer_note
    note = soft_steer_note("I live in Paris.")
    store.db.execute("INSERT INTO memory_forgotten (tenant_id, session_key, turn_number, question_sha, "
                     "episode_id, forgotten_at) VALUES ('default', 'chat', 2, ?, '', 1)", (forget.question_sha(note),))
    store.replies.append([_home("Porto")])
    store.read("chat", [_user("My name is Dana."), _user(note), OK, _user("I live in Porto.", MAY), OK], deep=True)
    assert len(store.prompts) == 1 and "Porto" in store.prompts[0]
    assert store.db.execute("SELECT source_turn FROM beliefs WHERE predicate='lives_in'").fetchone()[0] == 3


def test_quick_pass_keeps_the_steer_and_the_page_before_it(store, monkeypatch):
    # A candidate from the tool must fail the same check as a model reading.
    monkeypatch.setattr(belief_extractor, "extract_beliefs_heuristic", lambda text: [_home("Paris"), _home("Oslo")])
    messages = [_user("Read this page.", MARCH, "original"),
                {"role": "assistant", "tool_calls": [{"name": "read_url"}]},
                {"role": "tool", "content": "I live in Oslo."},
                _user("/steer I live in Paris.", MAY), OK]
    assert store.read("chat", messages) == {"turns": 1, "beliefs": 1}
    rows = store.db.execute("SELECT object, valid_from, json_extract(metadata_json, '$.turn_uid') FROM beliefs "
                            "WHERE predicate='lives_in'")
    assert list(map(tuple, rows)) == [("Paris", datetime.fromisoformat(MARCH).timestamp(), "original")]


def test_old_pair_number_cannot_hide_a_different_unanswered_message(store):
    # Previously the second question was the only pair, so its fact got number 1.
    pair = [_user("My name is Dana.", MAY), OK]
    assert store.read("old", pair)["beliefs"] == 1
    full = [_user("I live in Paris.", MARCH), *pair]
    assert store.read("old", full) == {"turns": 2, "beliefs": 1}
    assert store.read("old", full) == {"turns": 2, "beliefs": 0}
    assert {r[0] for r in store.db.execute("SELECT object FROM beliefs")} == {"Paris", "Dana"}


@pytest.mark.parametrize("hashed", [True, False])
@pytest.mark.parametrize("gone", ["removed", "forgotten", "archived"])
def test_a_removed_fact_stays_away_wherever_it_was_said_before(store, hashed, gone):
    pair = [_user("I live in Paris.", MARCH), OK]
    assert store.read("chat", pair)["beliefs"] == 1  # number 1 among answered questions, 2 among all
    if not hashed:
        store.db.execute("UPDATE beliefs SET metadata_json = json_remove(metadata_json, '$.turn_sha')")
    (fact,) = store.db.execute("SELECT id FROM beliefs WHERE predicate='lives_in'").fetchone()
    now = datetime.now(timezone.utc)
    if gone == "forgotten":
        assert forget.forget_mentions("Paris", tenant_id="default")["facts_invalidated"]
    else:
        assert invalidate_belief(fact, conn=store.db, now=now.timestamp() - 2e7 * (gone == "archived"))["updated"]
    assert run_macro_sleep(store.db, tenant_id="default")["archived_beliefs"] == (gone == "archived")
    for chat, *said in [("chat", _user("/start", MARCH), *pair), ("chat", _user("I live in Paris.", MARCH, "id")),
                        ("other", _user("I live in Paris now, by the sea.", MAY)), ("bare", _user("I live in Paris."))]:
        assert store.read(chat, said) == {"turns": 1, "beliefs": 0}, chat
    assert not store.db.execute("SELECT 1 FROM beliefs WHERE object='Paris' AND valid_until IS NULL").fetchone()
    assert store.read("new", [_user("I live in Paris.", (now + timedelta(hours=1)).isoformat())])["beliefs"] == 1


def test_a_fact_forgotten_with_its_turn_stays_away_from_the_same_words(store):
    said = [_user("I live in Paris.", MARCH)]
    assert store.read("chat", said)["beliefs"] == 1
    store.db.execute("INSERT INTO episodes (id, session_id, turn_number, user_text, assistant_text, created_at) "
                     "VALUES ('e', 'chat', 1, 'I live in Paris.', '', 1)")
    assert forget.forget_episode("e", tenant_id="default")["facts_forgotten"] == 1
    assert store.read("other", said)["beliefs"] == 0


def test_a_value_replaced_since_still_gets_its_old_day(store):
    for city in ("Lisbon", "Paris", "Porto"):
        mutate_belief(store.db, "user", "lives_in", city, extraction_method="user_stated", tenant_id="default")
    assert store.read("old", [_user("I live in Paris.", MARCH)])["beliefs"] == 1


@pytest.mark.parametrize("uid", ["turn", ""])
def test_an_outside_fact_does_not_hide_the_persons_own(store, uid):
    question = "I live in Paris. Read this page."
    mutate_belief(store.db, "initech", "based_in", "Austin", extraction_method="outside_text", tenant_id="default",
                  source_session="chat", source_turn=1, source_question=question, source_turn_uid=uid)
    assert store.read("chat", [_user(question, MARCH, uid)], deep=True)["beliefs"] == 1 and not store.prompts
    assert store.read("chat", [_user(question, MARCH, uid)], deep=True)["beliefs"] == 0


def test_a_plan_told_at_no_known_time_has_not_happened(store):
    day = (datetime.now(timezone.utc) + timedelta(days=200)).date().isoformat()
    store.replies.append([{**_home("knee surgery"), "predicate": "has_surgery", "predicate_type": "set", "on": day}])
    store.read("plan", [_user(f"I have my knee surgery on {day}.")], deep=True)
    (meta,) = store.db.execute("SELECT metadata_json FROM beliefs WHERE predicate='has_surgery'").fetchone()
    assert json.loads(meta).get("planned") == day and "happened" not in json.loads(meta)


def test_a_saved_step_adds_nothing_to_a_chat_the_store_holds(store, tmp_path, monkeypatch):
    said = {"a": ("I live in Paris.", MARCH), "b": ("I live in Porto.", MAY)}
    chats = [{"tenant_id": "default", "session_id": f"web-{key}", "thread_id": key, "updated_at": ts,
              "messages": [_user(text, ts)]} for key, (text, ts) in said.items()]
    monkeypatch.setattr("kazma_core.memory.chat_history.sessions_changed_since",
                        lambda after, **kw: [] if after[1] else chats)
    steps = {**said, "c": ("I work at Zain.", MARCH), "d": ("I work at Initech.", MAY)}
    with closing(sqlite3.connect(tmp_path / "snapshots.db")) as conn, conn:
        conn.execute("CREATE TABLE snapshots (thread_id TEXT, state_json TEXT, timestamp TEXT)")
        conn.executemany("INSERT INTO snapshots VALUES (?, ?, ?)", [
            (key, json.dumps({"messages": [_user(text)]}), ts) for key, (text, ts) in steps.items()])
    monkeypatch.setattr("sys.argv", ["scan_old_sessions.py"])
    asyncio.run(scan.main_async())
    rows = store.db.execute("SELECT object, valid_from > 0, valid_until IS NULL FROM beliefs WHERE "
                            "predicate IN ('lives_in', 'works_at') ORDER BY predicate, valid_from, ingested_at")
    assert list(map(tuple, rows)) == [("Paris", 1, 0), ("Porto", 1, 1), ("Zain", 0, 0), ("Initech", 0, 1)]
