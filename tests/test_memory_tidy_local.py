"""A cloud model reviews only what no conversation with a local model told."""
from __future__ import annotations

import asyncio
import time
from unittest.mock import Mock

import pytest
from kazma_core.agent.graph_tool_worker import tool_worker_node
from kazma_core.agent.state import initial_supervisor_state
from kazma_core.agent.tool_builtins.memory import register_memory_tools
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.memory import tidy_propose, tidy_store
from kazma_core.memory.tidy_graph import read_space

from tests.test_memory_local_model import models  # noqa: F401
from tests.test_memory_queue_retries import mem  # noqa: F401
from tests.test_memory_tidy import StubModel, _review

FIRST = 1780317000


def _topic(mem, marks, tenant="default"):
    for n, mark in enumerate(marks, 1):
        mem.db.execute("INSERT INTO episodes(id,tenant_id,session_id,turn_number,created_at,user_text,local_model) "
                       "VALUES (?,?,'orchid',?,?,'garden',?)",
                       (tenant + str(n), tenant, n, FIRST + n, "home:alpha" if mark == "L" else None))


@pytest.mark.parametrize("route", ["cloud", "local", "proxy", "never", "legacy"])
def test_what_a_cloud_model_is_shown(mem, models, route):
    _topic(mem, "CCCC" if route == "never" else "LCCC")
    _topic(mem, "CLCC", tenant="elsewhere")
    soon = FIRST - 10
    for name, n, at in (("orchid", 1, soon), ("rose", 2, soon), ("unknown", None, soon), ("unsaved", 9, soon),
                        ("before", None, 1)):
        mem.db.execute("INSERT INTO entities(id,type,name,aliases_json) VALUES (?,'concept',?,?)",
                       (name, name, '["private spelling"]'))
        mem.db.execute("INSERT INTO beliefs(id,subject,predicate,object,source_session,source_turn,valid_from,"
                       "ingested_at,predicate_type) VALUES (?,?,'grows',?,'orchid',?,1,?,'set')",
                       (name, name, name + " passage", n, at))
    mem.db.commit()
    if route == "legacy":
        mem.db.execute("DROP INDEX idx_episodes_local")
        mem.db.execute("ALTER TABLE episodes DROP COLUMN local_model")
    stub = StubModel({})
    stub.config.base_url = models[int(route in ("local", "proxy"))].config.base_url
    if route == "proxy":
        stub._direct_base_url = models[0].config.base_url
    run = _review(stub)
    assert run["status"] == "done" and len(stub.prompts) == 2
    assert all("rose" in p and "before" in p for p in stub.prompts) and "rose passage" in stub.prompts[0]
    whole = route in ("local", "never", "legacy")
    for text in ("orchid", "orchid passage", "private spelling", "unknown", "unsaved"):
        assert any(text in p for p in stub.prompts) == whole, text
    assert run["stop_reason"] == ("" if whole else "local_only")


def test_the_newest_facts_are_shown_first(mem, models):
    _topic(mem, "LCCC")
    for n in range(12):  # ids that sort another way than the days they were told
        mem.db.execute("INSERT INTO beliefs(id,subject,predicate,object,source_session,source_turn,valid_from,"
                       "ingested_at,predicate_type) VALUES (?,'rose','note',?,'orchid',2,?,?,'set')",
                       (f"{n * 5 % 12:02}", f"note {n}.", FIRST + n, FIRST + n))
    mem.db.execute("INSERT INTO entities(id,type,name) VALUES ('rose','concept','rose')")
    mem.db.commit()
    shown = _shown_to_a_cloud_model(models)
    assert "note 11." in shown and "note 0." not in shown


def _shown_to_a_cloud_model(models):
    stub = StubModel({})
    stub.config.base_url = models[0].config.base_url
    assert _review(stub)["status"] == "done"
    return "\n".join(stub.prompts)


def _tool(name, arguments, *, said="hello", model=""):
    """Run a memory tool as the turn "now" runs it, answered by the local *model* or by a cloud one."""
    registry = LocalToolRegistry()
    register_memory_tools(registry)
    state = initial_supervisor_state(thread_id="orchid", tenant_id="default")
    state.update(messages=[{"role": "user", "content": said, "turn_uid": "now"}], turn_uid="now",
                 memory_route={"uid": "now", "local_model": model},
                 tool_calls_pending=[{"id": "call-1", "name": name, "arguments": arguments}])
    out = asyncio.run(tool_worker_node(state, tool_executor=registry, tracer=Mock(), hitl_config=None))
    assert '"ok": true' in out["messages"][-1]["content"], out["messages"][-1]


@pytest.mark.parametrize("model, shown", [("home:alpha", False), ("", True)])
def test_what_a_tool_stored_carries_the_mark_of_its_turn(mem, models, model, shown):
    _tool("memory_link_entities", {"subject": "orchid", "predicate": "part_of", "object": "greenhouse"},
          said="Remember that the orchid is part of the greenhouse", model=model)
    text = _shown_to_a_cloud_model(models)
    assert ("orchid" in text, "greenhouse" in text) == (shown, shown)


@pytest.mark.parametrize("said, days, shown", [("lily is white", 0, False), ("The Orchid is white", 0, True),
                                               ("lily is white", 3, True)])
def test_a_name_from_a_merge_is_shown_when_the_turn_says_it_or_the_merge_is_older(mem, models, said, days, shown):
    now = time.time()
    for n, (text, mark) in enumerate((("my orchid", "home:alpha"), (said, None)), 1):
        mem.db.execute("INSERT INTO episodes(id,session_id,turn_number,created_at,user_text,local_model) "
                       "VALUES (?,'orchid',?,?,?,?)", (text, n, now, text, mark))
    for name in ("orchid", "lily"):
        mem.db.execute("INSERT INTO entities(id,type,name) VALUES (?,'concept',?)", (name, name))
    mem.db.execute("INSERT INTO beliefs(id,subject,predicate,object,source_session,source_turn,valid_from,ingested_at,"
                   "predicate_type) VALUES ('fact','lily','colour','white','orchid',2,1,?,'set')", (now,))
    mem.db.commit()
    _tool("memory_merge_entities", {"source_id": "lily", "target_id": "orchid"})
    mem.db.execute("UPDATE entity_merges SET requested_at=requested_at-?, resolved_at=resolved_at-?", (days * 86400,) * 2)
    mem.db.commit()
    assert ("orchid" in _shown_to_a_cloud_model(models)) == shown


def test_a_name_joined_with_the_person_hides_nothing(mem, models):
    _topic(mem, "LC")
    for name in ("user", "sam", "lily"):
        mem.db.execute("INSERT INTO entities(id,type,name) VALUES (?,'person',?)", (name, name))
    mem.db.execute("INSERT INTO beliefs(id,subject,predicate,object,source_session,source_turn,valid_from,ingested_at,"
                   "predicate_type) VALUES ('fact','user','waters','lily','orchid',2,1,?,'set')", (FIRST,))
    mem.db.commit()
    _tool("memory_merge_entities", {"source_id": "sam", "target_id": "user"})
    assert "lily" in _shown_to_a_cloud_model(models)


def test_a_turn_is_found_by_its_chat_and_number(mem, models):
    _topic(mem, "LC")
    mem.db.execute("INSERT INTO beliefs(id,subject,predicate,object,source_session,source_turn,valid_from,ingested_at,"
                   "predicate_type) VALUES ('fact','lily','colour','white','orchid',2,1,?,'set')", (FIRST,))
    mem.db.commit()
    asked, opened = [], tidy_store.open_state

    def traced():
        conn = opened()
        conn.set_trace_callback(asked.append)
        return conn

    g = read_space("default")[1]
    mem.mp.setattr(tidy_store, "open_state", traced)
    assert tidy_propose._cloud_graph(g).facts
    plan = " ".join(row[3] for row in mem.db.execute(
        "EXPLAIN QUERY PLAN " + next(sql for sql in asked if "LEFT JOIN episodes" in sql)))
    assert "session_id=? AND turn_number=?" in plan, plan
