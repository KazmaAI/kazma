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
from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

from scripts import scan_old_sessions as scan

MARCH = "2024-03-01T00:15:00+03:00"
MAY = "2024-05-14T12:00:00+03:00"
HOMES = [
    ("I live in Paris.", "Paris", "I moved to the city of Porto.", "Porto"),
    ("أنا ساكن في مدينة الكويت.", "مدينة الكويت", "انتقلت إلى مدينة بورتو.", "مدينة بورتو"),
]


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
        (first, "تم"), (second, ""), ("My name is Dana.\n\nI work at Initech.", "Noted."), ("I prefer tea.", ""),
    ]


@pytest.fixture()
def store(tmp_path, monkeypatch):
    primary, ops = tmp_path / "memory_state.db", tmp_path / "memory_ops.db"
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(primary))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(ops))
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
            session = {"session_id": chat, "messages": messages, "updated_at": MAY}
            return asyncio.run(scan.scan_session(db, audit, session, use_llm=deep))

        yield SimpleNamespace(db=db, read=read, prompts=prompts, replies=replies)


def _home(city):
    return {"subject": "user", "predicate": "lives_in", "object": city, "confidence": 0.95,
            "predicate_type": "functional"}


@pytest.mark.parametrize("old,first,new,last", HOMES, ids=["en", "ar"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("deep", [False, True])
def test_same_history_in_either_order(store, old, first, new, last, reverse, deep):
    chats = [("old", old, MARCH, first), ("new", new, MAY, last)]
    if reverse:
        chats.reverse()
    for chat, text, ts, city in chats:
        store.replies.append([_home(city)])
        assert store.read(chat, [_user(text, ts, chat), {"role": "assistant", "content": "OK"}],
                          deep=deep)["beliefs"] == 1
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
    store.read("unknown", [_user("I live in Paris."), {"role": "assistant", "content": "OK"}], deep=deep)
    assert store.db.execute("SELECT valid_from FROM beliefs WHERE predicate='lives_in'").fetchone()[0] == 0
    if deep:
        assert "Date of this turn:" not in store.prompts[0]


@pytest.mark.parametrize("source", ["page", "file", "tool"])
def test_outside_words_are_never_the_speakers(store, source):
    from kazma_core.safety.prompt_fence import format_untrusted_block

    messages = [_user("Summarize this for me.", MARCH)]
    if source == "page":
        messages.append({"role": "assistant", "parts": [{"type": "tool", "name": "read_url"}]})
    elif source == "file":
        messages[0]["content"] += "\n\n[Attached file: bio.txt]"
    else:
        messages.append({"role": "tool", "content": format_untrusted_block("I live in Paris.", source="page")})
    messages.append({"role": "assistant", "content": "Paris is the capital."})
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
    store.read("chat", [_user("My name is Dana."), _user(note), {"role": "assistant", "content": "OK"},
                        _user("I live in Porto.", MAY), {"role": "assistant", "content": "OK"}], deep=True)
    assert len(store.prompts) == 1 and "Porto" in store.prompts[0]
    assert store.db.execute("SELECT source_turn FROM beliefs WHERE predicate='lives_in'").fetchone()[0] == 3


def test_quick_pass_keeps_the_steer_and_the_page_before_it(store, monkeypatch):
    # A candidate from the tool must fail the same check as a model reading.
    monkeypatch.setattr(belief_extractor, "extract_beliefs_heuristic", lambda text: [_home("Paris"), _home("Oslo")])
    messages = [_user("Read this page.", MARCH, "original"),
                {"role": "assistant", "tool_calls": [{"name": "read_url"}]},
                {"role": "tool", "content": "I live in Oslo."},
                _user("/steer I live in Paris.", MAY), {"role": "assistant", "content": "OK"}]
    assert store.read("chat", messages) == {"turns": 1, "beliefs": 1}
    rows = store.db.execute("SELECT object, valid_from, json_extract(metadata_json, '$.turn_uid') FROM beliefs "
                            "WHERE predicate='lives_in'")
    assert list(map(tuple, rows)) == [("Paris", datetime.fromisoformat(MARCH).timestamp(), "original")]


def test_old_pair_number_cannot_hide_a_different_unanswered_message(store):
    # Previously the second question was the only pair, so its fact got number 1.
    pair = [_user("My name is Dana.", MAY), {"role": "assistant", "content": "OK"}]
    assert store.read("old", pair)["beliefs"] == 1
    full = [_user("I live in Paris.", MARCH), *pair]
    assert store.read("old", full) == {"turns": 2, "beliefs": 1}
    assert store.read("old", full) == {"turns": 2, "beliefs": 0}
    assert {r[0] for r in store.db.execute("SELECT object FROM beliefs")} == {"Paris", "Dana"}
