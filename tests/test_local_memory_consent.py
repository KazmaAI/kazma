"""Turn-by-turn controls with the same graph, question and memory on both sides of the gate."""
from __future__ import annotations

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
from tests.test_long_runs_stage2d_safety_and_acceptance import _build_real_graph, _FakeResp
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
