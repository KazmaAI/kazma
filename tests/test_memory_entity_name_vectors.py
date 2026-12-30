"""Entity resolution queries stored name vectors; an extraction embeds only
the names it resolves, however many entities the tenant has (Memory audit
M18, MEM-R08).

Found 2026-10-13: every extraction that wrote a fact embedded every entity
name of the tenant to compare against (93 names, seconds of CPU a turn on the
live install), and past 4,096 names the embedder's short-text cache thrashed,
so every name was a model call every time.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
import struct
from types import SimpleNamespace

import pytest
from kazma_core.memory import entity_resolution as er
from kazma_core.memory.entity_retire import retire_empty_entities
from kazma_core.memory.worker_bootstrap import _handle_entity_merge_sync


class _Embedder:
    """Deterministic unit vectors; "acme corp" and "acme corporation" share one."""

    dim = 8

    def __init__(self):
        self.calls: list[str] = []

    def encode(self, text: str) -> list[float]:
        self.calls.append(text)
        key = "acme" if text.lower().startswith("acme") else text.lower()
        raw = hashlib.sha256(key.encode()).digest()[:8]
        vec = [b - 127.5 for b in raw]
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec]


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    emb = _Embedder()
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: emb)
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedding_model_name", lambda: "fake-8")
    db = sqlite3.connect(str(tmp_path / "memory_state.db"), check_same_thread=False)
    db.row_factory = sqlite3.Row
    ensure_primary_schema(db)
    ops = sqlite3.connect(str(tmp_path / "memory_ops.db"), check_same_thread=False)
    ensure_ops_schema(ops)
    yield SimpleNamespace(db=db, ops=ops, emb=emb, mp=monkeypatch)
    ops.close()
    db.close()


def _entities(mem, n: int, *, vectors: bool = True) -> None:
    rows = []
    for i in range(n):
        name = f"thing {i}"
        blob = struct.pack("8f", *mem.emb.encode(name)) if vectors else None
        rows.append((f"thing_{i}", "t", "concept", name, "[]", blob, "fake-8" if vectors else None))
    mem.db.executemany(
        "INSERT INTO entities (id, tenant_id, type, name, aliases_json, embedding, embedding_model_version) "
        "VALUES (?,?,?,?,?,?,?)", rows)
    mem.db.commit()
    mem.emb.calls.clear()


def _extract(mem) -> list[str]:
    from kazma_core.memory.belief_extractor import _apply_beliefs_to_v2

    _apply_beliefs_to_v2(
        [{"subject": "acme corporation", "predicate": "located_in", "predicate_type": "functional",
          "object": "lisbon", "confidence": 0.9, "importance": 3}],
        mem.db, mem.ops, tenant_id="t", now=1000.0)
    return list(mem.emb.calls)


@pytest.mark.parametrize("n", [60, 6000])
def test_an_extraction_embeds_the_same_at_60_and_6000_entities(mem, n):
    _entities(mem, n)
    calls = _extract(mem)
    assert not [c for c in calls if c.startswith("thing ")], "an unneeded name was embedded"
    # The subject, the object, the fact and its hub link -- whatever the entity count.
    assert sorted(calls) == sorted(["acme corporation", "lisbon", "acme_corporation located_in lisbon",
                                    "user related_to acme_corporation"])


def test_the_old_candidate_scan_grew_with_the_entities(mem):
    """Negative control: the old pre-pass embedded every name."""
    from kazma_core.memory.embedder import encode_text_to_blob

    def old_gather(tenant: str) -> dict:
        return {r["id"]: encode_text_to_blob(r["name"]) for r in
                mem.db.execute("SELECT id, name FROM entities WHERE tenant_id = ?", (tenant,))}

    _entities(mem, 60, vectors=False)
    old_gather("t")
    assert len(mem.emb.calls) == 60


@pytest.mark.parametrize(("new", "held"), [("Hamad", "Hamed"), ("حمد", "حامد")])
@pytest.mark.parametrize("kind", ["concept", "person"])
def test_similar_names_wait_for_a_person(mem, new, held, kind):
    db = mem.db
    er.resolve_entity(db, held, entity_type=kind, tenant_id="t", query_vector=struct.pack("ff", 1, 0))
    vector = struct.pack("ff", .995, math.sqrt(1 - .995**2))
    for turn in range(11):
        out = er.resolve_entity(db, new, entity_type=kind, tenant_id="t", query_vector=vector)
        assert out["canonical_id"] == er.slug(new)
        assert out["action"] == ("exact_match" if turn else "quarantined")
    [row] = er.list_pending_merges(db, tenant_id="t")
    assert row["confidence"] == pytest.approx(.90)
    assert _handle_entity_merge_sync({"merge_id": row["id"], "tenant_id": "t"})
    assert er.list_pending_merges(db, tenant_id="t") == [row]
    assert all(er.canonical_entity_id(db, er.slug(n), tenant_id="t") == er.slug(n) for n in (new, held))
    assert db.execute("SELECT count(*) FROM entity_merges").fetchone()[0] == 1


@pytest.mark.parametrize("refused", [True, False])
def test_one_proposal_in_either_order(mem, refused):
    db = mem.db
    for name in ("Hamed", "Hamad"):
        er.resolve_entity(db, name, tenant_id="t")
    er._quarantine_merge(db, "hamad", "hamed", "t", .1, tier="tier2_vector")
    [row] = er.list_pending_merges(db, tenant_id="t")
    if refused:
        assert er.decide_entity_merge(db, row["id"], approve=False, tenant_id="t")["ok"]
    er._quarantine_merge(db, "hamed", "hamad", "t", .01, tier="tier2_vector")
    assert er.list_pending_merges(db, tenant_id="t") == ([] if refused else [row])
    assert db.execute("SELECT count(*) FROM entity_merges").fetchone()[0] == 1
    assert retire_empty_entities(db, ["hamad"], tenant_id="t") == ["hamad"]  # it held no fact: gone with its row
    assert not db.execute("SELECT 1 FROM entity_merges").fetchall()


def test_facts_follow_a_name_that_was_joined_meanwhile(mem):
    for name, x in (("Hamed", 0), ("Hamad", .10), ("Hammad", .19)):
        er.resolve_entity(mem.db, name, tenant_id="t", query_vector=struct.pack("ff", math.cos(x), math.sin(x)))
    mem.db.execute("INSERT INTO beliefs(id,tenant_id,subject,predicate,predicate_type,object,valid_from,ingested_at) "
                   "VALUES ('x','t','hammad','likes','set','tea',1,1)")
    for row in reversed(er.list_pending_merges(mem.db)):  # Hamad into Hamed, then Hammad into Hamad
        assert er.decide_entity_merge(mem.db, row["id"], approve=True)["ok"]
    assert mem.db.execute("SELECT subject FROM beliefs").fetchone()[0] == "hamed"


def test_exact_spelling_and_exact_queue_entry(mem):
    er.resolve_entity(mem.db, "أحمد", tenant_id="t")
    assert er.resolve_entity(mem.db, "احمد", tenant_id="t") == {"action": "exact_match", "canonical_id": "أحمد"}
    assert not er.list_pending_merges(mem.db)
    er.resolve_entity(mem.db, "Ahmad", tenant_id="t")
    er._quarantine_merge(mem.db, "ahmad", "أحمد", "t", 0, tier="tier1_exact")
    [row] = er.list_pending_merges(mem.db)
    assert _handle_entity_merge_sync({"merge_id": row["id"], "tenant_id": "t"})
    assert er.canonical_entity_id(mem.db, "ahmad", tenant_id="t") == "أحمد"


@pytest.mark.parametrize("action", ["approve", "reject", "changed", "protected"])
def test_review_two_people(mem, action):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_ui.memory_api import mount_memory_api
    from kazma_ui.routes_direct.memory import register_memory_routes

    app = FastAPI()
    register_memory_routes(SimpleNamespace(app=app))
    mount_memory_api(app)
    client = TestClient(app)
    db = mem.db
    for name in ("Hamed", "Hamad"):
        er.resolve_entity(db, name, entity_type="person", query_vector=struct.pack("ff", 1, 0))
    db.execute("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,valid_from,ingested_at) "
               "VALUES ('x','hamad','knows','set','hamed',1,1),('y','hamed','knows','set','Hamad',1,1)")
    db.commit()
    path = "/api/memory/v2/entity-merges"
    [row] = client.get(path).json()["merges"]
    assert (row["source_name"], row["target_name"]) == ("Hamad", "Hamed")
    url = path + "/" + row["id"]
    assert not client.post(url, json={}).json()["ok"]
    if action == "protected":
        db.execute("UPDATE entities SET is_protected=1 WHERE id='hamad'")
        db.commit()
    result = client.post(url, json={"action": "reject" if action == "reject" else "approve"}).json()
    assert result["ok"] == (action != "protected")
    assert client.get(path).json()["total"] == int(action == "protected")
    facts = "SELECT subject,object FROM beliefs ORDER BY id"
    if action in ("approve", "changed"):
        assert er.canonical_entity_id(db, "hamad") == "hamed"
        assert [tuple(r) for r in db.execute(facts)] == [("hamed", "hamed")] * 2
        if action == "changed":
            db.execute("UPDATE beliefs SET object='elsewhere' WHERE id='y'")
            db.commit()
        undo = client.post("/api/memory/v2/undo/" + result["undo_token"]).json()
        if action == "changed":
            assert not undo["ok"] and db.execute(facts).fetchall()[1][1] == "elsewhere"
            return
        assert undo["ok"]
    assert er.canonical_entity_id(db, "hamad") == "hamad"
    assert [tuple(r) for r in db.execute(facts)] == [("hamad", "hamed"), ("hamed", "Hamad")]
    assert er.alias_hash("Hamad") not in db.execute("SELECT aliases_json FROM entities WHERE id='hamed'").fetchone()[0]


def test_a_name_resolves_onto_an_entity_by_its_stored_vector(mem):
    from kazma_core.memory.entity_resolution import resolve_entity

    def vec(text: str) -> bytes:
        return struct.pack("8f", *mem.emb.encode(text))

    first = resolve_entity(mem.db, "Acme Corp", tenant_id="t", query_vector=vec("acme corp"))
    assert first["action"] == "create"
    assert mem.db.execute("SELECT embedding IS NOT NULL FROM entities WHERE id = ?",
                          (first["canonical_id"],)).fetchone()[0]
    second = resolve_entity(mem.db, "Acme Corporation", tenant_id="t", query_vector=vec("acme corporation"))
    assert second == {"canonical_id": "acme_corporation", "action": "quarantined"}
    assert mem.db.execute("SELECT target_entity_id FROM entity_merges").fetchone()[0] == first["canonical_id"]
    other = resolve_entity(mem.db, "Lisbon", tenant_id="t", query_vector=vec("lisbon"))
    assert other["action"] == "create"  # far from Acme: a new entity


def test_vector_repair_stores_the_names_that_have_none(mem):
    from kazma_core.memory.entity_resolution import repair_entity_name_vectors

    _entities(mem, 5, vectors=False)
    assert repair_entity_name_vectors(mem.db) == 5
    assert mem.db.execute("SELECT COUNT(*) FROM entities WHERE embedding IS NULL").fetchone()[0] == 0
    assert repair_entity_name_vectors(mem.db) == 0
    # With no embedder it stops at once and leaves them for the next pass.
    mem.db.execute("UPDATE entities SET embedding = NULL")
    mem.db.commit()
    mem.mp.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    assert repair_entity_name_vectors(mem.db) == 0
