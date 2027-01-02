"""The same conversation stays local through grouping, retries and roll-ups."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as NS

import httpx
import pytest
from kazma_core.llm_provider import LLMError
from kazma_core.memory import local_model, speakers, task_queue, topic_rollups, v2_health
from kazma_core.memory import topic_summaries as ts
from kazma_core.spaces import scope

from tests.test_memory_local_model import _client, models  # noqa: F401
from tests.test_memory_queue_retries import _rows, mem  # noqa: F401

WEEK = ("2026-W23", 1780272000, 1780876800)
HOME = "home:alpha"


def _topic(mem, marks, chat="orchid", tenant="default"):
    for n, mark in enumerate(marks, 1):
        mem.db.execute(
            "INSERT INTO episodes(id,tenant_id,session_id,turn_number,created_at,user_text,local_model) "
            "VALUES (?,?,?,?,?,?,?)", (tenant + chat + str(n), tenant, chat, n, WEEK[1] + 45000 + n,
                                       f"{chat} garden design stage {n}", HOME if mark == "L" else None))
    if chat == "z":
        # A projected copy keeps the original turn's id across chats.
        mem.db.execute("UPDATE episodes SET metadata_json=? WHERE turn_number=1 AND tenant_id=?",
                       (json.dumps({"source": "dual_write_mirror", "turn_uid": "orchid-1"}), tenant))
    mem.db.commit()


@pytest.fixture
def clients(models):
    cloud, home, registry = models
    registry.active_model = "public"
    registry.get_client_by_provider.return_value = home
    spare = _client("http://192.168.1.8/v1", "spare")
    for client, title in ((cloud, "public"), (home, "private"), (spare, "backup")):
        client.chat.return_value = NS(content=json.dumps({"title": title, "summary": title + " garden"}))
    return cloud, home, spare, registry


@pytest.mark.parametrize("marks,mode,expected", [
    ("LLLL", "ready", "home"), ("CCCL", "ready", "home"), ("CCCC", "ready", "cloud"),
    ("LCCC", "absent", ""), ("CCCC", "absent", "cloud"), ("CLCC", "proxy", ""),
    ("LLLL", "substitute", "spare"), ("LCLC", "down", ""), ("LLCC", "backup", "home spare"),
    ("LLLL", "inactive", "home"), ("CCLC", "injected", "home"), ("CCCC", "old", "cloud"),
    ("CCCC", "duplicate", "home"),
])
def test_topic_route(mem, clients, marks, mode, expected):
    cloud, home, spare, registry = clients
    _topic(mem, marks)
    if mode == "old":
        mem.db.execute("DROP INDEX idx_episodes_local")
        mem.db.execute("ALTER TABLE episodes DROP COLUMN local_model")
    if mode == "duplicate":
        _topic(mem, "L", "z")
        mem.db.execute("UPDATE episodes SET user_text='orchid garden design stage 1' WHERE session_id='z'")
        mem.db.commit()
    if mode in ("absent", "substitute"):
        registry.get_client_by_provider.return_value = None
    if mode == "proxy":
        home.config.base_url = "http://127.0.0.1:4000"
        home._direct_base_url = cloud.config.base_url
    if mode in ("backup", "down"):
        home.chat.side_effect = LLMError("offline")
        home.chat.side_effect.__cause__ = httpx.ConnectError("offline")
    if mode in ("backup", "substitute"):
        registry.get_client.return_value = spare
    if mode == "inactive":
        registry.get_client.return_value = None
    try:
        assert asyncio.run(ts.summarize_period("default", *WEEK, chat=cloud.chat if mode == "injected" else None))
        outcome = "written"
    except local_model.WaitForLocal:
        outcome = "waiting"
    asked = [key for key, c in zip(("cloud", "home", "spare"), clients) for _ in c.chat.await_args_list]
    assert (outcome, asked) == ("written" if expected else "waiting", expected.split() or ["home"] * (mode == "down"))
    if expected == "cloud":
        turns = ts._load_turns(mem.db, "default", start=WEEK[1], end=WEEK[2])
        cloud.chat.assert_awaited_once_with(ts._messages(turns, *WEEK[:2]))
    elif expected:
        registry.get_client_by_provider.assert_called_once_with("home", "alpha")
        row = mem.db.execute("SELECT metadata_json FROM memory_summaries").fetchone()
        assert json.loads(row[0])["local_model"] == HOME


def _run_one():
    worker = task_queue._MemoryWorker()
    task, = worker._claim_batch()
    asyncio.run(worker._process("memory" if task["task_type"] in task_queue.MEMORY_LANE else "maintenance", task))
    assert not worker._claim_batch()


@pytest.mark.parametrize("reply", ["write", "skip", "unusable"])
def test_week_wait(mem, clients, monkeypatch, reply):
    cloud, home, _, registry = clients
    if reply != "write":
        cloud.chat.return_value = NS(content='{"skip":true}' if reply == "skip" else "")
    _topic(mem, "LCCCC")
    _topic(mem, "CCCC", "rose")
    registry.get_client_by_provider.return_value = None
    now = WEEK[2] + 180000
    monkeypatch.setattr(task_queue, "time", NS(time=lambda: now))
    assert ts.queue_due_work(now=now)["weeks"] == 1
    for _ in range(7):
        _run_one()
        assert v2_health._queue_ages(mem.ops)["local_wait"] == 1
        assert cloud.chat.await_count == 1 and "orchid" not in str(cloud.chat.await_args)
        task, = _rows(mem)
        assert task["attempts"] == 0 and task["next_attempt_at"] >= now + task_queue._PERSON_WAIT_S
        now += 90000
        assert not ts.queue_due_work(now=now)["weeks"]
        assert mem.db.execute("SELECT status FROM memory_summary_periods").fetchone()[0] == "queued"
    registry.get_client_by_provider.return_value = home
    _run_one()
    assert cloud.chat.await_count == home.chat.await_count == 1
    assert mem.db.execute("SELECT status FROM memory_summary_periods").fetchone()[0] == "done"


def test_a_local_model_that_fails_holds_up_no_other_topic(mem, clients):
    cloud, home, _, _ = clients
    cloud.chat.return_value = NS(content='{"skip":true}')
    home.chat.side_effect = LLMError("the prompt is too long")
    _topic(mem, "LLLL")
    _topic(mem, "CCCC", "rose")
    mem.db.execute("INSERT INTO memory_summary_periods(tenant_id,period_key,period_start,period_end,status) "
                   "VALUES ('default',?,?,?,'queued')", WEEK)
    mem.db.commit()
    for _ in range(2):  # a failure, not a wait; the topic that was read is not paid for again
        assert not asyncio.run(ts.summarize_period("default", *WEEK))
    assert cloud.chat.await_count == 1 and "orchid" not in str(cloud.chat.await_args)
    mem.db.execute("UPDATE episodes SET id='later' WHERE id='defaultrose1'")
    mem.db.commit()  # other turns: what was skipped is read again
    assert not asyncio.run(ts.summarize_period("default", *WEEK)) and cloud.chat.await_count == 2


def test_a_marked_copy_counts_when_its_topic_is_written_again(mem, clients):
    from kazma_core.memory import forget

    cloud, _, _, registry = clients
    _topic(mem, "CCCCC")
    _topic(mem, "L", "z")
    mem.db.execute("UPDATE episodes SET user_text='orchid garden design stage 1' WHERE session_id='z'")
    mem.db.commit()
    assert asyncio.run(ts.summarize_period("default", *WEEK))
    assert forget.forget_episode("defaultorchid3", tenant_id="default", conn=mem.db)["ok"]
    registry.get_client_by_provider.return_value = None
    with pytest.raises(local_model.WaitForLocal):
        asyncio.run(ts.rebuild_summary(mem.db.execute("SELECT id FROM memory_summaries").fetchone()[0]))
    assert not cloud.chat.called


@pytest.mark.parametrize("kind", ["week", "month", "project", "old_month", "cloud_month", "forgot_local"])
def test_rewrite(mem, clients, kind, monkeypatch):
    from kazma_core.memory import forget

    cloud, home, _, registry = clients
    _topic(mem, "CCCCC" if kind == "cloud_month" else "LCCCC")
    _topic(mem, "CCCC", "rose")
    now = WEEK[2] + 180000
    monkeypatch.setattr(task_queue, "time", NS(time=lambda: now))
    assert ts.queue_due_work(now=now)["weeks"] == 1
    _run_one()
    parts = [r[0] for r in mem.db.execute("SELECT id FROM memory_summaries")]
    assert len(parts) == 2
    if kind in ("week", "forgot_local"):
        eid = "defaultorchid" + ("1" if kind == "forgot_local" else "2")
        assert forget.forget_episode(eid, tenant_id="default", conn=mem.db)["ok"]
    else:
        if kind == "old_month":
            mem.db.execute("UPDATE memory_summaries SET metadata_json='{}'")
        elif kind != "cloud_month":
            mem.db.execute("UPDATE episodes SET local_model=NULL")
        topic_rollups._mark_rebuild(mem.db, tenant_id="default", level="project" if kind == "project" else "month",
                                   rollup_id="roll", key="2026-06", start=WEEK[1], end=WEEK[2], parts=parts, now=now)
        mem.db.commit()
    cloud.chat.reset_mock()
    home.chat.reset_mock()
    registry.get_client_by_provider.return_value = None
    assert ts.queue_due_work(now=now)["rebuilds"] == 1
    _run_one()
    if kind in ("forgot_local", "cloud_month"):
        assert cloud.chat.await_count == 1 and not home.chat.called
        assert "stage 1" not in str(cloud.chat.await_args)
        return
    assert not cloud.chat.called and v2_health._queue_ages(mem.ops)["local_wait"] == 1
    now += 7200
    assert not ts.queue_due_work(now=now)["rebuilds"]
    registry.get_client_by_provider.return_value = home
    _run_one()
    assert home.chat.await_count == 1 and not cloud.chat.called
    assert "stage 2" not in str(home.chat.await_args)
    assert mem.db.execute("SELECT COUNT(*) FROM memory_summaries WHERE status='active' "
                          "AND json_extract(metadata_json,'$.local_model')=?", (HOME,)).fetchone()[0] == (
                              2 if kind in ("month", "project") else 1)


@pytest.mark.parametrize("waits", ["week", "rewrite"])
def test_a_waiting_topic_does_not_hold_its_month_up(mem, clients, monkeypatch, waits):
    from kazma_core.memory import forget

    cloud, home, _, registry = clients
    for chat, marks in (("rose", "CCCC"), ("lily", "CCCC"), ("orchid", "LCCCC")):
        _topic(mem, marks, chat)
    now = WEEK[2] + 60 * 86400

    def sweeps():
        nonlocal now
        worker = task_queue._MemoryWorker()
        for _ in range(4):
            ts.queue_due_work(now=now)
            for task in worker._claim_batch():
                asyncio.run(worker._process("maintenance", task))
            now += 7200
        return [r[0] for r in mem.db.execute("SELECT title FROM memory_summaries WHERE level='month' AND status='active'")]

    monkeypatch.setattr(task_queue, "time", NS(time=lambda: now))
    if waits == "rewrite":
        assert sweeps() == ["private"]
        assert forget.forget_episode("defaultorchid2", tenant_id="default", conn=mem.db)["ok"]
    registry.get_client_by_provider.return_value = None
    assert sweeps() == ["public"] and "private" not in str(cloud.chat.await_args_list) + str(cloud.chat.await_args)
    registry.get_client_by_provider.return_value = home
    assert sweeps() == ["private"] and cloud.chat.await_count == 3


@pytest.mark.parametrize("enforce", [False, True])
def test_spaces(mem, clients, enforce, monkeypatch):
    cloud, home, _, _ = clients
    monkeypatch.setattr(scope, "_enforced", enforce)
    monkeypatch.setattr("kazma_core.spaces.person_models.model_for_work", lambda ref: ref)
    for tenant, marks in (("red", "CLCC"), ("blue", "CCCC")):
        _topic(mem, marks, tenant=tenant)
        with scope.bind_scope(tenant, "same-person"), speakers.private_room(speakers.Room(tenant, shared=False)):
            assert asyncio.run(ts.summarize_period(tenant, *WEEK))
    assert cloud.chat.await_count == home.chat.await_count == 1
    assert dict(mem.db.execute("SELECT tenant_id,title FROM memory_summaries")) == {"red": "private", "blue": "public"}
