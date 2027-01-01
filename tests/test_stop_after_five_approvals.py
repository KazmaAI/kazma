"""Five approved cards without a result end the request with one question (2027-01-01)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent import approval_stop, task_ledger, task_preset
from kazma_core.agent.steer import push_soft_steer
from kazma_core.safety import hitl, side_effects
from kazma_ui.i18n import t

from tests.test_a_blocked_step_waits_for_the_person import _saved, _step, runtime  # noqa: F401 -- a fixture
from tests.test_answered_card_decides_its_calls import _answer, _Script, _tool_grant, _turn, world  # noqa: F401
from tests.test_approval_card_says_why import _graph
from tests.test_approve_runs_what_was_shown import gates, kazma  # noqa: F401 -- fixtures
from tests.test_commitment_clarify_card import seeded  # noqa: F401 -- a memory "in 2 days" is unclear beside

WORDS = ("sea", "sun", "moon", "tree", "rain", "wind", "star", "lake", "hill", "road", "sand", "snow")
NIGHT = (["generate_image"] * 5 + ["request_path_access"] + ["python_exec"] * 4 + ["file_write"]
         + ["browser_navigate"] * 3 + ["generate_pdf", "download_image", "read_url"])  # one night's calls
ASK = {"en": "Make a poster for the spring fair and post it to X", "ar": "صمم ملصقا لمعرض الربيع وانشره على إكس"}
SHELL, QUESTION = ["shell_exec"], "task.approval_stop.question"


class _Model(_Script):  # makes the planned rounds; asked for an answer without tools, says *last*
    async def chat(self, messages=None, tools=None, *args, **kwargs):
        if tools:
            return await super().chat(messages, tools, *args, **kwargs)
        return SimpleNamespace(content=self.last, tool_calls=[], finish_reason="stop", model="", usage={}, cost_usd=0)


@pytest.fixture
def play(world, monkeypatch):  # noqa: F811
    """Play rounds of calls, each card answered by *answers* (approved once they run out)
    on a graph built anew over the saved steps. ``answers=None``: a grant for the shell."""
    from kazma_core.agent.tool_registry import LocalToolRegistry
    from langgraph.checkpoint import memory
    monkeypatch.setattr("kazma_core.safety.call_preflight.call_refusal", AsyncMock(return_value=None))
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "1")
    monkeypatch.setattr(memory, "InMemorySaver", Mock(return_value=memory.InMemorySaver()))
    async def run(rounds, *, text=ASK["en"], last="", answers=(), thread="t-five"):
        rounds, ran, tools = [[r] if isinstance(r, str) else r for r in rounds], [], LocalToolRegistry(False)
        model = _Model([[(n, {"path": w, "command": w, "timing": "2d"}) for n in r] for r, w in zip(rounds, WORDS * 2)])
        model.last = last
        for name in {name for r in rounds for name in r}:
            async def tool(_name=name, **_kw):
                ran.append(_name)
                return "done"
            tools.register_function(name, tool, description=name)
        world.thread(thread)
        if answers is None:
            _tool_grant(thread, "shell_exec")
        snap, cards, answers = await _turn(_graph(model, tools), thread, text), 0, list(answers or ())
        while any(task.interrupts for task in snap.tasks):
            cards, said = cards + 1, answers.pop(0) if answers else True
            if isinstance(said, str):
                push_soft_steer(thread, said)
            snap = await _answer(_graph(model, tools), thread, approved=bool(said), extra={"timed_out": said is None})
        return SimpleNamespace(cards=cards, ran=ran, messages=snap.values["messages"])
    return run


@pytest.mark.parametrize("lang", ["en", "ar"])
async def test_that_nights_calls_end_after_the_fifth_card_in_one_question(play, lang):
    night = await play(NIGHT, text=ASK[lang])
    assert (night.cards, night.ran) == (5, NIGHT[:10]), "a picture asks no card: the folder and the code used five"
    *_, told, said = [m["content"] for m in night.messages if m["role"] in ("tool", "assistant")]
    fact, files, question = said.split("\n\n")
    assert (fact, question) == (t("task.approval_stop.missing", lang), t(QUESTION, lang)) and "sea, sun" in files
    assert "'file_write' was NOT executed" in told and "python_exec ×4" in told
    both = "\n\n".join(t("task.approval_stop.missing", x) for x in ("ar", "en"))
    for text, facts, last, ends in ((ASK[lang], fact, claim := "I posted it to X. Shall I go on?", claim),
                                    (ASK[lang], fact, "Wait.", t(QUESTION, lang)), ("كتاب book", both, claim, claim)):
        said = (await play(NIGHT, text=text, last=last, thread=text + last)).messages[-1]["content"]
        assert said.startswith(facts) and said.endswith(ends), "what the model says is no proof"


@pytest.mark.parametrize(("rounds", "answers", "cards", "ran"), [
    (["file_write"] * 7, (), 7, 7),
    (SHELL * 4 + ["file_write"] + SHELL * 7, (), 10, 10),
    ([["shell_exec", "python_exec", "web_search"]] * 6, (), 5, 15),  # a round is one card, and is stopped as a whole
    (SHELL * 9, (True, False) * 2, 7, 5),
    (SHELL * 9, (True, None), 2, 1),  # an expiry (None) ends the turn itself
    (SHELL * 6 + ["python_exec"] * 5, None, 5, 11),
    (SHELL * 9, (True, True, "Take the small one"), 8, 8),  # the person's words during the turn start the count anew
    (SHELL * 5 + ["schedule_task"], (), 5, 5),  # nor is the question card of an unclear reminder shown
])
async def test_only_approved_cards_without_a_result_count(play, seeded, rounds, answers, cards, ran):  # noqa: F811
    done = await play(rounds, answers=answers, text="Run the scripts, then remind me in 2 days")
    assert (done.cards, len(done.ran)) == (cards, ran)
    assert rounds[-1] != "schedule_task" or done.messages[-1]["content"].endswith(t(QUESTION, "en"))


async def test_ten_commands_ask_once_and_go_on_means_five_more(play):
    first = await play(SHELL * 10)
    assert first.cards == 5 and t("chat.hitl_allow_tool", "en") in first.messages[-1]["content"]
    assert (await play(SHELL * 10, text="Go on")).cards == 5
    unread = {"tools": [{"name": "shell_exec"}], "card_notes": [{"code": "text_missing"}]}  # it has Deny alone
    assert approval_stop._standing_button(unread, SHELL) == ""


async def test_a_long_task_or_an_unreadable_count_stops_nothing(play, monkeypatch, caplog):
    monkeypatch.setattr(task_ledger, "turn_uses_task_budget", lambda _t: True)
    for thread, preset in (("t-long", Mock(return_value="long")), ("t-unread", Mock(side_effect=OSError("unread")))):
        monkeypatch.setattr(task_preset, "chat_preset", preset)
        assert (await play(SHELL * 7, thread=thread)).cards == 7
    assert approval_stop.cards_used_up({"cards_without_result": 9}) is False
    assert "the card is shown" in caplog.text and "counting anew" in caplog.text


async def test_a_plan_waits_for_the_answer_and_continue_opens_its_step(runtime):  # noqa: F811
    from kazma_core.agent.task_check import task_check_node
    from kazma_core.agent.task_parking import apply_blocked_step_answer
    _saved(runtime, "t-plan", _step(runtime, "s1", "running"), _step(runtime, "s2", "pending"))
    out = await task_check_node({"thread_id": "t-plan", "approval_stop": "?", "exit_cause": "breaker", "messages": []})
    led = runtime.get_ledger_store().active_for("t-plan")
    assert out["next_node"] == "respond" and led.waits_for_information
    assert apply_blocked_step_answer(led, "continue", is_continuation=True) == "continue"
    assert [s.status for s in led.steps] == ["running", "pending"] and led.task_state == "running"


def test_every_tool_says_whether_it_leaves_a_result(monkeypatch):
    def unjudged():
        return [name for name in hitl.TOOL_TIERS if side_effects._result_by_register(name) is None]
    assert unjudged() == [] and side_effects.NO_RESULT <= set(hitl.TOOL_TIERS)
    monkeypatch.setitem(hitl.TOOL_TIERS, "made_up_tool", "danger")
    assert unjudged() == ["made_up_tool"]
    assert [side_effects.leaves_result(name) for name in ("mcp__pw__browser_click", "mcp__a__write_file")] == [False, True]
    commit = {"arguments": {"c": {"command": "git commit -m done"}}, "pressed": 1}
    failed = {"tool_call_id": "c", "name": "file_write", "content": "Error: the disk is full"}
    for text, left in (("done", []), ("nothing to commit\n[exit code: 1]", ["shell_exec"])):
        results = [failed, {"tool_call_id": "c", "name": "shell_exec", "content": text}]
        assert approval_stop.cards_after({}, ["shell_exec"], results=results, **commit) == left


@pytest.mark.parametrize("surface", ["web", "telegram"])
async def test_the_web_chat_and_a_chat_app_ask_after_five_cards(kazma, monkeypatch, surface):  # noqa: F811
    from kazma_gateway.agent_handler.graph import create_graph_handler
    from kazma_gateway.gateway import IncomingMessage
    from kazma_ui.session_manager import get_session_manager
    monkeypatch.setattr(side_effects, "NO_RESULT", side_effects.NO_RESULT | {"wipe_probe"})
    async with kazma(*[[word] for word in WORDS]) as app:
        send, web = AsyncMock(return_value=True), surface == "web"
        handler = create_graph_handler(graph=app.graph, manager=SimpleNamespace(send=send, adapters=[]))
        def says(text):
            return handler(IncomingMessage("telegram", "telegram:user", text, context_metadata={"thread_id": "t-app"}))
        async def until(read):
            for _ in range(500):
                if found := read(await app.cards()):
                    return found
                await asyncio.sleep(0.02)
        def questions(_cards):
            said = ([m["content"] for m in get_session_manager().get("s-shown").messages] if web
                    else [call.args[0].text for call in send.await_args_list])
            return [text for text in said if t(QUESTION, "en") in text]
        await (app.asks("clean up", [WORDS[0]]) if web else says("clean up"))
        for word in WORDS[:5]:
            gate = await until(lambda cards, w=word: [gate for gate, calls in cards if calls == [w]])
            await (says(f"/hitl approve t-app~{gate[0]}") if not web else
                   app.http.post(f"/api/approve/{app.thread}", json={"action": "approve", "interrupt_id": gate[0]}))
        assert len(await until(questions)) == 1 and await app.cards() == []
        assert app.ran == [f"wipe_probe:{word}" for word in WORDS[:5]]
