"""Every operator memory change leaves a trail and answers with a real status
(Memory audit M35, MEM-S11).

Found 2026-10-13: no memory mutation but undo logged or audited who did it
(a forget logged nothing on success); most routes answered 200 for every
failure, ``not_found`` included; ``invalidate_belief`` returned the
exception's own text to API clients through unlink.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    from kazma_core.memory import dual_write
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

    for var in ("KAZMA_MEMORY_ENFORCE_TENANT", "KAZMA_PRODUCTION", "KAZMA_MULTI_USER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    monkeypatch.setattr("kazma_core.memory.forget.chat_keys", lambda key, **_: [key] if key else [])
    monkeypatch.setattr("kazma_core.tenant_isolation.multi_user_or_production", lambda: False)
    db = sqlite3.connect(str(tmp_path / "memory_state.db"), check_same_thread=False)
    db.row_factory = sqlite3.Row
    ensure_primary_schema(db)
    db.execute("INSERT INTO entities (id, tenant_id, type, name) VALUES ('user', 'default', 'person', 'You')")
    db.commit()
    ops = sqlite3.connect(str(tmp_path / "memory_ops.db"))
    ensure_ops_schema(ops)
    ops.close()
    dual_write._reset_mirror()
    yield SimpleNamespace(db=db, mp=monkeypatch, dir=tmp_path)
    dual_write._reset_mirror()
    db.close()


def _app(*, recorder: bool = True):
    from fastapi import FastAPI
    from kazma_ui import memory_api
    from kazma_ui.routes_direct import register_direct_routes

    app = FastAPI()
    register_direct_routes(SimpleNamespace(app=app))
    if recorder:
        memory_api.mount_memory_api(app)
    else:
        app.include_router(memory_api.router)
    return app


def _all_routes(routes) -> list:
    """Every route, an included router's too (FastAPI 0.138 wraps those)."""
    out = []
    for route in routes:
        inner = getattr(route, "original_router", None)
        out.extend(_all_routes(inner.routes) if inner is not None else [route])
    return out


def _mutating_routes(app) -> list[tuple[str, str]]:
    out = []
    for route in _all_routes(app.routes):
        path = getattr(route, "path", "")
        if path.startswith("/api/memory"):
            out += [(m, path) for m in sorted(getattr(route, "methods", ()) or ())
                    if m in ("POST", "PUT", "PATCH", "DELETE")]
    return sorted(set(out))


def unrecorded(app, mp) -> list[str]:
    """Mutating memory routes whose request left no trail."""
    from fastapi.testclient import TestClient
    from kazma_ui import memory_actions

    seen: list[str] = []
    mp.setattr(memory_actions, "_record",
               lambda action, ids, status, headers, acted_in="", account="": seen.append(action))
    client = TestClient(app, raise_server_exceptions=False)
    missing = []
    for method, template in _mutating_routes(app):
        path = template
        for name in ("{entity_id}", "{belief_id}", "{episode_id}", "{summary_id}", "{chat_id}", "{task_id}",
                     "{token}", "{merge_id}", "{group_id}", "{node_id}", "{change_id}"):
            path = path.replace(name, "nope")
        seen.clear()
        client.request(method, path, json={})
        if f"{method} {template}" not in seen:
            missing.append(f"{method} {template}")
    return missing


def test_every_memory_mutation_is_recorded(mem):
    app = _app()
    assert len(_mutating_routes(app)) >= 25
    assert unrecorded(app, mem.mp) == []


def test_a_route_without_the_recorder_is_seen(mem):
    """Negative control: the same routes without the recorder mounted."""
    app = _app(recorder=False)
    assert unrecorded(app, mem.mp)


def _client():
    from fastapi.testclient import TestClient

    return TestClient(_app())


def test_failures_answer_real_status_codes(mem):
    c = _client()
    assert c.post("/api/memory/v2/episodes/nope/forget").status_code == 404
    assert c.delete("/api/memory/v2/entities/user").status_code == 409  # protected
    assert c.put("/api/memory/v2/profile", json={"about": 3}).status_code == 422
    r = c.put("/api/memory/v2/profile", json={"about": "I am Sara."})
    assert r.status_code == 200 and r.json()["ok"]


def test_a_change_leaves_an_audit_row_and_a_log_line_with_ids_never_values(mem, caplog):
    from kazma_core.memory.dual_write import mirror_episode

    eid = mirror_episode(session_id="chat-9", turn_number=1, user_text="my secret is zanzibar",
                         assistant_text="Noted.")
    caplog.set_level(logging.INFO, logger="kazma_ui.memory_actions")
    r = _client().post(f"/api/memory/v2/episodes/{eid}/forget")
    assert r.status_code == 200
    line = next(rec.getMessage() for rec in caplog.records if "operator action=" in rec.getMessage())
    assert "/forget" in line and eid in line and "status=200" in line and "zanzibar" not in line
    ops = sqlite3.connect(str(mem.dir / "memory_ops.db"))
    rows = ops.execute("SELECT target_id, actor, reason, state_before_json, state_after_json FROM memory_audit_log "
                       "WHERE event_type = 'operator_action'").fetchall()
    ops.close()
    assert rows and rows[0][0] == eid and rows[0][1] == "web:anon" and rows[0][3] is None and rows[0][4] is None
    assert "zanzibar" not in json.dumps(rows)


def test_the_actions_reach_the_metrics_page(mem):
    """The recorder's counter is exposed on /metrics (it was counted and
    read by nothing)."""
    from fastapi.testclient import TestClient
    from kazma_ui import memory_actions
    from kazma_ui.metrics import create_metrics_router

    mem.mp.setattr(memory_actions, "_COUNTS", memory_actions.Counter())
    app = _app()
    gateway = SimpleNamespace(metrics=SimpleNamespace(inbound_total=0, outbound_total=0, errors_total=0),
                              adapters={}, queue=SimpleNamespace(qsize=lambda: 0))
    app.include_router(create_metrics_router(gateway))
    c = TestClient(app)
    before = c.get("/metrics").text
    assert "kazma_memory_operator_actions_total" not in before  # nothing done yet
    c.post("/api/memory/v2/episodes/nope/forget")
    text = c.get("/metrics").text
    assert ('kazma_memory_operator_actions_total{action="POST /api/memory/v2/episodes/{episode_id}/forget"} 1'
            in text)


def test_an_invalidate_failure_carries_no_exception_text(mem):
    from kazma_core.memory.hygiene import invalidate_belief

    class _Broken:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("disk I/O error at /secret/path/memory_state.db")

        def close(self):
            pass

    out = invalidate_belief("b1", conn=_Broken())
    assert out["ok"] is False and "(ref: " in out["error"] and "/secret/path" not in out["error"]


def test_the_daily_digest_counts_the_forgets(tmp_path, monkeypatch):
    from kazma_core.observability import daily_digest

    ts = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    lines = [
        "[memory] operator action=POST_/api/memory/v2/episodes/{episode_id}/forget actor=web:admin:abcd1234 "
        "tenant=default ids=ep1 status=200",
        "[memory] operator action=POST_/api/memory/v2/summaries/{summary_id}/forget actor=web:admin:abcd1234 "
        "tenant=default ids=s1 status=200",
        "[memory] operator action=POST_/api/memory/v2/episodes/{episode_id}/forget actor=web:admin:abcd1234 "
        "tenant=default ids=nope status=404",
        "[memory] operator action=DELETE_/api/memory/v2/entities/{entity_id} actor=web:admin:abcd1234 "
        "tenant=default ids=e1 status=200",
    ]
    log = tmp_path / "kazma.log"
    log.write_text("\n".join(json.dumps({"timestamp": ts, "level": "INFO", "message": m}) for m in lines),
                   encoding="utf-8")
    guard = tmp_path / "guard.log"
    guard.write_text("", encoding="utf-8")
    monkeypatch.setenv("KAZMA_LOG_FILE", str(log))
    monkeypatch.setenv("KAZMA_GUARD_LOG", str(guard))
    text = daily_digest.build_digest()
    assert "memories forgotten from the Memory page: 2" in text, text


# ── Reads (2026-11, FA-275) ──────────────────────────────────────────────────


def _audit_rows(mem) -> int:
    conn = sqlite3.connect(str(mem.dir / "memory_ops.db"))
    try:
        return conn.execute("SELECT COUNT(*) FROM memory_audit_log").fetchone()[0]
    finally:
        conn.close()


def test_a_read_of_something_missing_answers_404_and_leaves_no_trail(mem):
    before = _audit_rows(mem)
    r = _client().get("/api/memory/v2/beliefs/b_missing")
    assert r.status_code == 404 and r.json() == {"ok": False, "error": "not_found"}
    assert _audit_rows(mem) == before


def test_negative_control_without_the_recorder_a_missing_read_is_200(mem):
    from fastapi.testclient import TestClient

    assert TestClient(_app(recorder=False)).get("/api/memory/v2/beliefs/b_missing").status_code == 200


def test_a_streamed_read_is_passed_on_unjudged():
    """An export streams; its first piece is not an answer to judge (a body
    that happens to start like a refusal stays 200)."""
    from fastapi import FastAPI
    from fastapi.responses import StreamingResponse
    from fastapi.testclient import TestClient
    from kazma_ui.memory_actions import MemoryActionRecorder

    app = FastAPI()

    @app.get("/api/memory/v2/stream-probe")
    def _probe():
        return StreamingResponse(iter([b'{"ok": false, "error": "not_found", ', b'"rows": []}']),
                                 media_type="application/json")

    app.add_middleware(MemoryActionRecorder)
    r = TestClient(app).get("/api/memory/v2/stream-probe")
    assert r.status_code == 200 and r.text == '{"ok": false, "error": "not_found", "rows": []}'


def _facts(mem, values, predicate="likes", start=1):
    mem.mp.setattr("kazma_core.memory.graph_backend.delete_belief_edge", lambda **_: False)
    mem.db.executemany("""INSERT INTO beliefs (id, tenant_id, subject, predicate, predicate_type, object, confidence,
           structural_importance, source_trust_weight, extraction_method, valid_from, ingested_at, embedding)
           VALUES (?, 'default', 'user', ?, 'set', ?, 1, 3, 1, 'user_explicit', ?, 1, X'AB')""",
           [(f"b{i}", predicate, value, i) for i, value in enumerate(values, start)])
    mem.db.commit()


@pytest.mark.parametrize(("predicate", "removed", "again", "live"), [
    ("works_at", ["Gulf Bank"], "Gulf Bank", ["b3"]),
    ("works_at", ["Gulf Bank"], "gulf_BANK", ["b3"]),
    ("works_at", ["Gulf Bank"], "Zain", ["b1", "b3"]),
    ("likes", ["قهوة"], "قَهْوة", ["b3"]),
    ("likes", ["tea"], "coffee", ["b1", "b3"]),
    ("lives_in", ["Kuwait"], "KUWAIT", ["b3"]),
    ("lives_in", ["Kuwait"], "Muscat", ["b3"]),
    ("works_at", ["Gulf Bank"], None, []),
    ("works_at", ["Gulf Bank", "Zain"], "gulf bank", ["b2", "b3"]),
])
def test_undo_counts_each_current_fact_once(mem, predicate, removed, again, live):
    from kazma_core.memory.forget import forget_fact

    _facts(mem, removed, predicate)
    client, base = _client(), "/api/memory/v2/"
    ids = [f"b{i + 1}" for i in range(len(removed))]
    token = client.post(base + "beliefs/invalidate-batch", json={"ids": ids}).json()["undo_token"]
    if again is None:
        assert forget_fact("b1", tenant_id="default")["ok"]
    else:
        _facts(mem, [again], predicate, 3)
    response = client.post(base + "undo/" + token).json()
    skipped = int(again is None or again == "Muscat")
    assert response["ok"] == (not skipped)
    assert response["result"] == {"restored": len(ids) - skipped, "skipped": skipped}
    rows = mem.db.execute("SELECT id FROM beliefs WHERE valid_until IS NULL AND invalidated_at IS NULL ORDER BY id")
    assert [r[0] for r in rows] == live


@pytest.mark.parametrize("predicate", ["likes", "works_at", "lives_in"])
def test_undo_edit_when_the_original_is_current_again(mem, predicate):
    _facts(mem, ["North Bay"], predicate)
    client, base = _client(), "/api/memory/v2/"
    token = client.patch(base + "beliefs/b1", json={"object": "East Bay"}).json()["undo_token"]
    _facts(mem, ["north_bay"], predicate, 2)
    assert client.post(base + "undo/" + token).json()["ok"]
    live = mem.db.execute("SELECT id, object FROM beliefs WHERE valid_until IS NULL AND invalidated_at IS NULL")
    assert list(map(tuple, live)) == [("b2", "north_bay")]


@pytest.mark.parametrize("way", ["remove", "edit"])
@pytest.mark.parametrize(("predicate", "days", "live"), [
    ("visited", ["2026-08-02", "2026-11-13"], ["b1", "b2"]),  # another visit, there before
    ("visited", ["", "2026-11-13"], ["b1", "b2"]),
    ("visited", [None, "2026-11-13", "2026-08-02"], ["b2", "b3"]),  # told since, another day
    ("visited", [None, "2026-11-13", "2026-11-13"], ["b3"]),  # told since, the same one
    ("likes", [None, "2019", ""], ["b2", "b3"]),  # told since, without the day it holds
    ("likes", [None, "", "2019"], ["b2", "b3"]),
    ("likes", [None, "2019", "2019"], ["b3"]),
    ("likes", [None, "", ""], ["b3"]),
])
def test_undo_never_drops_another_occasion(mem, way, predicate, days, live):
    def tell(n, day):
        _facts(mem, ["Rome"], predicate, n)
        meta = {"happened": predicate == "visited", "started": day} if day else {}
        mem.db.execute("UPDATE beliefs SET metadata_json=? WHERE id=?", (json.dumps(meta), f"b{n}"))
        mem.db.commit()

    for n, day in enumerate(days[:2], 1):
        if day is not None:
            tell(n, day)
    client, base = _client(), "/api/memory/v2/"
    if way == "remove":
        token = client.post(base + "beliefs/invalidate-batch", json={"ids": ["b2"]}).json()["undo_token"]
    else:
        token = client.patch(base + "beliefs/b2", json={"object": "Paris"}).json()["undo_token"]
    if days[2:]:
        tell(3, days[2])
    assert client.post(base + "undo/" + token).json()["ok"]
    rows = mem.db.execute("SELECT id, object FROM beliefs WHERE valid_until IS NULL AND invalidated_at IS NULL ORDER BY id")
    assert list(map(tuple, rows)) == [(b, "Rome") for b in live]


def test_memory_logs_counts_without_names(mem, caplog, monkeypatch):
    from kazma_core.memory import entity_key, entity_protection, entity_retire
    from kazma_ui import memory_api

    name = "private_person"

    def failed(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    async def restore():
        return {"restored": name}

    caplog.set_level(logging.INFO, logger=memory_api.__name__)
    token = memory_api.register_undo(restore, label=f"deleted entity {name}", kind="delete-entity")
    assert _client().post("/api/memory/v2/undo/" + token).json()["ok"]
    monkeypatch.setattr(entity_retire, "_is_plain_empty_shell", failed)
    assert entity_retire.retire_empty_entities(mem.db, [name, "other"], tenant_id="default") == []
    monkeypatch.setattr(entity_protection, "protection", failed)
    monkeypatch.setattr(entity_protection, "merge_refusal", failed)
    monkeypatch.setattr(entity_key, "entity_owner", failed)
    assert memory_api._protection(mem.db, name, "default") == "unknown"
    assert memory_api._merge_refusal(mem.db, name, "other", "default") == "unknown"
    assert memory_api._entity_owner(mem.db, name) is None
    messages = [m for m in caplog.messages if "undo delete-entity" in m or "could not check" in m]
    assert messages == ["[memory_api] undo delete-entity restored 1", "[entity_retire] could not check 2 entities"]
    assert name not in caplog.text
    causes = [str(r.exc_info[1]) for r in caplog.records if r.exc_info]
    assert causes == ["database is locked"] * 4  # what went wrong can still be found


@pytest.mark.parametrize("predicate", ["works_at", "active_project", "current_role", "lives_in"])
@pytest.mark.parametrize("jobs,homes", [(("Gulf Bank", "Zain"), ("Kuwait", "Muscat")), (("بنك الخليج", "زين"), ("الكويت", "مسقط"))])
@pytest.mark.parametrize("action,ids", [("edit", []), ("one", ["b2"]), ("both", ["b1", "b2"]), ("reverse", ["b2", "b1"]), ("first", ["b1"])])
def test_undo_beside_other_values(mem, predicate, jobs, homes, action, ids):
    c, base = _client(), "/api/memory/v2/"
    values = homes if predicate == "lives_in" else jobs
    _facts(mem, values, predicate)
    if predicate == "lives_in":
        mem.db.executemany("INSERT INTO entities (id,tenant_id,type,name) VALUES (?,'default','person',?)",
                           [("sara", "Sara"), ("ali", "Sara Ali")])
        mem.db.execute("UPDATE beliefs SET predicate_type='functional', subject=CASE id WHEN 'b1' THEN 'ali' ELSE 'sara' END")
        mem.db.commit()
        assert c.post(base + "entities/merge", json={"source_id": "ali", "target_id": "sara"}).json()["ok"]
    change = c.post(base + "beliefs/invalidate-batch", json={"ids": ids}) if ids else c.patch(base + "beliefs/b2", json={"object": "edited"})
    if action == "first" and predicate != "lives_in":
        _facts(mem, ["third"], predicate, 3)
        values += ("third",)
    undo = c.post(base + "undo/" + change.json()["undo_token"]).json()
    assert undo["ok"] and undo["result"] == ({"restored": len(ids), "skipped": 0} if ids else {"restored": "b2"}), undo
    assert [r[0] for r in mem.db.execute("SELECT object FROM beliefs WHERE valid_until IS NULL ORDER BY valid_from")] == list(values)


@pytest.mark.parametrize("lang,expected", [("en", "Skipped {skipped}."), ("ar", "عدد الحقائق التي لم تُستعد {skipped}.")])
def test_undo_skipped_count(lang, expected):
    from kazma_ui.i18n.catalog.memory import TRANSLATIONS
    assert TRANSLATIONS["memory.page.undo_skipped"][lang] == expected


@pytest.mark.parametrize("next_step", ["edit", "remove", "forget", "remove_forget", "batch", "mark", "direct", "newer", "chain", "list", "moved", "borrowed"])
def test_shown_fact(mem, next_step):
    from kazma_core.memory.forget import forget_fact
    from kazma_ui import memory_api
    mem.db.execute("INSERT INTO entities (id,tenant_id,type,name) VALUES ('tea','default','concept','Tea')")
    _facts(mem, ["saffron", "salt"] + (["rice"] if next_step == "chain" else []))
    c, base, url = _client(), "/api/memory/v2/", "/api/memory/v2/beliefs/b1"
    shown = c.get(url).json()["belief"]
    assert memory_api._UNDO_TTL_SECONDS == 60
    token = c.patch(url, json={"object": "cinnamon"}).json()["undo_token"]
    if next_step == "borrowed":
        from kazma_core.memory.hygiene import invalidate_belief
        assert not invalidate_belief("gone", conn=mem.db, version="x")["ok"] and not mem.db.in_transaction
        mem.db.row_factory = None
        result = invalidate_belief("b2", conn=mem.db, capture=True, remove_graph=False)
        assert result["ok"] and result["version"]
        return
    if next_step == "moved":
        assert c.patch(url, json={"predicate": "lives_in", "predicate_type": "functional"}).json()["ok"]
        undo = c.post(base + "beliefs/invalidate-batch", json={"ids": ["b1"]}).json()["undo_token"]
        assert c.patch(base + "beliefs/b2", json={"predicate": "lives_in", "predicate_type": "functional"}).json()["ok"]
        assert c.post(base + "undo/" + undo).json()["result"] == {"restored": 0, "skipped": 1}
        return
    if next_step in ("newer", "chain", "list"):
        assert c.post(url + "/invalidate").json()["ok"]
        if next_step == "list":
            mem.db.execute("""UPDATE beliefs SET metadata_json='{"closed_by":{"belief_id":"b2"}}' WHERE id='b1'""")
        else:
            mem.db.execute("UPDATE beliefs SET supersedes_id='b1', valid_until=? WHERE id='b2'", (2 if next_step == "chain" else None,))
            mem.db.execute("UPDATE beliefs SET supersedes_id='b2' WHERE id='b3'")
        mem.db.commit()
    if next_step in ("newer", "chain", "list", "mark"):
        r = c.post(url + "/invalidate", params={"version": shown["version"]}).json()
        assert not r["ok"] and r["code"] == "fact_changed" and r["current_id"] == {"chain": "b3", "mark": "b1"}.get(next_step, "b2")
        if next_step != "mark":
            return
        versions = {b["id"]: b["version"] for b in c.get(base + "beliefs").json()["beliefs"]}
        assert versions["b1"] != shown["version"]
        versions["b1"] = shown["version"]
        batch = base + "beliefs/invalidate-batch"
        assert c.post(batch, json={"ids": ["b1"], "versions": versions}).json()["code"] == "fact_changed"
        removed = c.post(batch, json={"ids": list(versions), "versions": versions}).json()
        assert removed["invalidated"] == 1 and c.get(url).json()["belief"]["valid_until"] is None
        return
    if next_step == "edit":
        assert c.patch(url, json={"object": "mint"}).json()["ok"]
    if next_step == "remove":
        assert c.post(url + "/invalidate").json()["ok"]
    if next_step in ("batch", "remove_forget"):
        token = c.post(base + "beliefs/invalidate-batch", json={"ids": ["b1", "b2"]}).json()["undo_token"]
        assert c.post(url + "/invalidate").json()["already"]
    if "forget" in next_step:
        assert forget_fact("b1", tenant_id="default")["ok"]
    elif next_step == "batch":
        mem.db.execute("UPDATE beliefs SET object='mint' WHERE id='b1'")
        mem.db.commit()
    elif next_step == "direct":
        mem.db.execute("UPDATE beliefs SET embedding=X'CD', embedding_model_version='other' WHERE id='b1'")
        mem.db.commit()
    r = c.post(base + "undo/" + token).json()
    value, end, vector, model = mem.db.execute("SELECT object, valid_until, embedding, embedding_model_version FROM beliefs WHERE id='b1'").fetchone()
    count = mem.db.execute("SELECT belief_count FROM entities WHERE id='user'").fetchone()[0]
    if next_step == "direct":
        assert r["ok"] and (value, vector, count) == ("saffron", b"\xab", 2) and model != "other"
        return
    if "forget" in next_step:
        export = c.get(base + "export")
        assert export.is_success and "saffron" not in export.text and "cinnamon" not in export.text and not value
    if next_step in ("batch", "remove_forget"):
        assert r["result"] == {"restored": 1, "skipped": 1} and end is not None
        assert count == 1 and mem.db.execute("SELECT valid_until FROM beliefs WHERE id='b2'").fetchone()[0] is None
    elif next_step == "edit":
        assert value == "mint"
    elif next_step == "remove":
        assert end is not None and value == "cinnamon"
    assert not r["ok"] and r["code"] == "undo_changed"
