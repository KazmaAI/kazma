"""Summary jobs, vector repair and archival use current memory."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from contextlib import closing

import pytest

from kazma_core.memory import embedder, macro_sleep, task_queue, topic_rollups
from kazma_core.memory import topic_summaries as ts
from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

TEXT = "The new garden opens in May. تفتح الحديقة الجديدة في مايو."


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr("kazma_core.paths._project_root", tmp_path)
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    for kind in ("state", "ops"):
        monkeypatch.setenv(f"KAZMA_MEMORY_{kind.upper()}_DB", str(tmp_path / f"memory_{kind}.db"))
    monkeypatch.setattr(embedder, "get_embedding_model_name", lambda: "test")
    monkeypatch.setattr(embedder, "encode_text_to_blob", lambda text: None)
    with closing(sqlite3.connect(tmp_path / "memory_ops.db")) as ops:
        ensure_ops_schema(ops)
    with closing(sqlite3.connect(tmp_path / "memory_state.db")) as conn:
        conn.row_factory = sqlite3.Row
        ensure_primary_schema(conn)
        yield conn


def _week(db):
    key, start, end = ts._week_of(time.time() - 21 * 86400)
    db.executemany(
        "INSERT INTO episodes (id, tenant_id, session_id, turn_number, user_text, assistant_text, "
        "tier, created_at) VALUES (?, 'default', ?, ?, ?, ?, 'episodic', ?)",
        [(f"{chat}{i}", chat, i, f"{chat} garden design stage {i}", TEXT, start + i * 60)
         for chat in ("east", "west") for i in range(1, 6)])
    db.commit()
    return "default", key, start, end


async def _answer(messages):
    return json.dumps({"title": "Garden", "summary": TEXT})


@pytest.mark.parametrize("kind", ["week", "rebuild", "month"])
@pytest.mark.parametrize("pause", ["queued", "answer", "embedding"])
def test_jobs_resume_on_the_sweep(db, tmp_path, kind, pause, monkeypatch):
    def switch(enabled):
        (tmp_path / "kazma.yaml").write_text(f"memory:\n  v2:\n    summaries_enabled: {enabled}\n")
        assert ts._config()["enabled"] is enabled

    week = _week(db)
    now = time.time()
    assert ts.queue_due_work(now=now)["weeks"] == 1
    worker = task_queue._MemoryWorker()

    def run(chat):
        task, = worker._claim_batch()
        payload = json.loads(task["payload_json"])
        job = ts.summarize_period if task["task_type"] == "topic_summaries" else ts.rebuild_summary
        assert asyncio.run(job(**payload, chat=chat))
        worker._ack(task, success=True, error=None)

    if kind == "week":
        db.execute("UPDATE memory_summary_periods SET attempts=?", (ts._MAX_PERIOD_ATTEMPTS,))
    else:
        run(_answer)
        if kind == "rebuild":
            ts.on_turns_forgotten(db, ["east1"])
        else:
            # The week's own month is due too once it has ended, on the first days of the next one.
            monkeypatch.setattr(topic_rollups, "_plan_months", lambda *args, **kwargs: 0)
            parts = [r[0] for r in db.execute("SELECT id FROM memory_summaries")]
            topic_rollups._mark_rebuild(db, tenant_id="default", level="month", rollup_id="monthly",
                                       key="2026-06", start=week[2], end=week[3], parts=parts, now=now)
        db.commit()
        assert ts.queue_due_work(now=now)["rebuilds"] == 1
    db.commit()

    def rows():
        return db.execute("SELECT id, status, title, summary_text FROM memory_summaries ORDER BY id").fetchall()

    calls = []

    async def chat(messages):
        calls.append(messages)
        if pause == "answer":
            switch(False)
        return await _answer(messages)

    def encode(text):
        if pause == "embedding":
            switch(False)

    monkeypatch.setattr(embedder, "encode_text_to_blob", encode)
    before = rows()
    switch(pause != "queued")
    run(chat)
    assert len(calls) == int(pause != "queued")
    assert rows() == before
    switch(True)
    monkeypatch.setattr(embedder, "encode_text_to_blob", lambda text: None)
    queued = ts.queue_due_work(now=now + max(ts._REQUEUE_AFTER_S, ts._REBUILD_REQUEUE_S) + 1)
    assert queued["weeks" if kind == "week" else "rebuilds"] == 1
    run(_answer)
    assert rows() != before and all(r["status"] == "active" for r in rows())


def test_week_paused_only_at_write(db, tmp_path, monkeypatch):
    _week(db)
    now = time.time()
    assert ts.queue_due_work(now=now)["weeks"] == 1
    worker = task_queue._MemoryWorker()
    task, = worker._claim_batch()
    store = ts._store
    def pause(*args, **kwargs):
        path = tmp_path / "kazma.yaml"
        path.write_text("memory:\n  v2:\n    summaries_enabled: false\n")
        try:
            return store(*args, **kwargs)
        finally:
            path.write_text("memory:\n  v2:\n    summaries_enabled: true\n")
    with monkeypatch.context() as patch:
        patch.setattr(ts, "_store", pause)
        assert asyncio.run(ts.summarize_period(**json.loads(task["payload_json"]), chat=_answer))
    worker._ack(task, success=True, error=None)
    assert ts.queue_due_work(now=now + ts._REQUEUE_AFTER_S + 1)["weeks"] == 1
    retry, = worker._claim_batch()
    assert asyncio.run(ts.summarize_period(**json.loads(retry["payload_json"]), chat=_answer))
    assert db.execute("SELECT count(*) FROM memory_summaries WHERE status='active'").fetchone()[0] == 2


def test_summary_switch_reads_just_its_setting(db, tmp_path, monkeypatch):
    from kazma_core.memory import config, recall

    monkeypatch.setattr(config, "_read_store_overlay", lambda: pytest.fail("unrelated settings"))
    for enabled in (True, False):
        (tmp_path / "kazma.yaml").write_text(f"memory:\n  v2:\n    summaries_enabled: {enabled}\n")
        assert recall._summaries_enabled() is enabled


def test_repair_waits_for_summaries(db, tmp_path, monkeypatch):
    assert asyncio.run(ts.summarize_period(*_week(db), chat=_answer))
    def encode(text):
        (tmp_path / "kazma.yaml").write_text("memory:\n  v2:\n    summaries_enabled: false\n")
        return text.encode()
    monkeypatch.setattr(embedder, "encode_text_to_blob", encode)
    assert ts._reembed(db) == 0
    (tmp_path / "kazma.yaml").write_text("memory:\n  v2:\n    summaries_enabled: true\n")
    monkeypatch.setattr(embedder, "encode_text_to_blob", str.encode)
    assert ts._reembed(db) == 2


def test_vectors_follow_the_current_summary(db, monkeypatch):
    assert asyncio.run(ts.summarize_period(*_week(db), chat=_answer))
    first, second = [r[0] for r in db.execute("SELECT id FROM memory_summaries")]
    calls = []

    async def revised(messages):
        return json.dumps({"title": "Park", "summary": TEXT})

    def encode(text):
        assert not db.in_transaction
        if text.startswith("Park"):
            return None
        if not calls:
            ts.forget_summary(first, tenant_id="default", journal=False)
            with closing(ts._open()) as other:
                other.execute("UPDATE memory_summaries SET status='rebuild' WHERE id=?", (second,))
                other.commit()
            assert asyncio.run(ts.rebuild_summary(second, chat=revised))
        calls.append(text)
        return b"garden"

    monkeypatch.setattr(embedder, "encode_text_to_blob", encode)
    assert ts._reembed(db) == 0
    assert not db.execute("SELECT id FROM memory_summaries WHERE embedding IS NOT NULL").fetchall()
    monkeypatch.setattr(embedder, "encode_text_to_blob", str.encode)
    assert ts._reembed(db) == 1
    assert db.execute("SELECT embedding FROM memory_summaries WHERE id=?", (second,)).fetchone()[0] == (
        "Park\n" + TEXT).encode()


def test_entity_repair_uses_current_name(db, monkeypatch):
    from kazma_core.memory.entity_resolution import repair_entity_name_vectors

    db.execute("INSERT INTO entities (id, tenant_id, type, name) VALUES ('e','default','concept',?)", (TEXT,))
    db.commit()

    def encode(text):
        with closing(ts._open()) as other:
            other.execute("UPDATE entities SET name='Park حديقة' WHERE id='e'")
            other.commit()
        return b"garden"

    monkeypatch.setattr(embedder, "encode_text_to_blob", encode)
    assert repair_entity_name_vectors(db) == 0
    assert db.execute("SELECT embedding FROM entities").fetchone()[0] is None


def test_linked_archive(db):
    db.execute("PRAGMA foreign_keys=ON")
    for i in range(4):
        db.execute("INSERT INTO beliefs (id,tenant_id,subject,predicate,predicate_type,object,confidence,"
                   "structural_importance,source_trust_weight,valid_from,valid_until,ingested_at,supersedes_id) "
                   "VALUES (?, 'default','user','city','functional',?,1,2,1,1,?,1,?)",
                   (str(i), TEXT, 2 if i < 3 else None, str(i - 1) if i else None))
    db.commit()
    assert macro_sleep.run_macro_sleep(db, cfg={}, tenant_id="default")["archived_beliefs"] == 3


def test_archive_moves_only_unchanged_expired_facts(db, tmp_path):
    db.executemany(
        "INSERT INTO beliefs (id, tenant_id, subject, predicate, predicate_type, object, confidence, "
        "structural_importance, source_trust_weight, valid_from, valid_until, ingested_at, invalidated_at) "
        "VALUES (?, 'default', 'user', 'plans', 'functional', ?, 0.9, 2, 0.5, 1, 2, 1, 2)",
        [(key, TEXT) for key in ("forget", "correct", "renew", "move")])
    db.commit()
    expected = dict(db.execute(
        "SELECT tenant_id, agent_id, visibility, subject, predicate, predicate_type, object, confidence, "
        "structural_importance, source_trust_weight, valid_from, valid_until, ingested_at, invalidated_at, "
        "supersedes_id, source_session, source_turn, extraction_method, embedding_model_version, metadata_json "
        "FROM beliefs WHERE id='move'").fetchone())
    changed = []

    def between(sql):
        if sql.startswith("BEGIN") and not changed:
            with closing(sqlite3.connect(tmp_path / "memory_state.db")) as other:
                other.execute("DELETE FROM beliefs WHERE id='forget'")
                other.execute("UPDATE beliefs SET object='June يونيو' WHERE id='correct'")
                other.execute("UPDATE beliefs SET valid_until=NULL, invalidated_at=NULL WHERE id='renew'")
                other.commit()
            changed.append(True)

    db.set_trace_callback(between)
    stats = macro_sleep.run_macro_sleep(db, cfg={}, tenant_id="default")
    db.set_trace_callback(None)
    assert changed and stats["archived_beliefs"] == 1
    assert dict(db.execute("SELECT id, object FROM beliefs")) == {"correct": "June يونيو", "renew": TEXT}
    row, = db.execute("SELECT id, original_belief_json FROM beliefs_archive")
    assert row[0] == "move" and json.loads(row[1]) == expected
