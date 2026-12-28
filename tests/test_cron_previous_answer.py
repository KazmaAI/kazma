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
