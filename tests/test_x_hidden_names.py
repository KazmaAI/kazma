"""A card name stays visible through stacked Arabic clitics."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from kazma_core.x_api import reply
from kazma_core.x_api.stance import MODE_AUTO, ReplyConfig, Subject
from kazma_core.x_api.subject_choice import _hidden_alias

CAIRO = Subject(id="cairo", target="Cairo", match=("Cairo", "القاهرة"), side="support")
DOHA = Subject(id="doha", target="Doha", match=("Doha", "الدوحة"), side="support")
DESK = Subject(id="desk", target="Travel desk", match=("Travel desk",), side="support", account_voice="we")

#: Eight questions where the card is under one or two clitics.
HIDDEN = (
    "وبالقاهرة متاحف حلوة؟",
    "وللقاهرة متاحف حلوة؟",
    "وللدوحة متاحف حلوة؟",
    "فبالقاهرة متاحف كثيرة؟",
    "وبالدوحة كورنيش طويل؟",
    "فوبالدوحة متاحف؟",
    "فللدوحة رحلة قريبة؟",
    "وبالقاهرة وللدوحة معا؟",
)
#: Seven ordinary sentences. They begin with the same letters and are not a card.
ORDINARY = (
    "وكتاب جديد عن الطبخ",
    "فنجان قهوة على الطاولة",
    "ولد صغير في السوق",
    "بالبحر الموج عالي",
    "للناس موعد اليوم",
    "كبير هذا المتحف",
    "A large book before lunch",
)


def _cfg():
    return ReplyConfig(enabled=True, mode=MODE_AUTO, summoners=(), trigger="", max_replies_per_day=9,
                       max_replies_per_target_per_day=9, cooldown_per_thread_s=0, min_target_followers=0,
                       poll_interval_s=600, subjects=(DESK, DOHA, CAIRO))


@pytest.mark.parametrize("question", HIDDEN)
def test_two_clitics_do_not_hide_a_card_name(question):
    assert _hidden_alias(question, (CAIRO, DOHA))
    routed, cards = reply._account_route("موضوع عام", question, _cfg(), SimpleNamespace())
    assert routed.state == "hold" and cards == ()


@pytest.mark.parametrize("question", ORDINARY)
def test_an_ordinary_word_that_begins_with_a_clitic_is_not_a_card(question):
    assert not _hidden_alias(question, (CAIRO, DOHA))
    routed, cards = reply._account_route("A general topic.", question, _cfg(), SimpleNamespace())
    assert routed.state == "objective" and cards
    assert len(HIDDEN) + len(ORDINARY) == 15


def test_one_clitic_still_shows_the_card_and_an_english_word_does_not():
    assert _hidden_alias("بالقاهرة متاحف حلوة؟", (CAIRO, DOHA))
    assert not _hidden_alias("before the large market", (CAIRO, DOHA))
    assert not _hidden_alias("I know a wonderful book for the class", (CAIRO, DOHA))
