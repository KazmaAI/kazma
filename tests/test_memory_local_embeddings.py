"""Only eligible memories reach the active embedding service."""
from __future__ import annotations

import ast
import asyncio
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from kazma_core.background import background_tasks
from kazma_core.config_store import get_config_store
from kazma_core.memory import (
    belief_extractor, belief_mutation, consolidator, dual_write, embedder, entity_resolution, local_model,
    passages, reembed, swarm_bridge, text_fill, topic_rollups, topic_summaries, worker_bootstrap,
)
from kazma_core.memory.embedder import encode_text_to_blob
from tests.test_memory_every_turn import _with_the_pool_full
from tests.test_memory_local_model import _answered, _process, models  # noqa: F401
from tests.test_memory_queue_retries import mem  # noqa: F401

HOME, CLOUD = "home:alpha", "https://public.example"
SECRET, PUBLIC = "حديقة البنفسج", "Tulip garden"


class Recorder(embedder.OpenAICompatibleEmbedder):
    def encode(self, text):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        self.calls.append(text)
        return [0.5, 0.5]

    def encode_batch(self, texts):
        return [self.encode(t) for t in texts]


@pytest.fixture
def service(mem, monkeypatch):
    remote = Recorder(CLOUD, "", "fake", 2)
    remote.calls, remote.mode, remote.shared = [], "off", remote
    for name in ("get_embedder", "held_embedder"):
        monkeypatch.setattr(embedder, name, lambda: remote.shared)
    monkeypatch.setattr(embedder, "encode_text_to_blob", encode_text_to_blob)
    monkeypatch.setattr(embedder, "get_embedding_model_name", lambda: "fake")
    monkeypatch.setattr(embedder, "get_embedding_dim", lambda: 2)
    monkeypatch.setattr(embedder, "pending_model_switch", lambda: None)
    monkeypatch.setattr("kazma_core.memory.recall._summaries_enabled", lambda: True)
    original = get_config_store().get
    def read(key, *args, **kwargs):
        if key != "safety.cloud_when_local_unavailable":
            return original(key, *args, **kwargs)
        if remote.mode == "unreadable":
            raise sqlite3.OperationalError("offline")
        return remote.mode == "on"

    monkeypatch.setattr(get_config_store(), "get", read)
    return remote


def test_queued_turn(mem, service, monkeypatch, models):
    monkeypatch.setattr(consolidator, "_remembered", type(consolidator._remembered)())
    cloud, home, registry = models
    state = _answered(monkeypatch, cloud, home)
    registry.get_client_by_provider.return_value = home
    _with_the_pool_full(lambda: consolidator.remember_turn(state))
    assert _process() == _process() == 1
    assert mem.db.execute("SELECT local_model FROM episodes").fetchone()[0] == HOME
    assert mem.db.execute("SELECT count(*) FROM beliefs").fetchone()[0]
    assert service.calls == []
    assert reembed.repair_unsearchable_vectors(mem.db, embedder=service)["remaining"] == 0
    assert service.calls == []

def seed(db, word, mark):
    db.execute("INSERT INTO episodes(id,session_id,turn_number,user_text,assistant_text,created_at,local_model) "
               "VALUES (?,?,1,?,?,?,?)", (word, word, word, word, 1 + bool(mark), mark))
    db.commit()


@pytest.mark.parametrize("path", ["episode", "passage", "fill", "swarm", "fact", "names", "week", "month"])
@pytest.mark.parametrize("mode", ["off", "on", "lan", "process", "unreadable"])
def test_writers(mem, service, monkeypatch, path, mode):
    db = mem.db
    service.mode = mode
    if mode == "lan":
        service._base_url = "http://192.168.1.7/v1"
    if mode == "process":
        service.shared = Mock(encode=service.encode)
    for word, mark in ((SECRET, HOME), (PUBLIC, "")):
        if path == "episode":
            assert dual_write.mirror_episode(session_id=word, turn_number=1, user_text=word, metadata={"local_model": mark})
            assert dual_write.mirror_episode(session_id=word, turn_number=1, user_text=word)
            continue
        if path == "swarm":
            assert swarm_bridge._insert_episode(db, session_id=word, turn_number=1, user_text=word, summary_text="",
                                                source="swarm_result", importance=3, metadata={"local_model": mark})
            continue
        seed(db, word, mark)
        if path == "passage":
            monkeypatch.setattr(passages, "in_use", lambda: True)
            passages.write_passages(db, word)
        if path == "fill":
            row = db.execute("SELECT * FROM episodes WHERE id=?", (word,)).fetchone()
            text_fill._write_vector(db, row, word, word, word)
        if path == "fact":
            belief_mutation.mutate_belief(db, "user", "likes", word, predicate_type="set",
                                          source_session=word, source_turn=1, private=True)
        if path == "names":
            belief_extractor._apply_beliefs_to_v2(
                [dict(subject=word, predicate="located_in", object=word, confidence=0.9, importance=3)],
                db, mem.ops, session_id=word, turn=1, user_text=word)
        if path in ("week", "month"):
            turn = topic_summaries._Turn(word, word, 1, word, "", local_model=mark)
            sid = topic_summaries._store(db, tenant_id="default", period_key=word, start=0, end=2,
                                         turns=[turn], title="Week", summary=word, model="m")
            assert sid
            if path == "month":
                updated = db.execute("SELECT updated_at FROM memory_summaries WHERE id=?", (sid,)).fetchone()[0]
                topic_rollups._mark_rebuild(db, tenant_id="default", level="month", rollup_id=word,
                                            key=word, start=0, end=3, parts=[sid], now=2)
                assert topic_rollups._store(db, word, "default", {sid: updated}, title="Month",
                                            summary=word, model="m", level="month", local_model=mark)
    db.commit()
    if path == "names":
        entity_resolution.repair_entity_name_vectors(db)
    if path in ("week", "month"):
        topic_summaries._reembed(db)
    calls = [c.lower().replace("_", " ") for c in service.calls if path != "month" or c.startswith("Month")]
    assert any(PUBLIC.lower() in c for c in calls), calls
    assert any(SECRET in c for c in calls) == (mode in ("on", "lan", "process")), calls


@pytest.mark.parametrize("rebuild", [False, True])
def test_repair(mem, service, monkeypatch, rebuild):
    db = mem.db
    publish = Mock()
    monkeypatch.setattr("kazma_core.memory.vector_write.index_remotely", publish)
    for word, mark in ((SECRET, HOME), (PUBLIC, "")):
        seed(db, word, mark)
        db.execute("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,source_session,source_turn,"
                   "valid_from,ingested_at) VALUES (?,'user','likes','set',?,?,1,1,1)", (word, word, word))
    seed(db, "old", HOME)
    db.execute("UPDATE episodes SET embedding=x'01020304', embedding_model_version='older' WHERE id='old'")
    db.execute("""INSERT INTO beliefs(id,subject,predicate,predicate_type,object,metadata_json,valid_from,ingested_at)
                  VALUES ('own','user','likes','set',?,'{"local_model":"home:alpha"}',1,1)""", (SECRET,))
    db.commit()
    out = reembed.rebuild_embeddings() if rebuild else reembed.repair_unsearchable_vectors(db, embedder=service, batch=1)
    if not rebuild:
        assert out["remaining"] == 0
    assert not any(SECRET in c for c in service.calls), service.calls
    assert out["episodes"] == out["beliefs"] == 1
    assert reembed.rebuild_counts("fake", 2) == {"episodes": 2, "beliefs": 2}  # what a local model would read
    assert db.execute("SELECT 1 FROM episodes_fts WHERE episodes_fts MATCH 'البنفسج'").fetchone()
    assert reembed.vector_repair_counts(db)["beliefs"] == dict(searchable=1, pending=0, local_only=2, total=3)
    assert db.execute("SELECT hex(embedding) FROM episodes WHERE id='old'").fetchone()[0] == "01020304"
    assert [c.args[0] for c in publish.call_args_list] == [PUBLIC, PUBLIC]
    service._base_url = "http://localhost" if rebuild else CLOUD
    service.mode = "off" if rebuild else "on"
    out = reembed.repair_unsearchable_vectors(db, embedder=service)
    assert out == {"episodes": 2, "beliefs": 2, "remaining": 0}


def test_source_indexes(mem, service):
    seed(mem.db, SECRET, HOME)
    mem.db.execute("""UPDATE episodes SET metadata_json='{"turn_uid":"uid"}'""")
    sql = """WITH RECURSIVE seq(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM seq WHERE i<50000),
             beliefs AS (SELECT CASE WHEN i%2 THEN '{"turn_uid":"uid"}' ELSE '{}' END AS metadata_json,
             'default' AS tenant_id, ? AS source_session, 1 AS source_turn FROM seq)
             SELECT count(*) FROM beliefs WHERE 1""" + local_model.embedding_filter("beliefs", service)
    plan = str([r[3] for r in mem.db.execute("EXPLAIN QUERY PLAN " + sql, (SECRET,))])
    assert "idx_episodes_uid" in plan and "idx_episodes_session_turn" in plan, plan
    assert mem.db.execute(sql, (SECRET,)).fetchone()[0] == 0
    assert mem.db.execute(sql, (PUBLIC,)).fetchone()[0] == 25000


def test_the_sweep_follows_the_switch(mem, service):
    seed(mem.db, SECRET, HOME)
    for service.mode, seen in ("off", 0), ("off", 0), ("on", 1):
        worker_bootstrap._repair_memory_vectors()
        assert service.calls.count(SECRET) == seen


async def test_evolution_off_loop(service):
    before = background_tasks()
    swarm_bridge.log_evolution_v2("worker", "task", SECRET, PUBLIC)
    await asyncio.gather(*(background_tasks() - before))
    assert service.calls


def test_gateway(models):
    _, home, registry = models
    registry.get_client_by_provider.return_value = home

    def target():
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return CLOUD, "", True

    home._egress_target = target
    with pytest.raises(local_model.WaitForLocal):
        asyncio.run(local_model.read_turn(HOME, lambda client: client.chat()))
    home.chat.assert_not_awaited()


def unchecked(source, module):
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = {c: ast.unparse(c.func).split(".")[-1] for c in ast.walk(fn) if isinstance(c, ast.Call)}
        for c, name in names.items():
            if name == "encode_vector" and any(k.arg == "local_model" for k in c.keywords):
                continue
            if name == "encode_text_to_blob" and {"may_embed", "embedding_filter"}.intersection(names.values()):
                continue
            if name == "encode" and (not c.args or isinstance(c.args[0], ast.Constant)):
                continue  # str.encode
            if name in {"encode", "encode_batch", "encode_vector", "encode_text_to_blob"}:
                yield module, fn.name, name


def test_stored_text_gate():
    # Raw encoders, dimension probe and the two SQL-filtered repair loops.
    allowed = {("vector_write", "encode_vector", "encode"), ("reembed", "_embed", "encode"),
               ("reembed", "_reencode_row", "encode_vector")}
    assert list(unchecked("def save(row): encode_vector(row.text)", "new"))
    for p in Path(local_model.__file__).parent.rglob("*.py"):
        if p.stem.startswith("benchmark") or p.stem in {"eval_golden", "recall", "vector_store_global", "embedder"}:
            continue  # synthetic inputs, live queries, Knowledge and encoder implementations
        assert not set(unchecked(p.read_text(encoding="utf-8"), p.stem)) - allowed, p
