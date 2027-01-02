"""Lifecycle failures surface above DEBUG and in health; the nightly export
reports what failed and is a portable, whole snapshot (Memory audits M20 and
M30: MEM-L10, MEM-L15).

Found 2026-10-13: vector repair and recovery reported a locked database as
"nothing to do"; the schedulers ignored a refused enqueue (a broken
``memory_ops.db`` stopped macro sleep, backups and reconsolidation while
health showed an empty queue); the export swallowed failures and counted
done; health had no queue ages and no last success; the export wrote vectors
as Python ``b'...'`` literals and only the newest 20,000 audit rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace

import pytest
from kazma_core.memory.v2_health import build_v2_health


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    db = sqlite3.connect(str(tmp_path / "memory_state.db"), check_same_thread=False)
    db.row_factory = sqlite3.Row
    ensure_primary_schema(db)
    ops = sqlite3.connect(str(tmp_path / "memory_ops.db"), check_same_thread=False)
    ops.row_factory = sqlite3.Row
    ensure_ops_schema(ops)
    yield SimpleNamespace(db=db, ops=ops, mp=monkeypatch, dir=tmp_path)
    ops.close()
    db.close()


@pytest.mark.parametrize("job,later,covered", [
    ("native_pg_offsite", "native_pg_backup", True),
    ("native_pg_backup", "native_pg_offsite", False),
    *((job, job, True) for job in ("native_pg_offsite", "native_pg_backup", "native_backup",
                                  "restic_maintenance", "connector_health", "universal_backup",
                                  "nightly_export", "macro_sleep", "global_reconsolidation")),
    *((job, job, False) for job in ("post_turn_memory", "micro_consolidation", "turn_lesson",
                                    "entity_merge", "topic_summaries", "topic_summary_rebuild")),
])
def test_later_run(mem, job, later, covered):
    from kazma_core.memory import task_queue, v2_health

    mem.mp.setattr("kazma_core.memory.config.memory_v2_enabled", lambda: True)
    mem.mp.setattr("kazma_core.memory.consolidator.get_post_turn_metrics", lambda: {})

    def add(at, kind, status, tenant="a"):
        mem.ops.execute("INSERT INTO memory_task_queue(id,task_type,status,created_at,updated_at,payload_json) "
                        "VALUES (?,?,?,0,?,?)", (str(at), kind, status, at,
                                                json.dumps({"tenant_id": tenant, "turn_id": str(at)})))
        mem.ops.commit()

    add(1, later, "completed")
    add(2, job, "failed")
    add(3, later, "skipped")
    add(4, later, "incomplete")
    add(5, later, "completed", "b")
    before = v2_health.build_v2_health()
    assert (before["queue"]["failed"], before["page_state"], before["status"]) == (1, "attention", "DEGRADED")
    assert before["queue"]["failed_job"] == job
    add(6, later, "completed")
    for _ in range(2):
        h = v2_health.build_v2_health()
        assert h["queue"]["failed"] == int(not covered)
        assert h["page_state"] == ("working" if covered else "attention")
        assert h["status"] == ("ACTIVE" if covered else "DEGRADED")
        assert task_queue.queue_failures(mem.ops)["2"] == (job, covered)
        task_queue.purge_completed_tasks()
    assert task_queue.retry_failed_task("2")
    mem.ops.execute("UPDATE memory_task_queue SET status='failed' WHERE id='2'")
    assert task_queue.queue_failures(mem.ops)["2"] == (job, False)


@pytest.mark.parametrize("cause", ["embedder_unavailable", "sweep_failing", "memory_incident",
                                    "database_unavailable", "writes_failing", "post_turn_errors", "paused",
                                    "not_started", "status_unknown_desc"])
def test_memory_page_cause(mem, cause):
    from kazma_core.memory import v2_health
    from kazma_ui.i18n import TRANSLATIONS

    mem.mp.setattr("kazma_core.memory.config.memory_v2_enabled", lambda: cause != "paused")
    mem.mp.setattr("kazma_core.memory.embedder.embedder_health",
                   lambda: {"state": "open" if cause == "embedder_unavailable" else "not_loaded"})
    mem.mp.setattr("kazma_core.memory.worker_bootstrap.sweep_health",
                   lambda: {"repair": {"consecutive_failures": 3 if cause == "sweep_failing" else 2}})
    mem.mp.setattr("kazma_core.memory.quality_watch.open_incidents", lambda: ["slow"] if cause == "memory_incident" else [])
    mem.mp.setattr("kazma_core.memory.consolidator.get_post_turn_metrics",
                   lambda: {"mirror_fail": 3} if cause == "writes_failing" else {"last_error": "x"})
    if cause == "database_unavailable":
        mem.mp.setattr("kazma_core.memory.schema_v2.ensure_primary_schema", _locked)
    if cause == "not_started":  # a new install, before its first conversation
        mem.mp.setattr("kazma_core.paths.primary_memory_db", lambda: str(mem.dir / "absent"))
    if cause == "status_unknown_desc":
        mem.mp.setattr("kazma_core.memory.schema_v2.ensure_ops_schema", _locked)
    h = v2_health.build_v2_health()
    assert h["page_reason"] == cause
    assert h["page_state"] == {"post_turn_errors": "attention", "status_unknown_desc": "attention",
                               "not_started": "working"}.get(cause, "limited")
    for key in (cause, "working", "attention", "limited", "dead_letters", "done_since"):
        words = TRANSLATIONS[{"paused": "memory.console.v2_off_desc", "not_started": "memory.console.v2_no_db"}.get(
            key, "memory.page." + key)]
        assert words["en"] and any("\u0600" <= c <= "\u06ff" for c in words["ar"])


def test_queue_retains_covered_rows_and_links_to_the_open_one(mem):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_core.runs.adapters.memory_queue import ADAPTER
    from kazma_ui.routes_direct.memory import register_memory_routes

    app = FastAPI()
    register_memory_routes(SimpleNamespace(app=app))
    client = TestClient(app)
    mem.ops.executemany("INSERT INTO memory_task_queue(id,task_type,status,created_at,updated_at,payload_json) "
                        "VALUES (?,?,?,0,?,'{}')", [("a", "native_pg_offsite", "failed", 10),
                                                   ("b", "macro_sleep", "failed", 9),
                                                   ("c", "native_pg_backup", "completed", 10)])
    mem.ops.commit()
    url = "/api/memory/v2/queue"
    same_time = client.get(url + "?status=failed").json()["tasks"]
    assert same_time[0]["id"] == "a" and not same_time[0]["done_since"]
    mem.ops.execute("UPDATE memory_task_queue SET updated_at=11 WHERE id='c'")
    mem.ops.commit()
    tasks = client.get(url + "?status=failed").json()["tasks"]
    assert [(r["id"], r["done_since"]) for r in tasks] == [("b", False), ("a", True)]
    assert [r.native_id for r in ADAPTER._read(12, 12)] == ["b"]
    assert client.post(url + "/clear-failed").json()["ok"]
    assert not client.get(url + "?status=failed").json()["tasks"]


def test_optional_copy_and_recovered_writes(mem):
    from kazma_core.memory import graph_backend, graph_sync, task_queue, v2_health
    from kazma_ui.i18n import TRANSLATIONS

    mem.mp.setattr(graph_backend, "_neo4j_driver_installed", lambda: True)
    cfg = {"graph": {"provider": "neo4j", "url": "bolt://unused"}}
    for state, label in (("in_sync", "current"), ("behind", "waiting"), ("unreachable", "unreachable")):
        mem.mp.setattr(graph_sync, "_STATE", {"status": state})
        cap = graph_backend.graph_capability(cfg)
        assert cap["copy_state"] == label and "primary" not in cap["detail"]
    jobs = task_queue.INSTALL_TASKS | task_queue.TENANT_TASKS | task_queue.ROW_NAMED_TASKS.keys()
    for key in (["memory.page.job." + job for job in jobs] +
                ["settings.copy_current", "settings.copy_waiting", "settings.copy_unreachable", "settings.memory_neo4j_hint"]):
        words = TRANSLATIONS[key]
        assert words["en"] and any("\u0600" <= c <= "\u06ff" for c in words["ar"])
    mem.mp.setattr("kazma_core.memory.config.memory_v2_enabled", lambda: True)
    mem.mp.setattr("kazma_core.memory.worker_bootstrap.sweep_health",
                   lambda: {"memory graph sync": {"consecutive_failures": 3}})
    mem.mp.setattr("kazma_core.memory.consolidator.get_post_turn_metrics",
                   lambda: {"mirror_fail": 4, "last_error": "old", "last_ok_at": 2, "last_error_at": 1})
    assert v2_health.build_v2_health()["page_state"] == "working"


def _locked(*a, **k):
    raise sqlite3.OperationalError("database is locked")


# ── M20: a locked database is a failure the runner sees ───────────────────


def test_a_locked_database_reaches_the_runner(mem):
    from kazma_core.memory import reembed, rehydrate

    mem.mp.setattr(reembed, "repair_unsearchable_vectors", _locked)
    with pytest.raises(sqlite3.OperationalError):
        reembed.run_vector_repair_pass()
    mem.mp.setattr(rehydrate, "_rehydrate_erased", _locked)
    with pytest.raises(sqlite3.OperationalError):
        rehydrate.run_rehydrate_pass()


def test_a_missing_schema_is_still_nothing_to_do(mem):
    """Negative control: "no such table" (a fresh install) stays quiet."""
    from kazma_core.memory import reembed

    def fresh(*a, **k):
        raise sqlite3.OperationalError("no such table: episodes")

    mem.mp.setattr(reembed, "repair_unsearchable_vectors", fresh)
    assert reembed.run_vector_repair_pass() == {"episodes": 0, "beliefs": 0, "remaining": 0}


def test_the_runner_warns_from_the_third_busy_pass_and_records_each(mem, caplog):
    from kazma_core.memory import worker_bootstrap as wb

    mem.mp.setattr(wb, "_SWEEP_STATE", {})
    caplog.set_level(logging.INFO, logger="kazma_core.memory.worker_bootstrap")

    def warnings() -> int:
        return sum(1 for r in caplog.records if r.levelno >= logging.WARNING and "probe sweep" in r.getMessage())

    for _ in range(2):
        asyncio.run(wb._run_sweeps((("probe sweep", _locked),)))
    assert warnings() == 0 and wb.sweep_health()["probe sweep"]["consecutive_failures"] == 2
    asyncio.run(wb._run_sweeps((("probe sweep", _locked),)))
    assert warnings() == 1
    asyncio.run(wb._run_sweeps((("probe sweep", lambda: None),)))
    state = wb.sweep_health()["probe sweep"]
    assert state["consecutive_failures"] == 0 and state["last_ok_at"] and state["last_failed_at"]


def test_any_other_failure_warns_at_once(mem, caplog):
    from kazma_core.memory import worker_bootstrap as wb

    mem.mp.setattr(wb, "_SWEEP_STATE", {})
    caplog.set_level(logging.INFO, logger="kazma_core.memory.worker_bootstrap")

    def broken():
        raise ValueError("bad row")

    asyncio.run(wb._run_sweeps((("probe sweep", broken),)))
    assert any(r.levelno >= logging.WARNING for r in caplog.records)


def test_a_refused_enqueue_warns_and_alerts(mem, caplog):
    from kazma_core.memory import task_queue as tq
    from kazma_core.memory import worker_bootstrap as wb

    alerts = []
    mem.mp.setattr("kazma_core.observability.ops_alerts.alert",
                   lambda key, title, detail="", **kw: alerts.append(key) or True)
    mem.mp.setattr(tq, "enqueue_task", lambda *a, **k: None)
    caplog.set_level(logging.WARNING, logger="kazma_core.memory.worker_bootstrap")
    assert wb._enqueue_checked("macro_sleep", {}) is None
    assert alerts == ["memory.enqueue_failed"]
    assert any("refused macro_sleep" in r.getMessage() for r in caplog.records)


def test_no_scheduler_calls_the_queue_unchecked():
    """Every enqueue in the worker bootstrap goes through ``_enqueue_checked``."""
    import ast
    import inspect

    from kazma_core.memory import worker_bootstrap as wb

    def raw_enqueues(source: str) -> list[int]:
        return [n.lineno for n in ast.walk(ast.parse(source))
                if (isinstance(n, ast.Name) and n.id == "enqueue_task")
                or (isinstance(n, ast.alias) and n.name == "enqueue_task")]

    helper = inspect.getsource(wb._enqueue_checked)
    source = inspect.getsource(wb).replace(helper, "")
    assert raw_enqueues(source) == []
    assert raw_enqueues("from x import enqueue_task\nenqueue_task('a', {})\n")  # negative control


def test_health_shows_queue_ages_last_successes_and_sweeps(mem):
    from kazma_core.memory import worker_bootstrap as wb
    from kazma_core.memory.v2_health import build_v2_health

    now = time.time()
    mem.ops.executemany(
        "INSERT INTO memory_task_queue (id, task_type, payload_json, status, created_at, updated_at) "
        "VALUES (?, ?, '{}', ?, ?, ?)",
        [("t1", "macro_sleep", "pending", now - 900, now - 900),
         ("t2", "native_backup", "processing", now - 120, now - 60),
         ("t3", "nightly_export", "completed", now - 7200, now - 7000)])
    mem.ops.commit()
    mem.mp.setattr(wb, "_SWEEP_STATE", {"vector repair": {"last_ok_at": None, "last_failed_at": now,
                                                         "consecutive_failures": 4, "last_error": "locked"}})
    health = build_v2_health()
    q = health["queue"]
    assert 890 < q["oldest_pending_s"] < 1000 and 50 < q["oldest_processing_s"] < 200
    assert q["last_success"]["nightly_export"] == pytest.approx(now - 7000, abs=1)
    assert health["sweeps"]["vector repair"]["consecutive_failures"] == 4
    assert health["status"] == "DEGRADED"


# ── M20 + M30: the nightly export ─────────────────────────────────────────


def test_a_failed_export_piece_fails_the_task(mem):
    from kazma_core.memory import export
    from kazma_core.memory.worker_bootstrap import _handle_nightly_export

    real = export._dump_query_jsonl

    def broken(path, conn, sql, params):
        if "episodes" in sql:
            raise sqlite3.OperationalError("database is locked")
        return real(path, conn, sql, params)

    mem.mp.setattr(export, "_dump_query_jsonl", broken)
    assert asyncio.run(_handle_nightly_export({"tenant_id": "default"})) is False
    mem.mp.setattr(export, "_dump_query_jsonl", real)
    assert asyncio.run(_handle_nightly_export({"tenant_id": "default"})) is True


def test_the_export_is_portable_text(mem):
    from kazma_core.memory.export import export_nightly_snapshots

    mem.db.execute(
        "INSERT INTO episodes (id, tenant_id, session_id, turn_number, user_text, tier, created_at, embedding) "
        "VALUES ('e1', 'default', 'c', 1, 'q', 'episodic', 1.0, ?)", (b"\x00\x00\x80?" * 8,))
    mem.db.commit()
    out = export_nightly_snapshots(tenant_id="default")
    assert out.failed == []
    line = json.loads(out["episodes"].read_text(encoding="utf-8").splitlines()[0])
    assert "embedding" not in line and line["user_text"] == "q"
    # Negative control: the old serializer wrote a Python literal.
    assert str(b"\x00\x00\x80?").startswith("b'")


def test_the_whole_audit_log_is_exported(mem):
    from kazma_core.memory.export import export_nightly_snapshots

    mem.ops.executemany(
        "INSERT INTO memory_audit_log (id, tenant_id, timestamp, event_type, target_table, target_id, actor, "
        "reason) VALUES (?, 'default', ?, 'append', 'beliefs', 'b', 'test', 'r')",
        [(f"a{i}", float(i)) for i in range(25_000)])
    mem.ops.commit()
    out = export_nightly_snapshots(tenant_id="default")
    assert out.counts["audit"] == 25_000  # the old export stopped at 20,000
    assert sum(1 for _ in out["audit"].open(encoding="utf-8")) == 25_000


_EPISODE = "INSERT INTO episodes(id,session_id,turn_number,created_at) VALUES ('e','s',1,1)"
_ENTITY = "INSERT INTO entities(id,tenant_id,type,name,belief_count) VALUES ('t','a','concept','Tree',0)"


def test_health_counts_once_without_writes(mem, monkeypatch):
    counts = []
    original = sqlite3.connect

    def snapshot():
        files = {}
        for path in mem.dir.glob("memory_*.db"):
            with closing(original(path)) as conn:
                files[path] = conn.execute("PRAGMA schema_version").fetchone(), path.read_bytes()
        return files

    def trace(path, *args, **kwargs):
        conn = original(path, *args, **kwargs)
        if "memory_" in str(path):
            conn.set_trace_callback(lambda sql: counts.append(sql) if "COUNT(" in sql.upper() else None)
        return conn

    mem.db.close()
    mem.ops.close()
    before = snapshot()
    monkeypatch.setattr(sqlite3, "connect", trace)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: build_v2_health(), range(2))
    assert first["db_available"] and second["db_available"] and snapshot() == before
    assert sum("SELECT COUNT(*) FROM entities WHERE (" in sql for sql in counts) == 1
    counts.clear()
    assert build_v2_health()["quality"]["available"]
    assert not [s for s in counts if "memory_task_queue" not in s and "memory_graph_outbox" not in s]


@pytest.mark.parametrize("counter", [True, False])
def test_health_counts_minute(mem, monkeypatch, counter):
    if not counter:
        with mem.db:
            mem.db.execute("DELETE FROM memory_change_seq")
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setattr(time, "monotonic", lambda: now)
    assert build_v2_health()["recent_audits"] == 0
    with mem.ops:
        mem.ops.execute("INSERT INTO memory_task_queue(id,task_type,status,created_at,updated_at,payload_json) "
                        "VALUES ('x','turn','pending',?,1,'{}')", (now,))
        mem.ops.execute("INSERT INTO memory_audit_log VALUES ('x','a',?,'e','t','i','a','r',NULL,NULL)", (now,))
    now += 59
    poll = build_v2_health()
    assert poll["queue"]["oldest_pending_s"] == 59 and poll["recent_audits"] == 0
    now += 1
    assert build_v2_health()["recent_audits"] == 1
    # An older store gets its schema, the counter too, at the first check.
    assert mem.db.execute("SELECT seq FROM memory_change_seq WHERE name = 'rows'").fetchall()


def test_health_counts_of_one_space_never_wait_for_another(mem, monkeypatch):
    from kazma_core.memory import graph_hygiene

    began, go, real = threading.Event(), threading.Event(), graph_hygiene.graph_hygiene_report

    def slow(conn, *, tenant_id=None):
        if tenant_id == "a":
            began.set()
            assert go.wait(60)
        return real(conn, tenant_id=tenant_id)

    monkeypatch.setattr(graph_hygiene, "graph_hygiene_report", slow)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(build_v2_health, "a")
        try:
            assert began.wait(60)
            assert pool.submit(build_v2_health, "b").result(20)["db_available"]
        finally:
            go.set()
        assert first.result(60)["db_available"]


def test_health_counts_commits_and_scope(mem):
    assert build_v2_health()["entities"] == 0
    fact = ("INSERT INTO beliefs(id,subject,predicate,predicate_type,object,valid_from,ingested_at) "
            "VALUES ('b','t','color','set','blue',1,1)")
    for sql, key in ((_EPISODE, "episodes"), (fact, "beliefs")):
        with mem.db:
            mem.db.execute(sql)
        assert sum(build_v2_health()[key].values()) == 1
    with mem.db:
        mem.db.execute(_ENTITY)
    assert build_v2_health()["entities"] == 1
    for details in (False, True):
        for tenant, n in (("a", 1), ("b", 0)):
            out = build_v2_health(tenant, install_details=details)
            assert out["entities"] == n and ("findability" in out) == details
    with mem.db:
        mem.db.execute("DELETE FROM entities")
    assert build_v2_health()["entities"] == 0


def test_health_kept_counts_are_free_while_the_queue_store_is_slow(mem, monkeypatch):
    from kazma_core.memory import schema_v2, v2_health

    build_v2_health()
    kept, held = list(v2_health._COUNTS.values())[-1], []
    real = schema_v2.ensure_ops_schema
    monkeypatch.setattr(schema_v2, "ensure_ops_schema", lambda conn: (held.append(kept.lock.locked()), real(conn)))
    assert build_v2_health()["queue"]["pending"] == 0
    assert held == [False]


def test_health_counts_retry_and_replacement(mem, monkeypatch):
    from kazma_core.memory.schema_v2 import ensure_primary_schema

    with closing(mem.db), mem.db:
        mem.db.execute(_ENTITY)
    with monkeypatch.context() as patch:
        patch.setattr("kazma_core.memory.graph_hygiene.graph_hygiene_report", _locked)
        assert "entities" not in build_v2_health()["graph"]
    assert build_v2_health()["graph"]["entities"] == 1
    db = mem.dir / "memory_state.db"
    other = db.with_suffix(".new")
    with closing(sqlite3.connect(other)) as conn, conn:
        ensure_primary_schema(conn)
        conn.execute(_EPISODE)  # same sequence, different file
    other.replace(db)
    assert build_v2_health()["episodes"]["episodic"] == 1
    db.unlink()
    assert not build_v2_health()["db_available"]
