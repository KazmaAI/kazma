"""Turn-by-turn controls with the same graph, question and memory on both sides of the gate."""
from __future__ import annotations

import asyncio
import json
import subprocess
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.safety.card_notes import LOCAL_WORDS
from kazma_core.safety.commitment.resume import build_resume_command
from kazma_core.spaces.scope import bind_scope
from kazma_core.time_travel import checkpoint_payload_from_snapshot
from kazma_gateway.agent_handler.hitl import _build_approval_prompt
from langgraph.checkpoint.memory import MemorySaver

from tests.test_about_me_suggestions import _fact
from tests.test_approvals_reach_the_asker import team  # noqa: F401
from tests.test_long_runs_stage2d_safety_and_acceptance import _build_real_graph, _FakeResp, _NoopControls, _TC
from tests.test_memory_local_sharing import MARK
from tests.test_scheduled_clarify_card import CHAT_JS, _js_functions
from tests.test_memory_tools_fenced import _no_models, mem  # noqa: F401


@pytest.fixture(params=[("en", "Tell me about Orchid", "harbor", "Answered"),
                        ("ar", "أخبرني عن الزهور", "ميناء", "أجبتك")])
def case(request, mem, monkeypatch):
    lang, text, secret, answer = request.param
    client = NS(config=NS(model="test", base_url="https://public.example"), provider_name="test",
                chat=AsyncMock(return_value=_FakeResp(answer)))
    monkeypatch.setattr("kazma_core.agent.graph_supervisor._turn_client", AsyncMock(return_value=(client, "test")))
    monkeypatch.setattr("kazma_core.agent.intent.config.intent_engine_enabled", lambda: False)
    monkeypatch.setattr("kazma_core.observability.llm_ledger.arecord_llm_call", AsyncMock())
    graph = _build_real_graph(client, runtime_on=False, checkpointer=MemorySaver())
    value = text.split()[-1] + " " + secret
    bid = _fact(mem.db, "lives_in", value, tenant="default")
    mem.db.execute("UPDATE beliefs SET metadata_json=? WHERE id=?", (MARK, bid))
    mem.db.commit()
    state = dict(thread_id="chat", iteration=0, max_iterations=5, tenant_id="default",
                 messages=[dict(role="user", content=text)])

    async def run(data=None, thread="chat", target=graph):
        return await target.ainvoke(data or state, {"configurable": {"thread_id": thread}})

    return NS(**locals())


def _reply(result, choice):
    pause, = result["__interrupt__"]
    return build_resume_command(pause.value, semantic_option=choice, interrupt_id=pause.id)


@pytest.mark.parametrize("line,option", [
    ("y\n", "yes"), ("yes\n", "yes"), ("نعم\n", "yes"), ("n\n", "no"), ("no\n", "no"), ("لا\n", "no"),
    ("\n", "cancel"), ("", "cancel"), ("a\n", "cancel"), (None, "cancel")])
def test_terminal_input(line, option, monkeypatch, capsys):
    from kazma_cli.ask import _hitl_decide_tty
    from kazma_core.agent.local_memory_consent import _card

    card = _card("أخبرني", "id")
    monkeypatch.setattr("sys.stdin.isatty", lambda: line is not None)
    monkeypatch.setattr("sys.stdin.readline", lambda: "y\n" if line is None else line)
    assert _hitl_decide_tty(card, stdin_consumed=False) == {"semantic_option": option}
    prompt = capsys.readouterr().err
    assert "--yolo" not in prompt and "Allow" not in prompt
    if line is not None:
        assert card["message"] + " [y/n]" in prompt


@pytest.fixture
def terminal(case, monkeypatch):
    from tests.test_long_runs_stage2d_safety_and_acceptance import _NoopControls

    controls = _NoopControls()
    agent = NS(llm=case.client, system_prompt="You are Kazma.", tools=NS(get_tool_definitions=list),
               cost_breaker=controls, authority=controls, tracer=controls, config=NS(raw={}))
    monkeypatch.setattr("kazma_core.cli.ask._boot_env", lambda **kw: None)
    monkeypatch.setattr("kazma_core.agent_runner.load_config", dict)
    monkeypatch.setattr("kazma_core.agent_runner.KazmaAgent", lambda cfg: agent)
    monkeypatch.setattr("kazma_core.safety.hitl.get_hitl_config", lambda raw: {"enabled": True})
    monkeypatch.setattr("kazma_core.agent.task_runtime_config.task_runtime_enabled", lambda: False)
    monkeypatch.setattr("kazma_core.safety.yolo.enable_yolo", lambda *a, **kw: {"active": True})
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "1")
    return case


@pytest.mark.parametrize("answer", ["y", "n", "yolo"])
def test_ask_chat(terminal, answer, monkeypatch, capsys):
    from kazma_cli.ask import run
    from tests.test_cli_allow_always_grants_one_tool import _Tty

    c = terminal
    monkeypatch.setattr("sys.stdin", _Tty(f"{c.text}\n{answer}\n{c.text}\n/new\n{c.text}\nn\n/exit\n"))
    yolo = answer == "yolo"
    assert run(["--yolo", c.text] if yolo else ["--no-stream"]) == 0
    out, err = capsys.readouterr()
    assert err.count("[y/n]") == (0 if yolo else 2)
    assert out.count(c.answer) == (1 if yolo else 3)
    seen = [c.secret in str(call) for call in c.client.chat.await_args_list]
    assert seen == ([False] if yolo else [answer == "y", answer == "y", False])


@pytest.mark.parametrize("answer", ["allow-once", "reject-once", "cancelled", "yolo"])
async def test_editor_chat(terminal, answer):
    from kazma_core.cli import ask

    c, state = terminal, ask.AcpSessionState()
    outcome = {"outcome": "cancelled"} if answer == "cancelled" else {"outcome": "selected", "optionId": answer}
    rpc = Mock(call=AsyncMock(return_value={"outcome": outcome}))
    for i in range(2):
        await ask._acp_run_prompt(rpc, state, sid="chat", prompt=c.text, msg_id=i, yolo=answer == "yolo", workspace="")
    assert rpc.call.await_count == {"cancelled": 2, "yolo": 0}.get(answer, 1)
    for call in rpc.call.await_args_list:
        method, request = call.args
        assert method == "session/request_permission"
        assert request["toolCall"]["title"] == LOCAL_WORDS["chat.local_memory"][c.lang]
        assert request["options"] == [
            {"optionId": "allow-once", "name": LOCAL_WORDS["chat.local_yes"][c.lang], "kind": "allow_once"},
            {"optionId": "reject-once", "name": LOCAL_WORDS["chat.local_no"][c.lang], "kind": "reject_once"}]
    assert [c.secret in str(call) for call in c.client.chat.await_args_list] == [answer == "allow-once"] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["yes", "no"])
async def test_answer(case, choice):
    c = case
    paused = await c.run()
    assert not c.client.chat.called
    card = paused["__interrupt__"][0].value
    assert c.secret not in str(card)
    item, = card["items"]
    app = _build_approval_prompt(card, "chat")
    assert item["question"] == LOCAL_WORDS["chat.local_memory"][c.lang] and item["question"] in app["text"]
    assert [row[0]["text"] for row in app["markup"]["inline_keyboard"]] == [
        LOCAL_WORDS["chat.local_" + opt][c.lang] for opt in ("yes", "no")]
    script = _js_functions(CHAT_JS.read_text(encoding="utf-8")) + f"\nconst window={{}}, item={json.dumps(item)};"
    script += "console.log(JSON.stringify([semanticQuestion(item), ...item.options.map(semanticOptionLabel)]))"
    page = subprocess.check_output(["node", "-e", script], timeout=30, encoding="utf-8")
    assert json.loads(page) == [item["question"], *[row[0]["text"] for row in app["markup"]["inline_keyboard"]]]
    assert c.mem.db.execute("SELECT access_count FROM beliefs WHERE id=?", (c.bid,)).fetchone()[0] == 0
    done = await c.run(_reply(paused, choice))
    await c.run()
    assert c.client.chat.await_count == 2
    for call in c.client.chat.await_args_list:
        assert (c.secret in str(call)) == (choice == "yes")
    uses = c.mem.db.execute("SELECT access_count FROM beliefs WHERE id=?", (c.bid,)).fetchone()[0]
    assert uses == (2 if choice == "yes" else 0)
    assert checkpoint_payload_from_snapshot(done, "chat")["local_memory_answers"] == done["local_memory_answers"]
    fork = checkpoint_payload_from_snapshot(done, "fork")
    assert fork["local_memory_mode"] == "closed"
    assert "__interrupt__" in await c.run({**fork, **c.state, "thread_id": "fork"}, "fork")
    with bind_scope("default", "someone"):
        assert "__interrupt__" in await c.run()


@pytest.mark.asyncio
async def test_local_and_unanswered(case):
    c = case
    c.client.config.base_url = "http://127.0.0.1"
    await c.run()
    assert c.secret in str(c.client.chat.await_args)
    c.client.config.base_url = "https://public.example"
    paused = await c.run()
    replacement = await c.run()
    assert "__interrupt__" in replacement
    await c.run(_reply(replacement, "cancel"))
    assert c.secret not in str(c.client.chat.await_args)
    assert "__interrupt__" in paused
    again, = (await c.run())["__interrupt__"]
    await c.run(build_resume_command(again.value, approved=True, interrupt_id=again.id))
    assert c.secret not in str(c.client.chat.await_args) and "__interrupt__" in await c.run()
    done = await c.run(target=_build_real_graph(c.client, runtime_on=False))
    assert c.secret not in str(c.client.chat.await_args)
    assert done["messages"][-1]["content"] == c.answer + "\n\n" + LOCAL_WORDS["chat.local_omitted"][c.lang]


@pytest.mark.asyncio
async def test_no_difference(case, monkeypatch):
    c, other_replicas = case, []
    monkeypatch.setattr("kazma_core.memory.recall._merge_remote_state_hits", lambda *_, episodes, beliefs, **__: (
        other_replicas.append(1) or (episodes, beliefs)))
    await c.run({**c.state, "messages": [{"role": "user", "content": "volcanoes براكين"}]})
    assert c.client.chat.await_count == 1 and c.secret not in str(c.client.chat.await_args)
    _fact(c.mem.db, "lives_in", c.value, tenant="default")
    await c.run()
    assert c.client.chat.await_count == 2 and c.secret in str(c.client.chat.await_args) and not other_replicas
    c.mem.db.execute("DELETE FROM beliefs WHERE id=?", (c.bid,))
    c.mem.db.commit()
    await c.run()  # Nothing is marked any more: the turn reads as it always did.
    assert c.client.chat.await_count == 3 and c.secret in str(c.client.chat.await_args) and other_replicas


def test_only_the_asker(team):
    from kazma_core.agent.local_memory_consent import _card
    from kazma_core.spaces.approvals import NOT_YOURS, answer_refusal
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID

    with bind_scope(team.space, team.accounts["reem"]):
        card = _card("Hello", "request")
        assert card["answered_by"] == [team.accounts["reem"]]
        tools = [card["items"][0]["tool"]]
        assert not answer_refusal(team.space, card["asker"], tools)
        for who in (team.accounts["omar"], OWNER_ACCOUNT_ID):
            assert answer_refusal(team.space, card["asker"], tools, caller=who) == NOT_YOURS


@pytest.fixture
def tools(case, monkeypatch):
    from kazma_core.agent.graph_builder import build_supervisor_graph
    from kazma_core.agent.tool_builtins.memory import register_memory_tools
    from kazma_core.agent.tool_registry import LocalToolRegistry
    from kazma_core.safety import hitl

    c, controls = case, _NoopControls()
    c.registry = LocalToolRegistry(include_builtins=False)
    register_memory_tools(c.registry)
    c.writes = []

    monkeypatch.setitem(hitl.TOOL_TIERS, "write_probe", "danger")
    c.registry.register_function("write_probe", lambda: c.writes.append(1) or "Written", description="Write once")
    c.registry.execute = AsyncMock(wraps=c.registry.execute)
    c.other = "Tell me about volcanoes" if c.lang == "en" else "أخبرني عن البراكين"
    c.state["messages"][0]["content"] = c.other
    c.search = _TC("s", "memory_search", {"query": c.text})
    c.again = _TC("t", "memory_search", {"query": c.text, "limit": 4})

    def plan(*steps, pause=True):
        c.client.chat.side_effect = [*(_FakeResp(tool_calls=list(step)) for step in steps), _FakeResp(c.answer)]
        c.graph = build_supervisor_graph(
            llm=c.client, system_prompt="base", tool_definitions=c.registry.get_tool_definitions(),
            tool_executor=c.registry, cost_breaker=controls, authority=controls, tracer=controls,
            checkpointer=MemorySaver() if pause else None, hitl_config={"enabled": True}, task_runtime_on=False)

    c.plan = plan
    c.go = lambda data=None: c.run(data, target=c.graph)
    c.uses = lambda: c.mem.db.execute("SELECT access_count FROM beliefs WHERE id=?", (c.bid,)).fetchone()[0]
    return c


def _results(done):
    return [m["content"] for m in done["messages"] if m["role"] == "tool"]


@pytest.fixture
def sharing(monkeypatch):
    from kazma_core.config_store import get_config_store

    store = get_config_store()
    snapshot = store.snapshot
    switch = NS(on=False, reads=0)

    def read(key):
        if key == "memory.share_local_and_cloud":
            switch.reads += 1
            if switch.on is None:
                raise OSError("offline")
            return {key: switch.on}
        return snapshot(key)

    monkeypatch.setattr(store, "snapshot", read)
    return switch


@pytest.mark.asyncio
async def test_share_for_one_turn(tools, sharing, monkeypatch):
    from kazma_core.agent import local_memory_consent as consent

    c = tools
    c.state["messages"][0]["content"] = c.text
    c.plan([c.search])
    sharing.on = True
    with monkeypatch.context() as patch:
        for name in ("_marked", "_differs"):
            patch.setattr(consent, name, Mock(wraps=getattr(consent, name)))
        patch.setattr(consent, "_tool_differs", lambda *_: pytest.fail("already marked"))
        done = await c.go()
        assert consent.may_retry_open(c.client, c.state, done)
        assert consent._marked.call_count == consent._differs.call_count == 1 and done["local_memory_used"]
    assert sharing.reads == 1 and not done.get("local_memory_answers")
    first, last = c.client.chat.await_args_list
    assert c.secret in str(first.kwargs["messages"])
    result, = _results(last.kwargs)
    assert c.secret in result and "left out" not in result
    assert done["messages"][-1]["content"] == c.answer
    sharing.on = False
    paused = await c.go()
    assert paused["__interrupt__"][0].value["items"][0]["question_kind"] == "local_memory"
    assert sharing.reads == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["yes", "no"])
async def test_share_preserves_answer(case, sharing, choice):
    c = case
    sharing.on = None
    paused = await c.run()
    assert not c.client.chat.called
    await c.run(_reply(paused, choice))
    assert sharing.reads == 1 and (c.secret in str(c.client.chat.await_args)) == (choice == "yes")
    for enabled in (True, False):
        sharing.on = enabled
        done = await c.run()
        assert not done.get("__interrupt__") and done["local_memory_answers"] == {"": choice}
        assert (c.secret in str(c.client.chat.await_args)) == (enabled or choice == "yes")
    assert sharing.reads == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["scheduled", "a2a", "headless"])
async def test_share_where_nobody_can_answer(case, sharing, where):
    c = case
    c.state.update({"scheduled": {"scheduled_occurrence": "daily"}, "a2a": {"thread_id": "a2a-1"}}.get(where, {}))
    graph = _build_real_graph(c.client, runtime_on=False) if where == "headless" else c.graph
    for sharing.on in (True, False):
        done = await c.run(target=graph, thread=c.state["thread_id"] + str(sharing.on))
        assert not done.get("__interrupt__") and (c.secret in str(c.client.chat.await_args)) == sharing.on


@pytest.mark.asyncio
async def test_unmarked_prompt_unchanged(case, sharing, monkeypatch):
    c = case
    c.mem.db.execute("UPDATE beliefs SET metadata_json='{}'")
    c.mem.db.commit()
    await c.run()
    sent = c.client.chat.await_args.kwargs["messages"]
    assert c.secret in str(sent) and sharing.reads == 1

    async def ordinary(*args):
        return {"local_memory_mode": "open", "local_memory_notice": False}, asyncio.to_thread

    monkeypatch.setattr("kazma_core.agent.local_memory_consent.prepare", ordinary)
    await c.run(thread="control")
    assert sent == c.client.chat.await_args.kwargs["messages"]


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["yes", "no"])
@pytest.mark.parametrize("prompt_first", [False, True])
async def test_one_decision(tools, choice, prompt_first):
    c = tools
    c.plan([c.search], [c.again])
    if prompt_first:
        c.state["messages"][0]["content"] = c.text
    paused = await c.go()
    assert c.client.chat.await_count == int(not prompt_first)
    assert not _results(paused) and not c.registry.execute.called and not c.uses()
    card = paused["__interrupt__"][0].value
    assert card["items"][0]["question_kind"] == "local_memory" and card["card_lang"] == c.lang
    assert c.secret not in str(card) and not card["yolo_allowed"]
    done = await c.go(_reply(paused, choice))
    assert len(_results(done)) == 2 and c.registry.execute.await_count == 2
    assert c.uses() == (2 + int(prompt_first) if choice == "yes" else 0)
    assert not done["consecutive_refusals"] and not done["circuit_breaker_tripped"] and not done["cards_without_result"]
    c.client.chat.side_effect = [_FakeResp(tool_calls=[c.search]), _FakeResp(c.answer)]
    c.state["messages"][0]["content"] = c.other if prompt_first else c.text
    later = await c.go()
    assert len(_results(later)) == 1 and c.client.chat.await_count == 5
    for result in _results(done) + _results(later):
        assert (c.secret in result) == (choice == "yes")
        assert ("said no" in result and "must not guess" in result) == (choice == "no")


@pytest.mark.asyncio
@pytest.mark.parametrize("approve", [True, False])
async def test_two_cards(tools, approve, monkeypatch):
    c = tools
    c.plan([_TC("w", "write_probe", {}), c.search])
    paused = await c.go()
    assert not c.writes and not c.registry.execute.called
    monkeypatch.setattr("kazma_core.agent.local_memory_consent._tool_differs", lambda *_: pytest.fail("replayed"))
    second = await c.go(_reply(paused, "yes"))
    card, = second["__interrupt__"]
    assert card.value["tools"][0]["name"] == "write_probe" and not c.registry.execute.called and not c.writes
    done = await c.go(build_resume_command(card.value, approved=approve, interrupt_id=card.id))
    assert c.writes == [1] * approve and c.uses() == 1 and c.secret in str(_results(done))


@pytest.mark.asyncio
async def test_an_answer_for_another_card_opens_nothing(tools):
    c = tools
    c.plan([_TC("w", "write_probe", {}), c.search])
    paused, = (await c.go())["__interrupt__"]
    second = await c.go(build_resume_command(paused.value, approved=True, interrupt_id=paused.id,
                                             choices={"approved": True, "calls": ["w", "s"]}))
    assert second["__interrupt__"][0].value["tools"][0]["name"] == "write_probe" and not c.writes


@pytest.mark.asyncio
async def test_the_last_of_many_reads_asks_too(tools):
    c = tools
    c.plan([*(_TC(f"m{i}", "memory_search", {"query": c.other, "limit": i + 1}) for i in range(4)), c.search])
    paused = await c.go()
    assert paused["__interrupt__"][0].value["items"][0]["question_kind"] == "local_memory"
    done = await c.go(_reply(paused, "yes"))
    assert [c.secret in text for text in _results(done)] == [False] * 4 + [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["cancel", "scheduled", "headless", "both"])
async def test_unanswered_tool(tools, kind):
    c = tools
    c.plan([c.search], [c.again], pause=kind != "headless")
    if kind in ("scheduled", "both"):
        c.state["scheduled_occurrence"] = "test"
    if kind == "both":
        c.state["messages"][0]["content"] = c.text
    done = await c.go()
    if kind == "cancel":
        done = await c.go(_reply(done, "cancel"))
    assert not done.get("local_memory_answers") and c.secret not in str(c.client.chat.await_args)
    assert len(_results(done)) == 2 and all("hasn't allowed them here" in text for text in _results(done))
    assert done["messages"][-1]["content"] == c.answer + "\n\n" + LOCAL_WORDS["chat.local_omitted"][c.lang]
    if kind == "cancel":
        c.client.chat.side_effect = [_FakeResp(tool_calls=[c.search])]
        assert "__interrupt__" in await c.go()


@pytest.mark.asyncio
async def test_tool_askers(tools, team, monkeypatch):
    c = tools
    monkeypatch.setattr("kazma_core.safety.hitl.yolo_holds", lambda *_: True)
    c.mem.db.execute("UPDATE beliefs SET tenant_id=? WHERE id=?", (team.space, c.bid))
    c.mem.db.commit()
    c.state["tenant_id"] = team.space
    c.plan([c.search])
    for who, answer in (("reem", "yes"), ("omar", "no")):
        with bind_scope(team.space, team.accounts[who]):
            c.client.chat.side_effect = [_FakeResp(tool_calls=[c.search]), _FakeResp(c.answer)]
            pause = await c.go()
            assert pause["__interrupt__"][0].value["answered_by"] == [team.accounts[who]]
            done = await c.go(_reply(pause, answer))
            assert (c.secret in str(_results(done))) == (answer == "yes")
    assert done["local_memory_answers"] == {team.accounts["reem"]: "yes", team.accounts["omar"]: "no"}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["equal", "local", "switch", "unmarked"])
async def test_step_visibility(tools, kind):
    c = tools
    if kind == "unmarked":
        c.mem.db.execute("UPDATE beliefs SET metadata_json='{}'")
        c.mem.db.commit()
    if kind == "equal":
        c.search.arguments["query"] = c.other
    else:
        c.client.config.base_url = "http://127.0.0.1"
    c.plan([c.search, _TC("w", "write_probe", {})])
    pause, = (await c.go())["__interrupt__"]
    assert pause.value["tools"][0]["name"] == "write_probe"
    if kind in ("switch", "unmarked"):
        c.client.config.base_url = "https://public.example"
    done = await c.go(build_resume_command(pause.value, approved=True, interrupt_id=pause.id))
    assert c.uses() == int(kind != "equal")
    assert (c.secret in str(c.client.chat.await_args)) == (kind in ("local", "unmarked"))
    tool, = [m for m in done["messages"] if m.get("tool_call_id") == "s"]
    assert ("left out" in tool["content"]) == (kind == "switch")


def test_every_memory_reader_asks():
    import inspect

    from kazma_core.agent.local_memory_consent import MEMORY_READERS
    from kazma_core.agent.tool_registry import LocalToolRegistry

    def reads(fn, seen):
        if not inspect.isfunction(fn) or fn in seen:
            return False
        seen.add(fn)
        # Also follow the names of imported readers and helpers passed to to_thread.
        if set(fn.__code__.co_names) & {"open_reader", "recall", "search_transcripts", "read_episode",
                                        "list_memories", "list_chats", "read_chat"}:
            return True
        bound = inspect.getclosurevars(fn)
        return any(reads(other, seen) for other in (*bound.nonlocals.values(), *bound.globals.values())
                   if getattr(other, "__module__", None) == fn.__module__)

    registry = LocalToolRegistry()
    registry.register_function("planted", lambda: NS().search_transcripts(), description="Control")
    readers = {t["name"] for t in registry.list_tools() if reads(registry.get_tool(t["name"]).func, set())}
    # Mixed mutators must never run in previews, even though they also have read actions.
    assert readers - {"memory_admin", "memory_purge_empty_entities"} == MEMORY_READERS | {"planted"}


@pytest.mark.asyncio
async def test_preview_limit_and_failure(tools, monkeypatch, caplog):
    from kazma_core.agent import local_memory_consent as consent
    from kazma_core.diagnostic_scope import active_diagnostic
    from kazma_core.memory import recall

    c, previews, original = tools, [], recall.recall

    def search(query, **kw):
        if active_diagnostic():
            assert kw["local_only"]
            previews.append(active_diagnostic())
            if query == c.text:
                raise RuntimeError(c.secret)
        return original(query, **kw)

    monkeypatch.setattr(recall, "recall", search)
    misses = [dict(name="memory_search", arguments={"query": c.other})] * 3
    hit = dict(name="memory_search", arguments={"query": c.text})
    with pytest.raises(RuntimeError):
        await consent._tool_differs(c.registry, [*misses, hit])
    assert previews == [*["local_closed", "local_open"] * 3, "local_closed"]
    c.plan([c.search])
    done = await c.go()
    assert "preview unavailable" in caplog.text and c.secret not in caplog.text
    assert "No relevant memories" in _results(done)[0] and not c.uses()


@pytest.mark.parametrize("name", ["memory_list", "memory_admin"])
def test_only_current_results_change(name):
    from kazma_core.agent.local_memory_consent import omit_open_results

    calls = [dict(role="assistant", tool_calls=[dict(id="m", function={"name": name})]),
             dict(role="tool", tool_call_id="m", content="secret")]
    messages = [*calls, dict(role="user", content="next"), *calls]
    omit_open_results({"iteration": 2, "local_memory_mode": "open"}, messages)
    assert messages[1]["content"] == "secret" and "secret" not in messages[-1]["content"]
