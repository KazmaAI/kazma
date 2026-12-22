from __future__ import annotations

from types import SimpleNamespace

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.reply import _asks_about_account, _build_prompt
from kazma_core.x_api.stance import MODE_AUTO, ReplyConfig, Subject, objective_subject


@pytest.mark.parametrize("text", ["are you still broken?", "ليما الحين انت خربان؟ 😂", "انتي للحين خربانة؟"])
def test_focus(text):
    assert _asks_about_account(text)
    messages = _build_prompt(objective_subject(), "An earlier question", "lee", summon_text=text)
    assert "answer the mention" in messages[0]["content"].lower()
    assert "background" in messages[1]["content"].lower()


#: Under a post that already names a card. Eight ask the account. Seven do not.
ABOUT_THE_WORK = (
    "Do you have a store there?",
    "Do you have a store in Cairo?",
    "Do you have a shop in Doha?",
    "Where do you open on Friday?",
    "Do you have a branch here?",
    "هل لديكم فرع هناك؟",
    "هل عندك محل في القاهرة؟",
    "هل لديك ساعات عمل اليوم؟",
)
NOT_THE_WORK = (
    "Do you have any tips?",
    "Do you have any tips for the museums there?",
    "Do you have a favourite museum?",
    "How are you getting to Cairo?",
    "Where do you recommend eating?",
    "هل لديك نصائح للزيارة؟",
    "هل عندك فكرة عن الجو؟",
)


@pytest.mark.parametrize("text", ABOUT_THE_WORK)
def test_a_store_hours_or_price_question_stays_about_the_account(text):
    assert _asks_about_account(text, specific=True, loose=False)


@pytest.mark.parametrize("text", NOT_THE_WORK)
def test_a_courtesy_opener_about_something_else_is_not_the_account(text):
    assert not _asks_about_account(text, specific=True, loose=False)
    assert len(ABOUT_THE_WORK) + len(NOT_THE_WORK) == 15


@pytest.mark.parametrize("text", [
    "Do you have a service dog?",
    "Where do you open your presents?",
    "Do you have a stock of patience?",
    "هل عندك كلب خدمة؟",
    "هل لديك مخزون من الصبر؟",
])
def test_a_work_word_about_something_else_is_not_the_account(text):
    assert not _asks_about_account(text, specific=True, loose=False)


def _cfg():
    desk = Subject(id="desk", target="Travel desk", match=("Travel desk",), side="support", account_voice="we")
    cairo = Subject(id="cairo", target="Cairo", match=("Cairo", "القاهرة"), side="support")
    return ReplyConfig(enabled=True, mode=MODE_AUTO, summoners=(), trigger="", max_replies_per_day=9,
                       max_replies_per_target_per_day=9, cooldown_per_thread_s=0, min_target_followers=0,
                       poll_interval_s=600, subjects=(desk, cairo))


@pytest.mark.parametrize("parent,question", [
    ("I am visiting Cairo.", "Do you have a store there?"),
    ("I am visiting Cairo.", "Do you have a store in Cairo?"),
    ("رحلتي إلى القاهرة", "هل لديكم فرع هناك؟"),
])
async def test_a_store_question_under_a_named_post_is_the_account(monkeypatch, parent, question):
    async def called(_messages):
        raise AssertionError("a store question asked the model")

    monkeypatch.setattr("kazma_core.x_api.subject_choice._model_call", called)
    routed, cards = await reply._choose_account_route(parent, question, _cfg(), SimpleNamespace())
    assert routed.state in ("ready", "composed")
    assert "desk" in {item.id for item in cards}


async def test_tips_under_a_named_post_are_not_the_account(monkeypatch):
    async def called(_messages):
        return SimpleNamespace(content='{"cards":["cairo"],"continues":true,"sure":true}', finish_reason="stop")

    monkeypatch.setattr("kazma_core.x_api.subject_choice._model_call", called)
    routed, cards = await reply._choose_account_route(
        "I am visiting Cairo.", "Do you have any tips?", _cfg(), SimpleNamespace())
    assert "desk" not in {item.id for item in cards}
    assert routed.state != "ready" or cards[0].id != "desk"
