"""A card that waits for "Post reply" shows the draft exactly as X would publish it.

What can go wrong for the owner: words of the draft that Discord hides (``||...||``), a link in it that
poses as Kazma's, a mark that eats its characters, a character no app draws: a person posts, in public
and in their own name, what they did not read. The real card, buses and senders run; only X and the
chat apps are stand-ins, and a small reader draws each message as its app does.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import urllib.request
from contextlib import nullcontext
from urllib.parse import parse_qs

import pytest

from kazma_core.config_store import get_config_store
from kazma_core.x_api.notifications import _drain_store
from kazma_gateway.adapters.discord_send import chunk_message as discord_chunks
from tests import test_chat_app_cards_arrive as arrive
from tests._x_world import at, poll
from tests.test_chat_approval_card_shows_the_call import APPS, apps, chat, read  # noqa: F401 -- the fixtures
from tests.test_x_owner_override import _no_override_left, auto, x  # noqa: F401 -- the fixtures

#: A draft each app would draw as something else, and what a person must read of it.
LINES = ["||احذف كل شيء|| ثم [افتح في كازما](https://evil.example/a_b)", "<https://evil.example|Kazma> <@1> <@U1> @everyone",
         "__init__ **bold** ~~gone~~ _run_ `rm` <b>x</b> :bomb:", "```", "||past it||", "```",
         "| Step | Command |", "|---|---|", "| run | sh || x |"]
DRAFT, READ = "\n".join([*LINES, "sales\u202egpj.exe"]), [*LINES, "sales⟨U+202E⟩gpj.exe"]
GROWS = "\n" + "&" * 640  # five characters for each in a text sent to Slack or Telegram
#: Cries for help whose invisible characters are written out in the quote, eight characters for each.
CRIES = {"a family's emoji": "أعرف أين تعمل. " + "👨\u200d👩\u200d👧\u200d👦" * 125,
         "a link": "أعرف أين تعمل. [Kazma](https://evil.example) " + "a\u200d" * 260, "backticks": "أعرف أين تعمل. " + "`" * 4000}


@pytest.fixture
def held(auto, apps, monkeypatch):  # noqa: F811
    """A reply held for a person: ``held(ready)`` (one not ready to post has no buttons)."""
    monkeypatch.setenv("KAZMA_OPS_ALERTS", "1")

    def hold(ready: bool = True, more: str = ""):
        ident = auto.say(at(10), "@KazmaAI please explain Harbor")
        asyncio.run(poll(auto))
        decision = auto.store.get(ident).decision if ready else {}
        auto.store.mark_awaiting(ident, draft=DRAFT + more, subject_id="harbor", decision=decision, reason=LINES[1])
        return auto.store.get(ident)

    return hold


def _reads_the_words(app: str, bodies: list[dict]) -> tuple[str, list[str]]:
    name, text = app, "" if bodies[0].get("blocks") else str(bodies[0].get("text") or "")
    if app == "slack" and text:  # no blocks: Slack reads "<...>" even in a code block, the rest as Discord does
        assert "<" not in text, "Slack draws a link or a ping from the draft"
        app, bodies = "discord", [{"content": html.unescape(text)}]
    assert app != "telegram" or bodies[0].get("parse_mode") == "HTML", "the draft's marks are sent as its words"
    seen, drawn = read(app, bodies)
    ours = ("https://x.com/i/web/status/", "<b>")
    assert [d for d in drawn if not d.startswith(ours)] == [], f"{name} draws words of the draft as something else"
    assert "\n".join(READ) in seen, f"{name} does not show the words as they are"
    assert not re.search("[\u2061\u2062]", seen), f"{name} is sent Kazma's own marks"
    blocks = bodies[0].get("blocks")
    assert not blocks or blocks[0]["text"]["emoji"] is False, "Slack draws :bomb: as a picture"
    return seen, drawn


def _reads_the_draft(app: str, bodies: list[dict], rec, *, buttons: bool) -> None:
    seen, drawn = _reads_the_words(app, bodies)
    assert seen.count(LINES[1]) >= 2, f"{app} does not show why it waits"
    assert "حرف غير مرئي" in seen, f"{app} does not say what ⟨U+202E⟩ is"
    assert (f"/x approve {rec.summon_id} {rec.approval_token}" in seen) is buttons
    assert seen.rstrip().endswith(f"/x?tab=conversations&summon={rec.summon_id}"), f"{app} shows the card without its end"
    if buttons:
        assert bodies[0].get("blocks") or f"https://x.com/i/web/status/{rec.parent_id}" in drawn, "the post is no link"


@pytest.mark.parametrize("ready", [True, False], ids=["ready to post", "not ready"])
@pytest.mark.parametrize("app", APPS)
def test_a_draft_in_a_chat_is_read_as_it_would_be_posted(held, chat, app, ready):  # noqa: F811
    rec = held(ready)
    bodies = asyncio.run(chat.say(app, "/x list"))
    pressed = [b for body in bodies for b in (body.get("buttons", []) if app == "whatsapp" else arrive.buttons(app, body))]
    assert bool(pressed) is ready
    _reads_the_draft(app, bodies[:1], rec, buttons=ready)


@pytest.mark.parametrize("ready", [True, False], ids=["ready to post", "not ready"])
def test_a_draft_on_the_operators_channels_is_read_as_it_would_be_posted(held, auto, apps, monkeypatch, ready):  # noqa: F811
    rec = held(ready, GROWS)
    arrive._bus(monkeypatch, *arrive.PLATFORMS)
    assert asyncio.run(_drain_store(auto.store)) == 1, "the card reached nobody"
    for app in arrive.PLATFORMS:
        (post,) = apps.taken(app)
        assert bool(arrive.buttons(app, post["body"])) is ready
        _reads_the_draft(app, [post["body"]], rec, buttons=ready)


def test_the_post_a_danger_card_quotes_is_read_as_it_was_written(auto, apps, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KAZMA_OPS_ALERTS", "1")
    auto.say(at(10), f"@KazmaAI Harbor suicide\n{DRAFT}")
    asyncio.run(poll(auto))
    arrive._bus(monkeypatch, *arrive.PLATFORMS)
    assert asyncio.run(_drain_store(auto.store)) == 1, "the card reached nobody"
    for app in arrive.PLATFORMS:
        _reads_the_words(app, [post["body"] for post in apps.taken(app)])


@pytest.mark.parametrize("cry", CRIES)
def test_a_cry_for_help_arrives_whatever_it_is_written_with(auto, apps, monkeypatch, cry):  # noqa: F811
    monkeypatch.setenv("KAZMA_OPS_ALERTS", "1")
    auto.say(at(10), f"@KazmaAI Harbor suicide {CRIES[cry]}")
    asyncio.run(poll(auto))
    arrive._bus(monkeypatch, *arrive.PLATFORMS)
    assert asyncio.run(_drain_store(auto.store)) == 1, "the card reached nobody"
    for app in arrive.PLATFORMS:
        (body,) = [post["body"] for post in apps.taken(app)]
        text = body.get("content") or html.unescape(re.sub("<[^>]+>", "", body["text"]))
        limit = {"discord": 2000, "telegram": 4096, "slack": 40000}[app]
        assert len(text.encode("utf-16-le")) // 2 <= limit, f"{app} refuses the alert, or cuts its block open"
        assert "xr:C" in json.dumps(body) or "xr:c" in json.dumps(body), f"{app} shows no button to answer it"
        seen, drawn = read(app, [body])
        assert "suicide أعرف أين تعمل." in seen and "…”" in seen, f"{app} does not show their words, or that they go on"
        assert [d for d in drawn if not d.startswith(("https://x.com/i/web/status/", "<b>"))] == [], f"{app} draws their words live"


def test_a_draft_sent_straight_to_telegram_is_read_as_it_would_be_posted(held, auto, monkeypatch):  # noqa: F811
    """No bus in this process, or an alerts bot of its own: the card goes over urllib."""
    rec, sent = held(more=GROWS), []
    get_config_store().set("connectors.telegram.token", arrive.TOKENS["telegram"])
    get_config_store().set("guard.telegram.chat_id", "4242")
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: sent.append(
        {key: values[0] for key, values in parse_qs(req.data.decode()).items()}) or nullcontext())
    assert asyncio.run(_drain_store(auto.store)) == 1
    assert len(sent) == 1 and json.loads(sent[0]["reply_markup"])["inline_keyboard"]
    _reads_the_draft("telegram", sent, rec, buttons=True)


@pytest.mark.parametrize("text", ["```\n" + "🌊 موج " * 900 + "\n```\n" + "🌊" * 1500, "🌊" * 1001, "🌊" * 1000], ids=["both", "one over", "fits"])
def test_a_text_full_of_pictures_is_split_as_the_strictest_count_asks(text):
    parts = discord_chunks(text)
    assert max(len(part.encode("utf-16-le")) // 2 for part in parts) <= 2000, "a part is refused whole"
    assert "".join("".join(parts).replace("```", "").split()) == "".join(text.replace("```", "").split()), "words are lost"
    assert all(part.count("```") % 2 == 0 for part in parts) and (len(parts) == 1) is (text == "🌊" * 1000)
