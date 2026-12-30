"""Words stay as written, and a converted memory stays in its source space."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kazma_core.memory import backfill_v2 as backfill
from kazma_core.observability import llm_ledger
from kazma_core.spaces import identity, space_move as move


def test_bundle_words(tmp_path, monkeypatch):
    from kazma_core.spaces import people
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID
    from tests._space_world import A, own_install, plant_world
    from tests.test_space_bundle_round_trip import PASSWORD, TARGET_KEY
    from tests.test_space_move_review import _a_thread, _clone, _rows

    bundle = tmp_path / "move.zip"
    code = "member_count = 0  # أنا ساكن في شارع رقم 0"
    text = '{"author":"owner","subject":"member_owner"}'
    name = "member_owner.txt"
    with monkeypatch.context() as patch, contextmanager(plant_world)(patch, tmp_path / "source"):
        (move._space_folders(A)["space"] / "files" / name).write_text(code, encoding="utf-8")
        chat = _clone("chat_sessions.db", "sessions", "session_id", {
            "thread_id": _a_thread(), "title": name, "messages": json.dumps([
                {"role": "user", "author": OWNER_ACCOUNT_ID, "content": text}])})
        fact = _clone("memory_state.db", "beliefs", "id", {
            "subject": "member_owner", "object": code, "metadata_json": '{"said_by":"owner"}'})
        move.export_bundle(A, bundle, PASSWORD, by=OWNER_ACCOUNT_ID)
    with own_install(monkeypatch, tmp_path / "target", vault_key=TARGET_KEY):
        owner = people.create_person("mover", "a-long-enough-password", by=OWNER_ACCOUNT_ID)["id"]
        move.import_bundle(bundle, PASSWORD, owner=owner, by=OWNER_ACCOUNT_ID)
        assert (move._space_folders(A)["space"] / "files" / name).read_text(encoding="utf-8") == code
        moved, = _rows("chat_sessions.db", "sessions", "session_id = ?", (chat["session_id"],))
        assert moved["title"] == name
        assert json.loads(moved["messages"]) == [{"role": "user", "author": owner, "content": text}]
        kept, = _rows("memory_state.db", "beliefs", "id = ?", (fact["id"],))
        assert (kept["subject"], kept["object"]) == ("member_" + owner, code)
        assert json.loads(kept["metadata_json"])["said_by"] == owner


def test_metadata_slots():
    incoming = move._Import("old", "new", {"here"})
    for store, table, field in (("swarm_tasks.db", "swarm_tasks", "asker"),
                                ("x_publications.db", "x_operations", "booker"), ("", "the vault", "stored_by")):
        rule = move.MOVE_RULES[store, table] if store else move.MoveRule("moves")
        meta = {field: "old", "author": "old", "custom": {"author": "here"}}
        raw = json.dumps(meta)
        incoming.check_row(rule, {"metadata": raw}, table)
        key = move._column_key(rule, table, "metadata")
        assert json.loads(move._rewrite(raw, incoming.swap, key)[1]) == {**meta, field: "new"}
        with pytest.raises(move.SpaceMoveRefused):
            incoming.check_row(rule, {"metadata": json.dumps({field: "here"})}, table)


@pytest.mark.parametrize("text", [
    "member_count = 0  # أنا ساكن في شارع رقم 0", "member_old says hello", "member_gone",
    ' {"author":"old"}', '{"author":"old", "said_by":"here"}', "member_count.py", "old",
])
def test_opaque_words(tmp_path, text):
    export = move._Export("s", "old", {"old", "gone"}, lambda: 0)
    incoming = move._Import("old", "new", {"here"})
    for key in ("user_text", "assistant_text", "filename", "content", "about"):
        assert move._rewrite(text, export.swap, key) == (False, text)
        assert move._rewrite(text, incoming.swap, key) == (False, text)
        incoming.check_row(move.MoveRule("moves"), {key: text}, "episodes")
    user = {"author": "old", "asker": "here"}
    message = {"author": "old", "content": text, "parts": [{"payload": {"asker": "old", "args": user}}]}
    for key, value in (("messages", [message]), ("payload", {"messages": [message]})):
        raw = json.dumps(value)
        incoming.check_row(move.MoveRule("moves"), {key: raw}, "sessions" if key == "messages" else "spool")
        changed = json.loads(move._rewrite(raw, incoming.swap, key)[1])
        msg = (changed if key == "messages" else changed["messages"])[0]
        assert msg == {**message, "author": "new", "parts": [{"payload": {"asker": "new", "args": user}}]}
    turn = {"messages": [message], "scratchpad": user}
    state = {"channel_values": {**turn, "__start__": turn}}
    for walk in (move._rewrite_state, move._rewrite):
        values = walk(state, incoming.swap)[1]["channel_values"]
        for part in (values, values["__start__"]):
            assert part["scratchpad"] == user and part["messages"][0] == msg


def test_fact_slots(tmp_path):
    export = move._Export("s", "old", {"old", "gone"}, lambda: 0)
    incoming = move._Import("old", "new", {"here"})
    text = "member_count = 0  # أنا ساكن في شارع رقم 0"
    edited = {"said_by": "gone", "subject": "member_old", "predicate": "member_gone", "object": text}
    meta = json.dumps({"said_by": "gone", "fact_text": '{"author":"old"}', "note": {"author": "here"},
                       "operator_edit": {"at": 1, "previous": edited},
                       "not_again": [["member_gone", "member_gone", "member_old"]]})
    for table in ("beliefs", "beliefs_archive"):
        rule = move.MOVE_RULES["memory_state.db", table]

        def row(**fields):
            return fields if table == "beliefs" else {"original_belief_json": json.dumps(fields)}

        fact = row(subject="member_old", object=text, metadata_json=meta)
        assert export.keeps(rule, fact)
        for field in ("subject", "object"):
            foreign = row(**{field: "member_gone"})
            assert not export.keeps(rule, foreign)
            with pytest.raises(move.SpaceMoveRefused, match="another member"):
                incoming.check_row(rule, foreign, table)
        sent = {k: move._rewrite(v, export.swap, k)[1] for k, v in fact.items()}
        incoming.check_row(rule, sent, table)
        got = {k: move._rewrite(v, incoming.swap, k)[1] for k, v in sent.items()}
        if table == "beliefs_archive":
            got = json.loads(got["original_belief_json"])
        assert (got["subject"], got["object"]) == ("member_new", text)
        edit = {"at": 1, "previous": {**edited, "said_by": identity.DEPARTED_ACCOUNT, "subject": "member_new"}}
        assert json.loads(got["metadata_json"]) == {**json.loads(meta), "said_by": identity.DEPARTED_ACCOUNT,
                                                    "operator_edit": edit,
                                                    "not_again": [["member_departed", "member_gone", "member_new"]]}
        for bad in ({"said_by": "here"}, {"operator_edit": {"previous": {"said_by": "here"}}}):
            with pytest.raises(move.SpaceMoveRefused, match="person of this install"):
                incoming.check_row(rule, row(metadata_json=json.dumps(bad)), table)
    rule, table = move.MOVE_RULES["memory_state.db", "memory_changes"], "memory_changes"
    change = {"subject": "nadia", "predicate": "member_gone", "old_value": "member_gone", "new_value": "member_old"}
    for walk, want in ((export, {"old_value": "member_departed"}), (incoming, {"new_value": "member_new"})):
        change = {k: move._rewrite(v, walk.swap, move._column_key(rule, table, k))[1] for k, v in change.items()}
        assert change == {**change, **want, "predicate": "member_gone"}
    incoming.check_row(rule, {"old_value": text}, table)
    with pytest.raises(move.SpaceMoveRefused, match="another member"):
        incoming.check_row(rule, {"old_value": "member_here"}, table)


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    from tests._memory_plant import open_mem

    monkeypatch.setenv("KAZMA_FTS5_PATH", str(tmp_path / "memory.db"))
    monkeypatch.setenv("KAZMA_KNOWLEDGE_GRAPH_DB", str(tmp_path / "knowledge_graph.db"))
    yield from open_mem(tmp_path, monkeypatch)


def test_chunks_resume(legacy, monkeypatch):
    with closing(sqlite3.connect(legacy.dir / "knowledge_graph.db")) as db, db:
        db.execute("CREATE TABLE kg_nodes(id TEXT PRIMARY KEY, entity_type TEXT, label TEXT, content TEXT, tenant_id TEXT)")
        db.executemany("INSERT INTO kg_nodes VALUES (?, 'memory_chunk', '', ?, ?)",
                       [("a", "My name is Omar", "A"), ("b", "اسمي خالد", "team-b")])
    real = backfill._extract_pred_from_text

    def interrupt(text):
        if text == "اسمي خالد":
            raise InterruptedError
        return real(text)

    with monkeypatch.context() as patch:
        patch.setattr(backfill, "_extract_pred_from_text", interrupt)
        with pytest.raises(InterruptedError):
            backfill.run_backfill(extract_beliefs=False)
    assert backfill.run_backfill(extract_beliefs=False)["graph"]["beliefs_inserted"] == 1
    assert backfill.run_backfill(extract_beliefs=False)["graph"]["beliefs_inserted"] == 0
    assert dict(legacy.db.execute("SELECT object, tenant_id FROM beliefs")) == {"Omar": "A", "خالد": "team-b"}


def test_unknown_space(legacy):
    path = legacy.dir / "knowledge_graph.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE kg_nodes(id TEXT, entity_type TEXT, label TEXT, content TEXT, tenant_id TEXT)")
        db.executemany("INSERT INTO kg_nodes VALUES (?, 'memory_chunk', ?, 'My name is Omar', ?)",
                       [("lost", "unknown", "bad/id"), ("a", "Alice", "a"), ("b", "Bob", "b"), ("old", "Omar", None)])
        db.execute("CREATE TABLE kg_edges(id TEXT, source_id TEXT, target_id TEXT, relation_type TEXT, tenant_id TEXT)")
        db.executemany("INSERT INTO kg_edges VALUES (?, ?, ?, 'knows', ?)",
                       [("blank", "old", "a", ""), ("mixed", "a", "b", "a"), ("bad", "a", "a", "bad/id")])
    stats = backfill.run_backfill(extract_beliefs=False)["graph"]
    assert stats["quarantined"] == 2 and set(stats["quarantined_rows"]) == {"kg_nodes:lost", "kg_edges:bad"}
    assert stats["no_space_named"] == 2 and stats["entities_inserted"] == 3
    # Another space's node goes by its id, never its label.
    assert set(map(tuple, legacy.db.execute("SELECT tenant_id, subject, object FROM beliefs WHERE predicate = 'knows'"))
               ) == {("default", "omar", "a"), ("a", "alice", "b")}
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT content FROM kg_nodes WHERE id='lost'").fetchone() == ("My name is Omar",)
        assert db.execute("SELECT count(*) FROM kg_edges").fetchone() == (3,)


def test_model_batches(legacy, monkeypatch):
    with closing(sqlite3.connect(legacy.dir / "memory.db")) as db, db:
        db.execute("CREATE TABLE memories(id TEXT, content TEXT, tenant_id TEXT)")
        db.executemany("INSERT INTO memories VALUES (?, ?, ?)", [
            ("a", "I like apricots", "A"), ("b", "أحب البرتقال", "b"), ("old", "I like figs", None),
            ("bad", "I like cherries", "bad/id")])
    batches = []

    def chat(messages, **kw):
        text = messages[-1]["content"]
        batches.append(text)
        obj, = (word for word in ("apricots", "البرتقال", "figs") if word in text)
        return json.dumps({"beliefs": [{"predicate": "likes", "object": obj}]})

    client = SimpleNamespace(chat=AsyncMock(side_effect=chat))
    monkeypatch.setattr(backfill, "_backfill_client", lambda: client)
    monkeypatch.setattr(llm_ledger, "arecord_llm_call", AsyncMock())
    stats = backfill.run_backfill()["memories"]
    assert len(batches) == 3 and not any("cherries" in t for t in batches)
    assert stats["quarantined_rows"] == ["memories:bad"] and stats["no_space_named"] == 1
    assert stats["episodes_inserted"] == stats["beliefs_extracted"] == 3
    assert backfill.run_backfill()["memories"]["beliefs_extracted"] == 0
    assert len(batches) == 3
    assert dict(legacy.db.execute("SELECT object, tenant_id FROM beliefs")) == {
        "apricots": "A", "البرتقال": "b", "figs": "default"}
