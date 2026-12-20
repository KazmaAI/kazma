"""Offline vector/integrity check after a refused exact restoration and a healthy retry."""

from __future__ import annotations
from contextlib import closing
import sqlite3
import pytest
from dataclasses import replace
from types import SimpleNamespace

from tests import test_knowledge_sessions_interleave as h
from tests._as_request import in_space
from tests._module_stubs import stub_modules
from tests.test_knowledge_meaning_search import _chromadb_stub, _Client, _Embedder, vsg


@pytest.fixture
def w(tmp_path, monkeypatch):
    h._wire(monkeypatch)
    world = h._world(tmp_path, SimpleNamespace(name="sqlite", tenant="ninth"))
    assert not h._settled(world)  # C now present too
    world.target = world.b1
    world.scope = dict(tenant_id=world.tenant, library_id="docs", document_id=world.target.document_id)
    with in_space(world.tenant, h.OWNER):
        yield world


def snapshot(conn, path):
    with closing(sqlite3.connect(path)) as dst:
        conn.backup(dst)


def names(s, w):
    return {r.publication for r in s.repository.list_document_chunks(**w.scope)}


def tokens(s, w):
    return {row["publication"] for row in s.store.get_document_chunks(**w.scope)}


def search(s, w):
    return len(s.index.search_document_sync("Drainage", **w.scope))


def unindex(s, w):
    r = s.adapter.unindex_document(**w.scope, actor_id=h.OWNER)
    assert r.ok and not names(s, w) and not search(s, w), r


def rechunk(s):
    s.adapter._policy.initial = replace(s.adapter.config, indexing_chunk_tokens=6, indexing_overlap_tokens=1)


def audit(s, w):
    report = s.documents.reconcile_index(tenant_id=w.tenant)
    assert not report["failed"]
    return {
        k: len(report[k])
        for k in ("mismatched", "reindexed", "withdrawn", "taken_out", "extra", "pruned", "conflict")
        if report[k]
    }


class Local(_Embedder):
    def encode(self, text):
        return super().encode(text.lower().replace("dewatering", "drainage"))


@pytest.mark.parametrize("fail", ["healthy", "insert", "commit", "different_commit"])
def test_search_after_retry(w, monkeypatch, fail):
    older = w.run / "absent.db"
    with closing(h._Session(w, "create")) as a:
        unindex(a, w)
        snapshot(a.store._get_conn(), older)
        assert h._publish(a, w, w.target) == "indexed"
    w.knowledge = older
    monkeypatch.setenv("KAZMA_VECTOR_PATH", str(w.run / "vector_memory"))
    monkeypatch.setattr(vsg, "_CLIENTS", {})
    monkeypatch.setattr(_Client, "made", [])
    monkeypatch.setattr(_Client, "settings_seen", [])
    model = Local()
    monkeypatch.setattr(vsg, "get_encoder", lambda model_name=None: model)
    with stub_modules(_chromadb_stub()), closing(h._Session(w, "recover")) as a:
        a.index._vector_stores.clear()
        if fail == "different_commit":
            rechunk(a)
        rejected = []

        def once(op, name, *rest):
            target = (
                (sqlite3.SQLITE_INSERT, "document_chunks")
                if fail == "insert"
                else (sqlite3.SQLITE_TRANSACTION, "COMMIT")
            )
            if fail != "healthy" and not rejected and (op, name) == target:
                rejected.append(name)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        notes = []
        monkeypatch.setattr(a.documents.audit, "record", lambda **kw: notes.append(kw["action"]))
        monkeypatch.setattr(h.ingestion, "spaces_enforced", lambda: True)
        a.repository._conn.set_authorizer(once)
        try:
            first = a.documents.reconcile_index(tenant_id=w.tenant)
        finally:
            a.repository._conn.set_authorizer(None)
        assert len(rejected) == len(first["failed"]) == int(fail != "healthy")
        assert len(first["reindexed"]) == int(fail == "healthy")
        after = audit(a, w)
        assert not audit(a, w) and names(a, w) == tokens(a, w) and search(a, w) > 0

        def measure():
            hits = a.index.search_document_sync("dewatering", **w.scope)
            sem, lex = a.index._raw_layers("docs", "dewatering", 5, document_id=w.target.document_id)
            assert not lex and not hits.failed
            return len(sem), len(hits)

        before = measure()
        r = a.index.backfill_vectors(time_budget_s=30)
        recovered = measure()
        assert len(notes) == 1
        assert bool(after) == (fail != "healthy")
        assert recovered[1] > 0 and not r["failed"]
        assert before[1] > 0
