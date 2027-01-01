"""Rewinding a chat rewinds its memory (Memory audit M09, MEM-R10; TT-03).

``/undo``, ``/edit``, a time-travel restore and abort rewrote the chat's state
and left memory as it was: an undone answer stayed a memory with its facts,
and after ``/edit`` both answers were memories of the same turn. Each rewrite
now calls ``memory.forget.rewind_memory``: the turns it took back are
forgotten (journaled, ledger rows from the old questions, so a deferred write,
the deep pass and turn reconcile do not bring them back), and the deep pass
does not apply facts for a turn forgotten during its model call.

Here, through a real LangGraph graph: undo, edit, a restore and abort, each
followed by recall that does not return the rewound content and the earlier
turn kept; the old behaviour as the negative control; the deep pass; and a
gate on every product function that writes graph state.
"""

from __future__ import annotations

import ast
import asyncio
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypedDict

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from kazma_core.memory import forget

REPO = Path(__file__).resolve().parents[1]
THREAD = "gw-rewind-1"

Q1, A1 = "what is my favourite colour", "Teal, you said."
Q2, A2 = "which city is the quokkahaven office in", "The quokkahaven office is in Lisbon."


class _State(TypedDict, total=False):
    messages: list[dict[str, Any]]
    tenant_id: str
    thread_id: str


def _graph():
    g = StateGraph(_State)

    async def node(state: _State) -> _State:
        return {"messages": state.get("messages", [])}

    g.add_node("n", node)
    g.set_entry_point("n")
    g.add_edge("n", END)
    return g.compile(checkpointer=MemorySaver())


@pytest.fixture()
def mem(tmp_path, monkeypatch):
    from kazma_core.memory import dual_write
    from kazma_core.memory.schema_v2 import ensure_ops_schema, ensure_primary_schema

    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KAZMA_MEMORY_STATE_DB", str(tmp_path / "memory_state.db"))
    monkeypatch.setenv("KAZMA_MEMORY_OPS_DB", str(tmp_path / "memory_ops.db"))
    monkeypatch.setattr("kazma_core.memory.embedder.get_embedder", lambda: None)
    monkeypatch.setattr("kazma_core.memory.embedder.encode_text_to_blob", lambda text: None)
    monkeypatch.setattr(forget, "chat_keys", lambda key, **_: [key] if key else [])
    db = sqlite3.connect(str(tmp_path / "memory_state.db"), check_same_thread=False)
    db.row_factory = sqlite3.Row
    ensure_primary_schema(db)
    ops = sqlite3.connect(str(tmp_path / "memory_ops.db"))
    ensure_ops_schema(ops)
    dual_write._reset_mirror()
    yield SimpleNamespace(db=db, ops=ops, dir=tmp_path)
    dual_write._reset_mirror()
    ops.close()
    db.close()


MESSAGES = [
    {"role": "user", "content": Q1}, {"role": "assistant", "content": A1},
    {"role": "user", "content": Q2}, {"role": "assistant", "content": A2},
]


def _remember_both_turns(mem):
    """What memory holds of the two turns: episodes, a fact, an agent note."""
    from kazma_core.memory.belief_mutation import mutate_belief
    from kazma_core.memory.dual_write import mirror_episode

    for n, (q, a) in enumerate([(Q1, A1), (Q2, A2)], start=1):
        assert mirror_episode(session_id=THREAD, turn_number=n, user_text=q, assistant_text=a,
                              created_at=time.time() - 3600)
    mirror_episode(session_id="memory_store", turn_number=0, user_text="quokkahaven office: Lisbon",
                   source="memory_store_tool", metadata={"chat": THREAD, "chat_turn": 2})
    mutate_belief(mem.db, "quokkahaven_office", "located_in", "Lisbon", ops_conn=mem.ops,
                  predicate_type="functional", source_session=THREAD, source_turn=2)
    mem.db.commit()


async def _seed(graph) -> dict:
    config = {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}
    await graph.ainvoke({"messages": list(MESSAGES), "tenant_id": "default", "thread_id": THREAD}, config)
    return config


def _recall_holds_turn_two(mem) -> bool:
    from kazma_core.memory.recall import recall

    found = recall("quokkahaven office city", tenant_id="default", local_only=True, conn=mem.db)
    text = " ".join([h.content or "" for h in found.episodes] + [h.content or "" for h in found.beliefs])
    return "quokkahaven" in text.lower() or "lisbon" in text.lower()


def _turn_one_kept(mem) -> bool:
    row = mem.db.execute("SELECT tier FROM episodes WHERE session_id = ? AND turn_number = 1",
                         (THREAD,)).fetchone()
    return row is not None and row[0] != forget.FORGOTTEN_TIER


async def _undo(graph, config) -> None:
    from kazma_core.agent.rewind import drop_last_answer

    before = list((await graph.aget_state(config)).values["messages"])
    after = drop_last_answer(before)
    await graph.aupdate_state(config, {"messages": after})
    await forget.rewind_memory(THREAD, before, after)


@pytest.mark.parametrize(("chat", "steps"), [
    ("one two", [(A2, 2, [A1])]),
    ("one long two", [(A2, 3, [A1]), ("Done.", 2, [A1]), (A1, 1, [])]),
    ("one long", [("Done.", 2, [A1])]),
    ("one arabic", [("تم.", 2, [A1])]),
    ("one long arabic long", [("Done.", 4, [A1]), ("تم.", 3, [A1]), ("Done.", 2, [A1])]),
    ("long", [("Done.", 1, [])]),
    ("arabic one", [(A1, 2, []), ("تم.", 1, [])]),
    ("steered long", [("Done.", 3, [A1]), (A1, 1, [])]),
    ("one steered_two", [(A2, 2, [A1])]),
    ("one long steered_two", [(A2, 3, [A1]), ("Done.", 2, [A1])]),
    ("one hard", [(A2, 2, [A1])]),
    ("one arabic hard", [(A2, 3, [A1])]),
    ("one continued", [(A2, 2, [A1])]),
    ("one long continued", [(A2, 3, [A1])]),
    ("one checked", [(A2, 2, [A1])]),
    ("one long checked", [(A2, 3, [A1])]),
    ("one tools", [(A2, 2, [A1])]),
    ("one long tools", [(A2, 3, [A1])]),
    ("old long old_two", [(A2, 3, [A1]), ("Done.", 2, [A1]), (A1, 1, [])]),
    ("one edit", [("Done.", 2, [A1])]),
])
def test_answer_turn(mem, chat, steps):
    from kazma_core.agent.plan_fence import AUTO_CONTINUE_PROMPT
    from kazma_core.agent.rewind import drop_last_answer, replace_last_answer, turn_of_answer
    from kazma_core.agent.steer import soft_steer_note
    from kazma_core.memory.dual_write import mirror_episode

    commands = {"long": ("/long on", "Done."), "edit": ("/long on", "Done."), "arabic": ("/طويل", "تم.")}
    extra = {"steered": soft_steer_note("today"), "steered_two": "/steer today", "hard": "/steer! اليوم",
             "continued": AUTO_CONTINUE_PROMPT, "checked": "[KAZMA_CHECK] check the result"}
    messages = []
    turn = 0
    for part in chat.split():
        turn += 1
        if part in commands:
            q, a = commands[part]
            messages.append({"role": "user", "content": q})
        else:
            q, a = (Q1, A1) if part in ("one", "steered", "old") else (Q2, A2)
            meta = {} if part.startswith("old") else {"turn_uid": f"question-{turn}"}
            messages.append({"role": "user", "content": q, **meta})
            assert mirror_episode(session_id=THREAD, turn_number=turn, user_text=q, assistant_text=a, metadata=meta)
            if part in extra:
                messages.append({"role": "user", "content": extra[part]})
                turn += 1
            if part == "tools":
                messages.extend([{"role": "assistant", "tool_calls": [{"id": "lookup"}]},
                                 {"role": "tool", "content": "found"}])
        messages.append({"role": "assistant", "content": a})

    for answer, expected, kept in steps:
        edited, at = replace_last_answer(messages, "Updated")
        assert at is not None and messages[at]["content"] == answer
        after = edited if chat.endswith("edit") else drop_last_answer(messages)
        assert after is not None and messages[at] not in after[at:]
        start = turn_of_answer(messages, at)
        assert asyncio.run(forget.rewind_memory(THREAD, messages, after, from_turn=start))["ok"]
        live = mem.db.execute("SELECT assistant_text FROM episodes WHERE session_id=? AND tier!='forgotten' "
                              "ORDER BY turn_number", (THREAD,))
        assert [row[0] for row in live] == kept
        assert start == expected
        messages = after


def test_undo_takes_the_answer_back_from_memory(mem):
    _remember_both_turns(mem)
    assert _recall_holds_turn_two(mem)  # before
    graph = _graph()

    async def run():
        await _undo(graph, await _seed(graph))

    asyncio.run(run())
    assert not _recall_holds_turn_two(mem) and _turn_one_kept(mem)
    assert mem.db.execute("SELECT COUNT(*) FROM beliefs WHERE source_turn = 2 AND object != ''").fetchone()[0] == 0


def test_edit_forgets_the_replaced_answer_and_keeps_no_second_version(mem):
    from kazma_core.agent.rewind import replace_last_answer
    from kazma_core.memory.consolidator import user_turn_index

    _remember_both_turns(mem)
    graph = _graph()

    async def run():
        config = await _seed(graph)
        before = list((await graph.aget_state(config)).values["messages"])
        after, edited = replace_last_answer(before, "Actually it is in Porto.")
        await graph.aupdate_state(config, {"messages": after})
        await forget.rewind_memory(THREAD, before, after, from_turn=user_turn_index(after[: edited + 1]))

    asyncio.run(run())
    assert not _recall_holds_turn_two(mem) and _turn_one_kept(mem)
    live = mem.db.execute("SELECT COUNT(*) FROM episodes WHERE session_id = ? AND turn_number = 2 "
                          "AND tier != 'forgotten'", (THREAD,)).fetchone()[0]
    assert live == 0


def test_a_restore_takes_the_later_turns_back(mem):
    from kazma_core.time_travel import apply_snapshot_to_thread

    _remember_both_turns(mem)
    graph = _graph()

    async def run():
        await _seed(graph)
        snapshot = {"messages": MESSAGES[:2], "tenant_id": "default", "thread_id": THREAD}
        await apply_snapshot_to_thread(graph, snapshot, THREAD)

    asyncio.run(run())
    assert not _recall_holds_turn_two(mem) and _turn_one_kept(mem)


def test_a_fork_leaves_the_original_chats_memory(mem):
    from kazma_core.time_travel import apply_snapshot_to_thread

    _remember_both_turns(mem)
    graph = _graph()

    async def run():
        await _seed(graph)
        await apply_snapshot_to_thread(graph, {"messages": MESSAGES[:2], "tenant_id": "default"}, "fork-1")

    asyncio.run(run())
    assert _recall_holds_turn_two(mem)


def test_an_aborted_turn_is_never_written_later(mem):
    """Abort keeps the question, not its turn: a deferred write of the turn,
    or turn reconcile, is refused by the ledger."""
    from kazma_core.agent.steer import _abort_marker
    from kazma_core.memory.dual_write import mirror_episode

    _remember_both_turns(mem)
    before = [*MESSAGES, {"role": "user", "content": "draft the quokkahaven memo"}]
    after = [*before, {"role": "system", "content": _abort_marker()}]
    asyncio.run(forget.rewind_memory(THREAD, before, after))
    assert mirror_episode(session_id=THREAD, turn_number=3, user_text="draft the quokkahaven memo",
                          assistant_text="Here is the memo.") is None
    # Only the aborted turn: the answered ones stay.
    assert _turn_one_kept(mem) and _recall_holds_turn_two(mem)


@pytest.mark.parametrize("question", ["Where is my office?", "أين مكتبي؟"], ids=["en", "ar"])
@pytest.mark.parametrize("uid", ["second", ""], ids=["named", "legacy"])
@pytest.mark.parametrize("case", [
    "before", "tools", "approval", "steer", "archive", "gateway", "stop", "quiet",
    "finished", "replacement", "failed", "unclear", "compacted", "plan", "commands",
])
def test_abort_only_forgets_the_open_turn(mem, monkeypatch, caplog, question, uid, case):
    from langgraph.types import interrupt

    from kazma_core.agent.plan_fence import AUTO_CONTINUE_PROMPT
    from kazma_core.agent.steer import soft_steer_note
    from kazma_core.memory import consolidator, turn_reconcile
    from kazma_core.memory.belief_mutation import mutate_belief
    from kazma_core.memory.dual_write import mirror_episode
    from kazma_ui.turn_abort import abort_turn, mark_turn_abandoned

    first = {"role": "user", "content": Q1, "turn_uid": "first" if uid else ""}
    last = {"role": "user", "content": question, "turn_uid": uid}
    rows = [first, MESSAGES[1], last]
    if case == "commands":
        rows[2:2] = [{"role": "user", "content": cmd} for cmd in ("/undo", "/long on")]
    messages = list(rows)
    if case == "tools":
        messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": "a"}]})
    if case == "steer":
        messages.extend([{"role": "user", "content": soft_steer_note("today")},
                         {"role": "user", "content": AUTO_CONTINUE_PROMPT}])
    if case == "unclear":
        messages = [{"role": "user", "content": "/long on"}]
    if case == "quiet":
        messages.append(MESSAGES[3])

    def held():
        return ({r[0] for r in mem.db.execute("SELECT user_text FROM episodes WHERE tier != 'forgotten'")},
                {r[0] for r in mem.db.execute("SELECT object FROM beliefs WHERE object != ''")})

    for n, row in enumerate([first, last], 1):
        # The graph and the stored chat need not agree on a named turn's number.
        number = 1 if uid or n == 1 else consolidator.user_turn_index(rows)
        if case == "compacted" and n == 1:
            number = 9
        meta = {"turn_uid": row["turn_uid"]}
        assert mirror_episode(session_id=THREAD, turn_number=number, user_text=row["content"],
                              assistant_text=A1, metadata=meta)
        assert mirror_episode(session_id="memory_store", turn_number=0, user_text=f"note{n}",
                              source="memory_store_tool", metadata={**meta, "chat": THREAD, "chat_turn": number})
        mutate_belief(mem.db, f"office{n}", "located_in", f"city{n}", ops_conn=mem.ops,
                      source_session=THREAD, source_turn=number, source_question=row["content"],
                      source_turn_uid=row["turn_uid"])
        mem.db.commit()
    both = ({Q1, question, "note1", "note2"}, {"city1", "city2"})
    if case == "steer":
        combined = consolidator.extract_turn_texts(messages[:-1])[0]
        assert mirror_episode(session_id=THREAD, turn_number=3, user_text=combined, metadata={"turn_uid": uid})
        both[0].add(combined)
    assert held() == both

    def work(state):
        if case in ("approval", "plan"):
            interrupt({"tool": "python_exec" if case == "approval" else "task_plan"})
        return {"messages": state["messages"]}

    builder = StateGraph(_State)
    builder.add_node("work", work)
    builder.set_entry_point("work")
    builder.add_edge("work", END)
    graph = builder.compile(checkpointer=MemorySaver(),
                            interrupt_before=[] if case in ("approval", "plan", "quiet") else ["work"])
    config = {"configurable": {"thread_id": THREAD, "checkpoint_ns": ""}}

    async def during_cancel(*args, **kwargs):
        if case == "finished":
            await graph.ainvoke(None, config)
        if case == "replacement":
            await graph.ainvoke({"messages": [*rows, MESSAGES[3], {**last, "turn_uid": "new"}]}, config)
        return {"stopped": False}

    async def run():
        from unittest.mock import AsyncMock

        await graph.ainvoke({"messages": messages, "tenant_id": "default"}, config)
        assert bool((await graph.aget_state(config)).next) == (case != "quiet")
        monkeypatch.setattr("kazma_core.agent.task_stop.stop_task_and_children", during_cancel)
        if case == "failed":
            monkeypatch.setattr(graph, "aupdate_state", AsyncMock(side_effect=OSError("write failed")))
        if case in ("archive", "stop"):
            assert await mark_turn_abandoned(THREAD, graph, stop=case == "stop")
        elif case == "gateway":
            from tests.test_long_runs_stage3_4_mouths import _gateway_stop

            await _gateway_stop("telegram", THREAD, graph)
        else:
            assert (await abort_turn(THREAD, graph))["ok"] == (case != "failed")
        if case in ("tools", "stop"):  # ended already: nothing more goes
            assert (await abort_turn(THREAD, graph))["ok"]

    asyncio.run(run())
    if case == "unclear":
        assert "unclear" in caplog.text and "/long on" not in caplog.text
    if case in ("stop", "quiet", "finished", "replacement", "failed", "unclear"):
        assert held() == both
        assert not mem.db.execute("SELECT 1 FROM memory_forgotten").fetchone()
        return
    earlier = ({Q1, "note1"}, {"city1"})
    assert held() == earlier
    assert consolidator.run_deferred_turn_memory(dict(session_id=THREAD, turn=2, user_text=question,
                                                     assistant_text=A2, turn_uid=uid, tenant_id="default"))
    chat = dict(session_id=THREAD, thread_id=THREAD, messages=rows, tenant_id="default", updated_at=1, created_at=1)
    assert turn_reconcile._reconcile_session(mem.db, chat, time.time(), {}) == (0, 0)
    assert held() == earlier


def test_without_the_rewind_memory_keeps_the_undone_answer(mem):
    """Negative control: the rewrite alone, as before 2026-10-13."""
    from kazma_core.agent.rewind import drop_last_answer

    _remember_both_turns(mem)
    graph = _graph()

    async def run():
        config = await _seed(graph)
        before = list((await graph.aget_state(config)).values["messages"])
        await graph.aupdate_state(config, {"messages": drop_last_answer(before)})

    asyncio.run(run())
    assert _recall_holds_turn_two(mem)


def test_the_deep_pass_does_not_apply_a_turn_forgotten_during_its_model_call(mem):
    from kazma_core.memory.worker_bootstrap import _apply_if_still_remembered

    _remember_both_turns(mem)
    eid = mem.db.execute("SELECT id FROM episodes WHERE session_id = ? AND turn_number = 2",
                         (THREAD,)).fetchone()[0]
    forget.forget_episode(eid, tenant_id="default")
    raw = [{"subject": "quokkahaven_office", "predicate": "located_in", "predicate_type": "functional",
            "object": "Faro", "confidence": 0.9, "importance": 4}]
    out = _apply_if_still_remembered(raw, mem.db, mem.ops, stats={"applied": 0, "rejected": 0, "actions": []},
                                     episode_id=eid, session_id=THREAD, turn=2, tenant_id="default", now=1.0)
    assert out["applied"] == 0 and out.get("skipped_forgotten")
    assert mem.db.execute("SELECT COUNT(*) FROM beliefs WHERE object = 'Faro'").fetchone()[0] == 0


# ── A rewind keeps to its own space once Spaces is enforced ───────────────


def _another_spaces_turn(mem) -> None:
    """Another space's memory of a chat of the very same key, and a fact of it."""
    from kazma_core.memory.belief_mutation import mutate_belief
    from kazma_core.memory.dual_write import mirror_episode

    assert mirror_episode(session_id=THREAD, turn_number=2, user_text="where does the team meet", tenant_id="team",
                          assistant_text="In Zagreb.", created_at=time.time() - 3600)
    mutate_belief(mem.db, "team_room", "located_in", "Zagreb", ops_conn=mem.ops, tenant_id="team",
                  predicate_type="functional", source_session=THREAD, source_turn=2)
    mem.db.commit()


def _teams(mem) -> tuple[int, int]:
    """What the other space still remembers: memories and facts."""
    episodes = mem.db.execute("SELECT COUNT(*) FROM episodes WHERE tenant_id = 'team' AND tier != 'forgotten'")
    facts = mem.db.execute("SELECT COUNT(*) FROM beliefs WHERE tenant_id = 'team' AND object = 'Zagreb'")
    return episodes.fetchone()[0], facts.fetchone()[0]


def test_a_rewind_keeps_to_its_own_space_once_spaces_is_enforced(mem, monkeypatch):
    """Session ids are a browser's: two spaces' chats may share one. An undo
    in one space takes nothing back of what another remembers, on its own
    call and when its journal entry is applied again."""
    from kazma_core.memory import forget_journal
    from kazma_core.spaces import scope

    _remember_both_turns(mem)
    _another_spaces_turn(mem)
    monkeypatch.setattr(scope, "_enforced", True)
    asyncio.run(forget.rewind_memory(THREAD, MESSAGES, MESSAGES[:2], tenant_id="default"))
    assert not _recall_holds_turn_two(mem) and _teams(mem) == (1, 1)
    entry = [e for e in forget_journal._entries() if e.kind == "rewind"][-1]
    forget.replay_rewind(mem.db, entry)
    assert _teams(mem) == (1, 1)


def test_control_before_spaces_a_rewind_follows_its_chat_into_every_tenant(mem):
    """One install, one memory: the chat's rows under any tenant go, as they
    always did."""
    _remember_both_turns(mem)
    _another_spaces_turn(mem)
    asyncio.run(forget.rewind_memory(THREAD, MESSAGES, MESSAGES[:2], tenant_id="default"))
    assert not _recall_holds_turn_two(mem) and _teams(mem) == (0, 0)


# ── The gate: every graph-state writer takes its turns back ───────────────

#: Functions that write graph state without rewinding a chat, and why.
NOT_A_REWIND = {
    "kazma-ui/kazma_ui/thread_compact.py:compact_checkpoint":
        "summarizes earlier context and keeps the latest exchange intact, without taking back a turn",
    "kazma-core/kazma_core/agent/supervisor_watchdog.py": "appends a reflection note to the running turn",
    "kazma-core/kazma_core/agent/turn_budget.py": "ends the running turn its time limit cut with the honest reply; "
                                                   "takes no earlier turn back",
    "kazma-core/kazma_core/time_travel.py:write_turn_boundary": "the write itself; its callers are held below",
    "kazma-ui/kazma_ui/thread_rewind.py:carry_conversation": "a moved chat's copy: its new thread held nothing, so "
                                                             "no turn is taken back (Spaces S2-12)",
}

#: What writes a thread's state: the graph's own, and the writer of a moved
#: chat's copy, which rewinds nothing itself.
_WRITES = {"aupdate_state", "write_turn_boundary"}


def _writers(sources: dict[str, str]) -> list[str]:
    """Innermost functions that write a thread's state (:data:`_WRITES`) and
    neither call ``rewind_memory`` nor are declared."""
    out = []
    for rel, text in sources.items():
        tree = ast.parse(text)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            nested = {id(n) for n in ast.walk(fn) if n is not fn and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
            own = [c for c in calls if not any(id(p) in nested for p in _parents(fn, c))]
            names = {c.func.attr for c in own}
            names |= {c.func.id for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
            if (names & _WRITES and "rewind_memory" not in names and rel not in NOT_A_REWIND
                    and f"{rel}:{fn.name}" not in NOT_A_REWIND):
                out.append(f"{rel}:{fn.name}")
    return sorted(out)


def _parents(root: ast.AST, target: ast.AST) -> list[ast.AST]:
    """The nodes between *root* and *target* (to tell a nested function's call)."""
    path: list[ast.AST] = []

    def walk(node: ast.AST) -> bool:
        if node is target:
            return True
        for child in ast.iter_child_nodes(node):
            if walk(child):
                path.append(node)
                return True
        return False

    walk(root)
    return [p for p in path if p is not root]


def test_every_graph_state_writer_rewinds_memory():
    sources = {}
    for pkg in ("kazma-core/kazma_core", "kazma-ui/kazma_ui", "kazma-gateway/kazma_gateway"):
        for p in (REPO / pkg).rglob("*.py"):
            text = p.read_text(encoding="utf-8", errors="replace")
            if any(f"{write}(" in text for write in _WRITES):
                sources[p.relative_to(REPO).as_posix()] = text
    assert _writers(sources) == []


def test_the_old_undo_is_caught():
    """Negative control: the undo before 2026-10-13."""
    old = (
        "async def _handle_undo(thread_id, config):\n"
        "    snap = await graph.aget_state(config)\n"
        "    messages = list(snap.values['messages'])\n"
        "    messages.pop()\n"
        "    await graph.aupdate_state(config, {'messages': messages})\n"
    )
    assert _writers({"g.py": old}) == ["g.py:_handle_undo"]
    gateway = "kazma-gateway/kazma_gateway/agent_handler/graph.py"
    assert _writers({gateway: old}) == [f"{gateway}:_handle_undo"]


def test_an_abort_marker_is_known_in_both_forms_a_row_takes():
    from langchain_core.messages import SystemMessage

    from kazma_core.agent.steer import abort_messages, is_abort_marker

    note = abort_messages([MESSAGES[0]])[-1]
    assert is_abort_marker(note) and is_abort_marker(SystemMessage(content=note["content"]))
    assert not is_abort_marker({**note, "role": "user"}) and not is_abort_marker(MESSAGES[1])


def test_an_abort_that_cannot_name_the_open_turn_takes_none(monkeypatch):
    from kazma_ui.turn_abort import _question, aborted_turn

    first = {**MESSAGES[0], "turn_uid": "first"}
    assert _question({"messages": [first], "turn_uid": "second"}) is None
    assert _question({"messages": [first, {**first, "content": "/steer today", "turn_uid": "second"}]}) is None
    snap = SimpleNamespace(next=("n",), values={"messages": [first]})
    assert aborted_turn(THREAD, snap, _question(snap.values)) == 1
    monkeypatch.setattr("kazma_ui.active_turns.is_turn_running", lambda thread: True)
    assert aborted_turn(THREAD, snap, _question(snap.values)) == 0
