"""A previous answer is history, scoped to one repeating task."""
from __future__ import annotations

import pytest
from kazma_core.cron.scheduler import CronScheduler
from kazma_core.safety.prompt_fence import fence_spans

from tests.test_cron_fire_record import _ReplyGraph, _ago, _fire, _insert, _store, capture  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt,answer", [("Compare the totals", "The total was 19."),
                                           ("قارن المجموع", "كان المجموع ١٩.")])
async def test_repeat_gets_only_its_own_data(tmp_path, capture, prompt, answer):
    states = []

    class Recording(_ReplyGraph):
        async def ainvoke(self, state, config=None):
            states.append((state["messages"][0]["content"], state["messages"][-1]["content"],
                           state.get("outside_text")))
            return await super().ainvoke(state, config)

    store = await _store(tmp_path)
    try:
        graph = Recording(answer)
        sched = CronScheduler(store=store, graph_builder=lambda: graph)
        for key in ("cron-first", "cron-other"):
            await _insert(store, job_id=key, timing="daily at 9am", next_run=_ago(seconds=5), prompt=prompt)
        await _fire(sched, store, "cron-first")
        graph.text = "unrelated answer"
        await _fire(sched, store, "cron-other")
        assert all(answer not in system for system, _, _ in states)
        await store._db.execute("UPDATE cron_jobs SET next_run = ? WHERE job_id = 'cron-first'", (_ago(seconds=2),))
        await _fire(sched, store, "cron-first")
        system, instruction, outside = states[-1]
        assert answer in system and "unrelated answer" not in system
        assert len(fence_spans(system)) == 1 and outside["read"]
        assert instruction == prompt
        assert capture["sent"][-1][1] == graph.text
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_missed_run_can_use_only_a_retained_answer_from_the_same_space(tmp_path, capture):
    from dataclasses import replace

    store = await _store(tmp_path)
    try:
        scheduler = CronScheduler(store=store, graph_builder=lambda: _ReplyGraph("report A"))
        await _insert(store, job_id="cron-history", timing="daily at 9am", next_run=_ago(seconds=3))
        original = await _fire(scheduler, store, "cron-history")
        missed = replace(original, last_result="Skipped", last_outcome="missed")
        assert await store.prior_task_answer(missed) == "report A"
        assert not await store.prior_task_answer(replace(missed, tenant_id="another-space"))
        assert not await store.prior_task_answer(replace(missed, job_id="other-task"))
        assert not await store.prior_task_answer(replace(original, timing="2026-10-14T09:00"))
        assert not await store.prior_task_answer(replace(original, kind="reminder"))
        await store._db.execute("UPDATE cron_deliveries SET purpose = 'missed' WHERE job_id = ?", (original.job_id,))
        assert not await store.prior_task_answer(missed)
    finally:
        await store.close()


def test_a_long_answer_keeps_the_fence_and_the_booking_restrictions():
    from kazma_core.cron.scheduler import _fire_turn_state
    from kazma_core.safety.outside_text_fetch import outside_text_at_turn_start

    carried = {"read": True, "hosts": [], "user_hosts": ["example.org"], "memory": True}
    state = _fire_turn_state("j", system="task", prompt="Compare", created_at="2026-12-28",
                             outside=carried, previous_answer="old report " * 3000 + "tail")
    note = state["messages"][0]["content"]
    assert "partial answer" in note and "tail" not in note
    assert len(fence_spans(note)) == 1 and note.endswith("</kazma:data>")
    observed = outside_text_at_turn_start(state["outside_text"], state["messages"])
    assert observed["read"] and observed["memory"] and observed["user_hosts"] == ["example.org"]
    assert state["messages"][1] == {"role": "user", "content": "Compare"}


@pytest.fixture()
def memory(tmp_path, monkeypatch):
    from tests._memory_plant import open_mem

    yield from open_mem(tmp_path, monkeypatch)


@pytest.mark.asyncio
@pytest.mark.parametrize("place,prompt", [("Lisbon", "My home city"), ("لشبونة", "مدينة سكني")])
@pytest.mark.parametrize("missed", [False, True])
@pytest.mark.parametrize("journal", ["present", "legacy", "absent", "empty", "replaced"])
async def test_forgotten_fact_does_not_return_in_next_report(
    tmp_path, capture, memory, monkeypatch, place, prompt, missed, journal,
):
    from kazma_core.memory.belief_mutation import mutate_belief
    from kazma_core.memory.forget import forget_fact

    fact = mutate_belief(memory.db, "user", "home_city", place, ops_conn=memory.ops,
                         tenant_id="legacy" if journal == "legacy" else "default",
                         predicate_type="state", extraction_method="user_stated")
    memory.db.commit()
    notes = []

    class Recording(_ReplyGraph):
        async def ainvoke(self, state, config=None):
            notes.append(state["messages"][0]["content"])
            return await super().ainvoke(state, config)

    store = await _store(tmp_path)
    try:
        key = "cron-forget"
        scheduler = CronScheduler(store=store, graph_builder=lambda: Recording(f"{prompt}: {place}"))
        await _insert(store, job_id=key, timing="daily at 9am", next_run=_ago(seconds=5), prompt=prompt)
        job = await _fire(scheduler, store, key)
        assert place in await store.prior_task_answer(job)
        if missed:
            await store._db.execute("UPDATE cron_jobs SET last_result = 'Skipped', last_outcome = 'missed' "
                                    "WHERE job_id = ?", (key,))
        assert forget_fact(fact["belief_id"], tenant_id=job.tenant_id)["ok"]
        if journal not in {"present", "legacy"}:
            path = tmp_path / "replacement.db"
            if journal == "empty":
                path.touch()
            monkeypatch.setattr("kazma_core.paths.memory_forget_journal_db", lambda: path)
            if journal == "replaced":
                await _insert(store, job_id="second", timing="daily at 9am", next_run=_ago(seconds=4))
                await _fire(scheduler, store, "second")
        await store._db.execute("UPDATE cron_jobs SET next_run = ? WHERE job_id = ?", (_ago(seconds=2), key))
        await _fire(scheduler, store, key)
        assert len(notes) == (3 if journal == "replaced" else 2)
        assert place not in notes[-1]
        if journal == "absent":
            assert not path.exists()
    finally:
        await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("missed", [True, False])
async def test_unreadable_journal_withholds_the_copy(tmp_path, capture, memory, monkeypatch, missed):
    from dataclasses import replace

    from kazma_core.db import sqlite_session

    store = await _store(tmp_path)
    try:
        scheduler = CronScheduler(store=store, graph_builder=lambda: _ReplyGraph("last answer"))
        await _insert(store, job_id="repeat", timing="daily at 9am", next_run=_ago(seconds=10))
        job = await _fire(scheduler, store, "repeat")
        if missed:
            job = replace(job, last_outcome="missed", last_result="Skipped")
        assert await store.prior_task_answer(job) == "last answer"

        def unavailable(path):
            raise OSError("journal unavailable")

        monkeypatch.setattr(sqlite_session, "connect_read_only", unavailable)
        assert not await store.prior_task_answer(job)
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_previous_answer_bound_is_its_own_occurrence(tmp_path, capture, memory, monkeypatch):
    from dataclasses import replace

    from kazma_core.memory import forget_journal, tenant_view

    store = await _store(tmp_path)
    try:
        scheduler = CronScheduler(store=store, graph_builder=lambda: _ReplyGraph("report"))
        await _insert(store, job_id="daily", timing="daily at 9am", next_run=_ago(seconds=30))
        job = await _fire(scheduler, store, "daily")
        assert not await store.prior_task_answer(replace(job, last_result_due="bad date"))
        monkeypatch.setattr(tenant_view, "spaces_enforced", lambda: True)
        forget_journal.append("chat", tenant_id="other", session_key="one")
        assert await store.prior_task_answer(job) == "report"
        forget_journal.append("turn", tenant_id=job.tenant_id, session_key="one", turn_number=1)
        assert not await store.prior_task_answer(job)
        # An unrelated later occurrence is free to supply its own new answer.
        await store._db.execute("UPDATE cron_jobs SET next_run = ? WHERE job_id = ?",
                                (_ago(seconds=0), job.job_id))
        fresh = await _fire(scheduler, store, job.job_id)
        assert await store.prior_task_answer(fresh) == "report"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_forget_during_a_run_invalidates_the_answer_even_before_it_is_saved(tmp_path, capture, memory):
    from dataclasses import replace

    from kazma_core.memory import forget_journal

    class InFlight(_ReplyGraph):
        async def ainvoke(self, state, config=None):
            forget_journal.append("chat", tenant_id="default", session_key="gone")
            return await super().ainvoke(state, config)

    store = await _store(tmp_path)
    try:
        scheduler = CronScheduler(store=store, graph_builder=lambda: InFlight("old words"))
        await _insert(store, job_id="busy", timing="daily at 9am", next_run=_ago(seconds=10))
        job = await _fire(scheduler, store, "busy")
        assert job.last_result == "old words"
        assert not await store.prior_task_answer(job)
        assert not await store.prior_task_answer(replace(job, last_outcome="missed"))
    finally:
        await store.close()
