"""A chat app's chat on the web: who switches asking off there, and what is said of an approved call that did not run."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent.effect_journal import started_since
from kazma_core.mcp import spec_client
from kazma_core.runs.text import gate_fate_word
from kazma_core.safety.hitl import yolo_holds
from kazma_core.safety.hitl_gates import boot_sweep
from kazma_core.sessions.directory import ThreadOwnerUnavailable
from kazma_core.swarm.approval_card import public_page, web_link
from kazma_gateway.adapters.markup import drawn
from kazma_ui.chat_app_answer import left_approved
from kazma_ui.i18n import t

from tests.test_answered_card_decides_its_calls import world  # noqa: F401
from tests.test_approvals_reach_the_asker import _approve, _state, chat_paused, team  # noqa: F401
from tests.test_approvals_review_fixes import _set_approvers, _wait
from tests.test_chat_app_card_answered_on_the_web import _OWNER_OF, OWNER, RAN, _cut_card

OPERATOR = {**OWNER, "role": "operator", "user_id": "u-dana"}


@asynccontextmanager
async def _routed(monkeypatch, world: Any, routing: Any) -> Any:  # noqa: F811
    """The chat with its card, whose last turn's routing reads as *routing* and whose five-minute row is gone."""
    async with _cut_card(monkeypatch, world) as chat:
        real = await chat.graph.aget_state(chat.config)
        routed = real._replace(values={**real.values, "_gateway": routing})
        monkeypatch.setattr(chat.graph, "aget_state", AsyncMock(return_value=routed))
        chat.rows.get.return_value = None
        yield chat


@pytest.mark.parametrize("words", ["/yolo", "/YOLO on", "/unrestricted", "/unrestricted on", "/long yolo"])
async def test_only_its_owner_switches_asking_off_in_a_chat_apps_chat(monkeypatch, world, words) -> None:  # noqa: F811
    monkeypatch.setattr("kazma_ui.auth._api_token_entry", lambda given: {"id": "t", "role": "operator"})
    async with _cut_card(monkeypatch, world) as chat:
        async def says(text: str, **who: Any) -> str:
            return (await chat.ask("POST", "/api/chat/stream", message=text, session_id=f"s-{chat.thread}", **who)).text

        there = t("chat.command_in_chat_app", "en", app="Telegram")
        for who in ({"session": OPERATOR}, {"session": None, "headers": {"x-api-token": "a-token"}}):
            assert there in await says(words, **who) and not yolo_holds(chat.thread)
        with monkeypatch.context() as now:
            now.setattr(chat.graph, "aget_state", AsyncMock(side_effect=sqlite3.OperationalError("locked")))
            assert t("chat.command_chat_unread", "en") in await says(words) and not yolo_holds(chat.thread)
        assert there not in await says(words) and yolo_holds(chat.thread), "its owner does"
        assert there not in await says("/yolo off", session=OPERATOR) and not yolo_holds(chat.thread), "off is anyone's"


@pytest.mark.parametrize("routing", [{"platform": " Telegram "}, {}, None, {"platform": "web"}])
async def test_a_chat_apps_chat_is_known_however_its_last_turn_reads(monkeypatch, world, routing) -> None:  # noqa: F811
    async with _routed(monkeypatch, world, routing) as chat:
        told = {(await chat.answer(scope=scope, session=OPERATOR)).json()["reason"] for scope in ("yolo", "tool")}
        assert told == {"one_time_only" if routing == {"platform": "web"} else "answer_in_chat_app"}
        if not routing:
            monkeypatch.setattr(_OWNER_OF, Mock(side_effect=ThreadOwnerUnavailable("no store")))
            assert (await chat.answer()).status_code == 503
        assert chat.row().state == "pending" and world.ran == [] and not yolo_holds(chat.thread)


async def test_a_question_of_a_running_turn_is_its_owners_too(monkeypatch, world) -> None:  # noqa: F811
    async with _cut_card(monkeypatch, world) as chat:
        asked = asyncio.get_running_loop().create_future()
        monkeypatch.setitem(spec_client._sampling_pending, chat.thread, {
            "future": asked, "thread_id": chat.thread, "payload": {"interrupt_id": "q1"}})
        assert (await chat.answer(interrupt_id="q1", session=OPERATOR)).status_code == 403 and not asked.done()
        assert (await chat.answer(interrupt_id="q1")).json()["sampling"] and asked.result() is True


@pytest.mark.parametrize("lang", ["en", "ar"])
async def test_an_approved_call_that_did_not_run_is_said_so(monkeypatch, world, lang) -> None:  # noqa: F811
    said = t("gateway.hitl.approved_not_run", lang)
    async with _cut_card(monkeypatch, world, lang) as chat:
        with monkeypatch.context() as now:
            now.setattr("kazma_ui.turn_runtime.invoke_turn", AsyncMock(side_effect=RuntimeError("stopped")))
            assert (await chat.answer()).status_code == 200
        assert chat.told[-1][1]["text"] == said, "the run failed"
        again = (await chat.answer()).json()
        assert (again["reason"], again["error"]) == ("not_run", t("gateway.hitl.approved_not_run", "en"))
        await chat.pressed("approve")
        assert chat.told[-1][1]["text"] == said and world.ran == []
        with monkeypatch.context() as now:
            now.setattr("kazma_ui.active_turns.is_turn_running", lambda _thread: True)
            assert (await chat.answer()).json()["reason"] == "not_pending", "it still runs"
        monkeypatch.setattr("kazma_core.agent.effect_journal.started_since", lambda *_: True)
        await chat.pressed("approve")
        assert gate_fate_word("cut", lang).split(".")[0] in chat.told[-1][1]["text"], "a call that started may have run"


async def test_what_started_is_read_from_the_calls_own_receipts(monkeypatch, world) -> None:  # noqa: F811
    async with _cut_card(monkeypatch, world) as chat:
        assert not started_since(chat.thread, before := time.time())
        assert (await chat.answer()).json()["note"] == t("chat.chat_app_offline", "en", app="Telegram")
        assert world.ran == RAN and started_since(chat.thread, before) and not started_since(chat.thread, time.time())
        assert left_approved(chat.gate) is None, "it is done"
        assert gate_fate_word("cut").split(".")[0] in left_approved(chat.gate, failed=True)("en")
    async with _cut_card(monkeypatch, world) as chat:
        monkeypatch.setattr(chat.phone[1], "connection_state", lambda: ("connected", ""))
        with monkeypatch.context() as now:
            now.setattr("kazma_ui.turn_runtime.invoke_turn", AsyncMock(side_effect=RuntimeError("stopped")))
            assert "note" not in (await chat.answer()).json()
        boot_sweep(0)
        assert (await chat.answer()).json()["reason"] == "not_run", "after a restart too"


def test_with_spaces_the_approver_of_a_card_answers_it_signed_in(monkeypatch, team) -> None:  # noqa: F811
    _set_approvers(team.accounts["reem"], [team.accounts["omar"]])
    monkeypatch.setattr("kazma_ui.hitl_timeout._offline", lambda _app: False)
    with chat_paused(team) as chat:
        chat.hitl_state["graph"].snapshot.values["_gateway"] = {"platform": "telegram"}
        signed_in, factor = team.principals["omar"], "kazma_core.security.second_factor.factor_on"
        for team.principals["omar"] in ({**signed_in, "actor": "auto-cookie"}, {**signed_in, "source": "api_token"}):
            assert _approve(chat, team, "omar").json()["reason"] == "answer_in_chat_app"
        team.principals["omar"] = signed_in
        with monkeypatch.context() as now:
            now.setattr(factor, lambda _account: True)
            assert _approve(chat, team, "omar").status_code == 403, "the second step is on"
        assert _approve(chat, team, "reem").status_code == 403 and _state(chat.gates, chat.gate) == "pending"
        assert _approve(chat, team, "omar").status_code == 200
        _wait(lambda: chat.resumed)
        assert chat.resumed == [(team.space, team.accounts["reem"])], "it goes on as the person who asked"


@pytest.mark.parametrize("address", ["https://k.example/", "http://k.example:8443/kazma", "https://كاظمه.example/a&b"])
async def test_a_cut_card_links_to_the_page_on_its_own_line(monkeypatch, world, address) -> None:  # noqa: F811
    monkeypatch.setenv("KAZMA_PUBLIC_URL", address)
    page = address.rstrip("/") + "/dashboard"
    async with _cut_card(monkeypatch, world) as chat:
        assert page.replace("&", "&amp;") in chat.told[0][1]["text"].splitlines()
    for outside in (f"{page}?x=1", f"{page}/", f"see {page}"):
        assert "<code>http" in drawn("telegram", outside), "an address in someone's words is not pressed"


@pytest.mark.parametrize("address", [
    "", "k.example", "ftp://k.example", "javascript:alert(1)", "//k.example", "https://", "https://me:pw@k.example",
    "https://k.example?x=1", "https://k.example/#top", "https://k.example/\nx", "https://k.ex\u202eample",
    "https://k.example/<b>", "https://k.example:port", "https://[k.example"])
def test_an_address_kazma_cannot_show_gives_no_link(monkeypatch, address) -> None:
    monkeypatch.setenv("KAZMA_PUBLIC_URL", address)
    assert public_page("/dashboard") == "" and web_link("a1") == "/swarm?approval=a1"
