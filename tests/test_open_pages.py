"""Read the open pages twice against private, two-space stores."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kazma_core.runs.adapters import research
from kazma_core.tools import research_session as rs
from kazma_ui.research_panel.routes import create_research_router

from tests.test_memory_routes_tenant_scope import _fresh, memory_client  # noqa: F401


def _round(db, monkeypatch, read):
    """Inspect the actual SELECTs, including reconciliation and filtered totals."""
    read()
    queries = []
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(queries.append)
        return conn

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", traced)
        answer = read()
    plans = [row[3] for query in queries if query.strip().startswith("SELECT")
             for row in db.execute("EXPLAIN QUERY PLAN " + query)]
    assert plans
    return answer, " ".join(plans)


def test_quality(memory_client, monkeypatch):  # noqa: F811
    from functools import partial
    read = partial(memory_client.client.get, "/api/memory/v2/quality")
    with closing(sqlite3.connect(_fresh(memory_client, "quality") / "memory_state.db")) as db:
        with db:
            db.executemany("INSERT INTO episodes(id,tenant_id,session_id,turn_number,created_at,embedding) "
                           "VALUES (?,'alpha','s',?,1,zeroblob(3072))", [(str(i), i) for i in range(10000)])
            db.execute("UPDATE episodes SET embedding=x'00' WHERE tenant_id='beta'")
        response, plan = _round(db, monkeypatch, read)
        assert "embedded=10000/10001" in response.text
        with db:
            db.execute("UPDATE episodes SET embedding=NULL WHERE id='0'")
        assert "embedded=9999/10001" in read().text
        assert "idx_episodes_embedded" in plan


def test_graph(memory_client, monkeypatch):  # noqa: F811
    def read(revision=""):
        return memory_client.client.get("/api/memory/v2/graph", params={"revision": revision})

    with closing(sqlite3.connect(_fresh(memory_client, "graph") / "memory_state.db")) as db:
        with db:
            db.executemany("INSERT INTO entities(id,tenant_id,type,name) VALUES (?,'alpha','concept','Thing')",
                           [(str(i),) for i in range(4130)])
        rev = read().json().get("revision", "")
        with db:
            db.execute("UPDATE entities SET name='Changed' WHERE tenant_id='beta'")
        same, plan = _round(db, monkeypatch, lambda: read(rev))
        assert same.json() == {"unchanged": True, "revision": rev}
        assert "beliefs" not in plan and "entities" not in plan
        for sql, text in [
            ("UPDATE entities SET name='أليس' WHERE id='alice'", "أليس"),
            ("UPDATE beliefs SET object='Madrid' WHERE id='alpha_b1'", "Madrid"),
            ("INSERT INTO graph_associations(id,tenant_id,group_root,member,created_at) "
             "VALUES ('g','alpha','alice','alice_pet',1)", "group_root"),
        ]:
            with db:
                db.execute(sql)
            changed = read(rev)
            assert text in changed.text and changed.json() == read().json()
            rev = changed.json()["revision"]
        with db:
            db.execute("DELETE FROM graph_associations WHERE id='g'")
        assert read(rev).json()["groups"] == []


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "_db_path", lambda: tmp_path / "research.db")
    monkeypatch.setattr(rs, "_spaces_shown", lambda: ("alpha",))
    with closing(rs._conn()) as db:
        with db:
            db.executemany("INSERT INTO research_sessions(id,topic,tenant_id,status,summary,created_at,updated_at) "
                           "VALUES (?, 'بحث Research', ?, 'done', ?, ?, ?)",
                           [(f"rs_{i}", "alpha" if i < 200 else "beta", "x" * 24000, i, i) for i in range(250)])
        yield db


def test_research_cards(history, monkeypatch):
    app = FastAPI()
    app.include_router(create_research_router())
    get = TestClient(app).get
    url = "/api/research/sessions?kind=research&limit=30"
    full = get(url).json()
    response, plan = _round(history, monkeypatch, lambda: get(url + "&cards=true"))
    cards = response.json()
    assert cards["total"] == full["total"] == 200 and cards["next_cursor"] == full["next_cursor"]
    for card, row in zip(cards["sessions"], full["sessions"], strict=True):
        assert card == {k: row[k] for k in card} and "summary" not in card
        assert card["topic"] == "بحث Research" and card["status"] == "done"
    with history:
        history.execute("UPDATE research_sessions SET depth='chat',meta_json='{\"results\":7}' WHERE id='rs_199'")
    assert get(url + "&cards=true").json()["total"] == 199
    assert get("/api/research/sessions?kind=search&cards=true").json()["sessions"][0]["meta"] == {"results": 7}
    assert "SCAN research_sessions" not in plan


def test_runs(history, monkeypatch):
    monkeypatch.setattr(research, "_monitor_since", dict)
    with history:
        history.execute("UPDATE research_sessions SET status='running' WHERE id='rs_1'")
    runs, plan = _round(history, monkeypatch, lambda: research.SESSIONS._read(250, 1))
    assert [(r.native_id, r.space) for r in runs] == [("rs_249", "beta"), ("rs_1", "alpha")]
    with history:
        history.execute("UPDATE research_sessions SET status='done' WHERE id='rs_1'")
    assert research.SESSIONS._read(250, 1) == runs[:1]
    assert "SCAN research_sessions" not in plan
