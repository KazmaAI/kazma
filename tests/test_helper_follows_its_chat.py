"""Helpers share their starting chat's memory choices and turn identity."""

from __future__ import annotations

import asyncio
import json

import pytest

from kazma_core.agent import sub_agent
from kazma_core.agent.graph_builder import build_supervisor_graph
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.agent.tool_builtins import memory
from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.memory import dual_write, forget, provenance
from kazma_core.memory.recall import RecallHit, RecallResult
from kazma_core.spaces import scope
from kazma_core.swarm import worker_dispatch
from tests.test_memory_spaces import mem  # noqa: F401
from tests.test_outside_text_delegation import _builtin, _chat_graph, _graph_parts, _worker, swarm_world  # noqa: F401
from tests.test_outside_text_fetch import _Script, gate_on  # noqa: F401

READS = {"memory_search": {"query": "orchard"}, "memory_read": {"id": "e_old"},
         "memory_list": {}, "memory_list_entities": {}, "memory_list_beliefs": {}, "read_my_chats": {}}
ASK = {"memory_admin": {"action": "list_entities"}, "memory_purge_empty_entities": {},
       "memory_invalidate": {"belief_id": "b_old"}, "memory_delete_entity": {"entity_id": "oak"},
       "memory_merge_entities": {"source_id": "oak", "target_id": "elm"},
       "memory_forget_mentions": {"text": "orchard"}}
WRITES = {"memory_store", "memory_link_entities"}
_index_result = worker_dispatch._index_worker_l4_memory  # the swarm_world fixture replaces it


def _graphs(mp, seen):
    reg = LocalToolRegistry(include_builtins=False)
    memory.register_memory_tools(reg)
    assert set(reg._tools) == (READS.keys() | ASK.keys() | WRITES) - {"read_my_chats"}
    for name in ("read_my_chats", "spawn_agent", "spawn_agents"):
        reg._tools[name] = _builtin(name)
    mp.setattr("kazma_core.tools.own_chats.list_chats", lambda: [{"title": "orchard"}])
    mp.setattr("kazma_core.memory.recall.recall", lambda *a, **kw: RecallResult(
        beliefs=[], episodes=[RecallHit(id="e_old", content="orchard", kind="episode", score=1.0,
                                        metadata={"display": "User: orchard"})]))

    class Child:
        step = 0

        async def chat(self, *, messages, **kw):
            goal = provenance.latest_user_message(messages)
            word = goal.split()[-1]
            _, answers = seen.setdefault(word, (messages.copy(), {}))
            answers.update({m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"})
            batches = [READS, {"memory_store": {"text": word}},
                       {"memory_link_entities": {"subject": "garden", "object": word}}, ASK]
            if word == "delegate":
                batches = [{"spawn_agent": {"goal": "Please remember willow"}}]
            if self.step >= len(batches):
                return LLMResponse(content="Done.", finish_reason="stop", model="stub")
            calls = [ToolCall(id=k, name=k, arguments=v) for k, v in batches[self.step].items()]
            self.step += 1
            return LLMResponse(tool_calls=calls, finish_reason="tool_calls", model="stub")

    def build(tools, hitl_config):
        return build_supervisor_graph(llm=Child(), system_prompt="child", tool_executor=reg,
                                      tool_definitions=reg.get_tool_definitions(), checkpointer=None,
                                      hitl_config=hitl_config, **_graph_parts())

    mp.setattr(sub_agent, "_sub_agent_manager", sub_agent.SubAgentManager(build))

    async def parent(word, tool, uid=True):
        task = {"goal": f"Please remember {word}"}
        args = task if tool == "spawn_agent" else {"tasks": json.dumps([task])}
        script = _Script([[(tool, args)]])
        script.next_turn()
        state = initial_supervisor_state(thread_id=word, max_iterations=5)
        state["messages"] = [{"role": "user", "content": "Hello"}, {"role": "assistant", "content": "Hi"},
                             {"role": "user", "content": f"Please remember {word} with a helper",
                              "turn_uid": f"turn-{word}" if uid else ""}]
        await _chat_graph(script, reg).ainvoke(state, {"configurable": {"thread_id": word}})

    return parent


@pytest.mark.parametrize("spaces", [False, True])
def test_helpers_follow_their_own_chat(mem, gate_on, spaces):
    mem.mp.setattr(scope, "_enforced", spaces)
    space = "alpha" if spaces else "default"
    seen = {}
    with scope.bind_scope(space, scope.OWNER_ACCOUNT_ID):
        forget.set_chat_remembered("cedar", False, tenant_id=space)
        parent = _graphs(mem.mp, seen)

        async def run():
            await asyncio.gather(parent("cedar", "spawn_agent"), parent("maple", "spawn_agents"))

        asyncio.run(run())
    prompt, replies = seen["cedar"]
    for tool in READS:
        assert replies[tool] == memory._KEPT_OUT_READ
    for tool in WRITES:
        assert replies[tool] == memory._KEPT_OUT
    for tool in ASK:
        assert "auto-denied" in replies[tool]
    assert "orchard" not in str(prompt)
    prompt, replies = seen["maple"]
    assert "orchard" in str(prompt) and "orchard" in replies["memory_search"]
    assert all(replies[name] != memory._KEPT_OUT_READ for name in READS)
    assert "Stored memory" in replies["memory_store"]
    notes = mem.db.execute("SELECT user_text, metadata_json FROM episodes").fetchall()
    assert [n[0] for n in notes] == ["maple"]
    meta = json.loads(notes[0][1])
    assert (meta["chat"], meta["chat_turn"], meta["turn_uid"]) == ("maple", 2, "turn-maple")
    assert meta[forget.TURN_SHA] == forget.question_sha("Please remember maple with a helper")
    facts = mem.db.execute("SELECT source_session, source_turn, extraction_method, "
                           "json_extract(metadata_json, '$.turn_uid') FROM beliefs").fetchall()
    assert len(facts) == 2
    assert all(tuple(row) == ("maple", 2, provenance.AGENT_ASSERTED, "turn-maple") for row in facts)
    with scope.bind_scope(space, scope.OWNER_ACCOUNT_ID):
        if spaces:
            assert forget.forget_chat("maple", tenant_id=space)["ok"]
        else:
            eid = dual_write.mirror_episode(session_id="maple", turn_number=2, tenant_id=space,
                                            user_text="Please remember maple with a helper",
                                            assistant_text="Done.", metadata={"turn_uid": "turn-maple"})
            assert eid and forget.forget_episode(eid, tenant_id=space)["ok"]
    assert not mem.db.execute("SELECT 1 FROM episodes WHERE user_text != ''").fetchone()
    assert not mem.db.execute("SELECT 1 FROM beliefs WHERE object != ''").fetchone()


@pytest.mark.parametrize("uid", [True, False])
def test_nested_helpers_share_the_first_turn(mem, gate_on, uid):
    seen = {}
    with scope.bind_scope("alpha", scope.OWNER_ACCOUNT_ID):
        assert forget.keep_turn_out("delegate", 2, "Please remember delegate with a helper",
                                    turn_uid="turn-delegate" if uid else "", tenant_id="alpha")
        asyncio.run(_graphs(mem.mp, seen)("delegate", "spawn_agents", uid))
    for tool in WRITES:
        assert seen["willow"][1][tool] == memory._KEPT_OUT
    for table in ("episodes", "beliefs", "entities"):
        assert not mem.db.execute(f"SELECT 1 FROM {table}").fetchone()


def test_worker_tools_follow_the_dispatching_chat(mem, swarm_world):
    from kazma_core.swarm.blackboard import SwarmDispatchContext

    mem.mp.setattr(scope, "_enforced", False)
    forget.set_chat_remembered("cedar", False, tenant_id="default")

    async def work(task, context):
        return await _builtin("memory_read").func(id="e_old")

    ctx = SwarmDispatchContext(metadata={"source_thread_id": "cedar"})
    results = asyncio.run(swarm_world.engine._dispatch_worker(_worker("probe", work), "look", ctx))
    assert results[0].output == memory._KEPT_OUT_READ


@pytest.mark.parametrize("inside", [True, False])
def test_a_worker_knows_the_turn_that_started_it(mem, swarm_world, inside):
    from kazma_core.safety.hitl import reset_current_thread_id, set_current_thread_id
    from kazma_core.swarm.blackboard import SwarmDispatchContext
    from kazma_core.tools.export_session import reset_current_session_messages, set_current_session_messages

    mem.mp.setattr(scope, "_enforced", False)
    seen = []

    async def work(task, context):
        seen.extend([memory._chat_of_call(), memory._turn_uid(), memory._turn_question()])
        return await _builtin("memory_store").func(text="maple")

    thread = set_current_thread_id("maple" if inside else "other")
    said = set_current_session_messages([{"role": "user", "content": "Please remember maple", "turn_uid": "turn-maple"}])
    try:
        ctx = SwarmDispatchContext(metadata={"source_thread_id": "maple", "source_turn_uid": "turn-maple"})
        results = asyncio.run(swarm_world.engine._dispatch_worker(_worker("probe", work), "remember it", ctx))
    finally:
        reset_current_session_messages(said)
        reset_current_thread_id(thread)
    assert seen == [("maple", int(inside)), "turn-maple", "Please remember maple" if inside else ""]
    assert ("Stored memory" in results[0].output) is inside


def test_helper_without_a_chat_uses_its_own_thread(mem, gate_on):
    seen = {}
    with scope.bind_scope("alpha", scope.OWNER_ACCOUNT_ID):
        _graphs(mem.mp, seen)
        result = asyncio.run(sub_agent.get_sub_agent_manager().spawn("Please remember oak"))
    assert result.status == "success" and "orchard" in seen["oak"][1]["memory_search"]
    assert mem.db.execute("SELECT source_session FROM beliefs WHERE predicate='noted'").fetchone()[0] == result.task_id


def test_memory_check_reads_once_and_refuses_an_unreadable_chat(mem):
    from kazma_core.agent.graph_supervisor import _chat_kept_out_of_memory

    checks = []

    def check(chat, **kwargs):
        checks.append(chat)
        if chat == "cedar":
            raise OSError("unavailable")
        return True

    mem.mp.setattr(forget, "chat_remembered", check)
    with scope.bind_scope("alpha", scope.OWNER_ACCOUNT_ID):
        state = {"thread_id": "maple"}
        assert not _chat_kept_out_of_memory(state)
        with memory.helper_memory("cedar"):
            assert _chat_kept_out_of_memory(state)
            assert memory._recall_kept_out()
            with pytest.raises(RefusedBeforeEffect, match="could not be read"):
                memory._chat_kept_out("child", "alpha", writing=True)
        assert not _chat_kept_out_of_memory(state)
    assert checks == ["maple", "cedar", "cedar", "cedar", "maple"]


@pytest.mark.parametrize("kept_out", [True, False])
def test_a_helpers_swarm_task_follows_the_first_chat(mem, swarm_world, kept_out):
    from kazma_core.safety.hitl import reset_current_thread_id, set_current_thread_id

    mem.mp.setattr(scope, "_enforced", False)
    mem.mp.setattr(worker_dispatch, "_index_worker_l4_memory", _index_result)
    if kept_out:
        forget.set_chat_remembered("cedar", False, tenant_id="default")

    async def work(task, context):
        return "The orchard opens at eight."

    swarm_world.engine._workers["probe"] = _worker("probe", work)

    async def run():
        chat = set_current_thread_id("cedar")
        with memory.helper_memory():
            helper = set_current_thread_id("sub-1")
            answer = await _builtin("dispatch_swarm").func(prompt="When does the orchard open?", worker="probe")
            reset_current_thread_id(helper)
        reset_current_thread_id(chat)
        await swarm_world.settle()
        await asyncio.gather(*worker_dispatch._MEMORY_INDEX_TASKS)
        return answer

    assert "dispatched" in asyncio.run(run())
    kept = "SELECT user_text FROM episodes WHERE user_text != ''"
    assert bool(mem.db.execute(kept).fetchone()) is not kept_out
    forget.forget_chat("cedar", tenant_id="default")
    assert not mem.db.execute(kept).fetchone()


@pytest.mark.parametrize("kept_out", ["chat", "turn", ""])
def test_a_workers_lesson_follows_the_chat(mem, kept_out):
    from kazma_core.skills.self_improvement import SelfImprovementSkill
    from kazma_core.swarm import patterns
    from kazma_core.swarm.task import SwarmTask, WorkerResult

    mem.mp.setattr(scope, "_enforced", False)
    mem.mp.setenv("KAZMA_SELF_IMPROVEMENT", "1")
    if kept_out == "chat":
        forget.set_chat_remembered("cedar", False, tenant_id="default")
    elif kept_out:
        assert forget.keep_turn_out("cedar", 1, "Forget the orchard", tenant_id="default", turn_uid="turn-cedar")
    taught = []

    async def analyze(self, **kw):
        taught.append(kw["task"])
        return {}

    mem.mp.setattr(SelfImprovementSkill, "analyze", analyze)
    task = SwarmTask(prompt="orchard", metadata={"source_thread_id": "cedar", "source_turn_uid": "turn-cedar"})
    done = WorkerResult(worker="probe", task_id=task.id, status="success", output="eight")
    asyncio.run(patterns._run_self_improvement(task, [done], "success"))
    assert taught == ([] if kept_out else ["orchard"])
