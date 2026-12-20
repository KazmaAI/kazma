from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.reply_style import bind_style, contract_mismatch

from tests._x_world import at, poll
from tests.test_x_unrestricted import _no_override_left, as_it_was, auto, opened, x  # noqa: F401


@pytest.mark.parametrize("language,length,text,bad", [
    ("ar","short","مرحبا بكم",False), ("en","short","مرحبا بكم",True),
    ("bilingual","short","Hello. مرحبا.",False), ("bilingual","full","Hello",True),
    ("en","standard","One. Two. Three.",True), ("en","full","One. Two. Three.",False)])
def test_contract(language,length,text,bad):
    assert contract_mismatch(text, {"language":language,"length":length}) is bad


async def test_three_rewrites_then_final_safety(opened, monkeypatch):  # noqa: F811
    opened.cfg = replace(opened.cfg, reply_style={"language":"ar","length":"short"})
    writer = AsyncMock(side_effect=["Harbor English answer " + str(i) for i in range(4)])
    monkeypatch.setattr(reply, "draft_reply", writer)
    opened.say(at(10), "@KazmaAI Harbor")
    await poll(opened)
    assert writer.await_count == 4 and opened.posted[0]["text"] == "Harbor English answer 3"
    assert "Harbor English answer 3" in opened.calls[-1]


async def test_mismatch_waits(auto, monkeypatch):  # noqa: F811
    from tests.test_x_owner_override import _turn

    _turn(True)
    auto.cfg = replace(auto.cfg, reply_style={"language":"ar","length":"short"})
    card = replace(auto.cfg.subjects[0], reply_style={"dialect":"الكويتية"})
    assert bind_style(card,replace(auto.cfg,reply_style={"length":"full"})).reply_style["length"] == "full"
    auto.say(at(10), "@KazmaAI Harbor")
    assert (await poll(auto))[0]["action"] == "awaiting_approval"
    assert not auto.posted
