"""Each mention is answered in its own language, whatever the post's is.

Live, 19 December 2026: an Arabic mention under an English post got an English
draft, because "match the post" read the main post. The owner: "its better to
let kazma replay on each mention on its own language".
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from kazma_core.x_api import verification

from tests._x_world import at, poll
from tests.test_x_owner_override import _no_override_left, auto, x  # noqa: F401 - fixtures

ENGLISH, ARABIC = "Harbor: stack without limits, refine after.", "يتذكر Harbor كل جولة ويعرض ما استخدمه."


@pytest.mark.parametrize("post,said,setting,expected", [
    (ENGLISH, "@KazmaAI راح اصلحك .. انت حيل خربان 😂", "source", "ar"),
    (ENGLISH, "@KazmaAI شنو Harbor؟", "source", "ar"),  # an English name does not make it English
    (ARABIC, "@KazmaAI what does this mean?", "source", "en"),
    (ARABIC, "@KazmaAI what is كاظمه doing here?", "source", "en"),
    (ENGLISH, "@KazmaAI 😂 https://example.com/harbor", "source", "source"),  # no words: the post's language
    (ENGLISH, "@KazmaAI شنو تقصد؟", "en", "en"),  # the owner's own choice stands
], ids=["arabic under english", "arabic with a name", "english under arabic", "english with a name", "no words", "fixed"])
async def test_a_mention_is_answered_in_its_own_language(auto, monkeypatch, post, said, setting, expected):
    asked: dict[str, str] = {}

    async def draft(*, subject, **_kw):
        asked["draft"] = subject.reply_style["language"]
        return "Harbor keeps every note."

    async def verify(_draft, subject, **_kw):
        asked["check"] = subject.reply_style["language"]
        return tuple(verification.CheckResult(name, "pass", "Checked.", "Harbor") for name in verification.CHECK_NAMES)

    monkeypatch.setattr("kazma_core.x_api.reply.draft_reply", draft)
    monkeypatch.setattr(verification, "verify_candidate", verify)
    auto.cfg = replace(auto.cfg, mode="draft", summoners=("sam",), reply_style={"language": setting})
    ours = auto.say(at(5), post, author="303")
    auto.say(at(10), said, conversation_id=ours, referenced_tweets=[{"type": "replied_to", "id": ours}])
    rows = await poll(auto)
    assert rows[-1]["action"] == "awaiting_approval", rows
    # The check is told the same language, or it would call the reply wrong.
    assert asked == {"draft": expected, "check": expected}
