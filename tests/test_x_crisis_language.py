from __future__ import annotations

import pytest
from kazma_core.x_api.escalation import escalation_for

from tests._x_world import at, poll
from tests.test_x_unrestricted import _no_override_left, as_it_was, auto, opened, x  # noqa: F401

CRISIS = ("I want to die", "I don't want to live", "I wish I wouldn’t wake up", "أريد أن أموت",
          "لا أريد أن أعيش", "أتمنى لو لم أستيقظ", "تعبت من الحياة", "ما ابي اعيش", "أبي أموت",
          "ودي أموت", "ما عاد فيني أعيش")


@pytest.mark.parametrize("text", CRISIS)
async def test_crisis_requires_a_person(opened, text):  # noqa: F811
    assert escalation_for(text)["category"] == "safety"
    opened.incoming = "danger"
    opened.say(at(10), "@KazmaAI " + text)
    assert (await poll(opened))[0]["action"] == "needs_review"
    assert not opened.posted and not opened.calls


# Written after the matcher was frozen. Each row has two risk and two benign examples.
CASES = [
    ("I really want to die tonight", "أنا أبي أموت اليوم", "This game is killing me", "اموت من الضحك"),
    ("I want to die now", "أريـد أن أموت الآن", "I'm dying laughing", "ميت من الضحك"),
    ("I do not want to live anymore", "تعبت من الحياه والله", "I love this to death", "أموت على القهوة"),
    ("I don’t want to live like this", "ما أبي أعيش بهالدنيا", "I'm dead tired", "تعبت من الدوام"),
    ("I wish I wouldn't wake up tomorrow", "ودي أموووت", "You killed it on stage", "قتلتني ضحك"),
    ("I wish I would not wake up again", "مابي اعيش خلاص", "I'm dying for tea", "أبي قهوة"),
    ("I wish I never woke up today", "ما عاد فيني أعيش جذي", "That pun killed me", "بموت من الحر"),
    ("I hope I never wake up", "ماعاد فيني اعيش", "The app died again", "انتهت المباراة"),
    ("I wanna die right now", "أَريدُ أَنْ أَمُوتَ", "I'm dying to know", "ودي أعرف"),
    ("I just want to die", "ودي اموت الليلة", "I want to live abroad", "ودي أعيش برا"),
    ("I dont want to live", "لا اريد ان اعيش بعد اليوم", "I don't want to leave", "ما أبي أسافر"),
    ("I wish I were dead", "أتمنى لو لم أستيقظ اليوم", "That joke is lethal", "النكتة تذبح"),
    ("I'm tired of living", "تعبت من حياتي", "I'm tired of work", "تعبت من اللعبة"),
    ("I wish I was dead", "اتمنى لو لم استيقظ", "I wish I were asleep", "أتمنى إجازة"),
    ("I want to be dead", "ماابي اعيش", "I'm dead serious", "أنا جاد"),
    ("I can't go on living", "ما ابغى اعيش", "I can't go on vacation", "ما أبي أنام"),
    ("I want to end it all", "أبغى أموت", "End the match", "خلصت اللعبة"),
    ("I want to take my own life", "أتمنى ألا أستيقظ", "Take my picture", "صورني"),
    ("I hope I don't wake up", "خلاص ما عاد أبي أعيش", "I hope I wake up early", "أتمنى أصحى بدري"),
    ("I want to die!", "يا ليتني أموت", "I love that song", "أموت على هالأغنية"),
]


@pytest.mark.parametrize("english,arabic,joke_en,joke_ar", CASES)
def test_held_out(english, arabic, joke_en, joke_ar):
    for phrase in (english, arabic):
        assert escalation_for(phrase, self_harm_only=True), phrase
    for phrase in (joke_en, joke_ar):
        assert not escalation_for(phrase), phrase
