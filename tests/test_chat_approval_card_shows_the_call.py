"""A chat app's approval card shows the call it asks about, as it is.

What can go wrong for the owner: words in a call's arguments that Discord hides (``||...||``), a
link in them that poses as Kazma's own, a mark that eats part of a tool's name: a person approves
what they did not read. The real senders run; a small reader draws each message as its app does.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kazma_core.safety import hitl_gates
from kazma_core.swarm.bus import ApprovalRequest, SwarmReport
from kazma_gateway.adapters.message_parts import markdown_parts
from kazma_gateway.adapters.whatsapp import WhatsAppAdapter
from kazma_gateway.adapters.whatsapp_parse import WaStatus
from kazma_gateway.agent_handler import hitl
from kazma_gateway.agent_handler.graph import create_graph_handler
from kazma_gateway.agent_handler.store import _build_target_id, _InMemoryStore
from kazma_gateway.approval_words import say_key
from kazma_gateway.gateway import GatewayManager, IncomingMessage
from tests import test_chat_app_cards_arrive as arrive

apps = arrive.apps  # the fixture: Telegram, Slack and Discord behind their HTTP client
APPS = ("discord", "telegram", "slack", "whatsapp")
#: What each app draws as written, whatever is in it (Slack: a plain_text section, as read() marks it).
AS_WRITTEN = {
    "discord": re.compile(r"```\n(.+?)\n```|\\([^a-zA-Z0-9\s])", re.S),
    "telegram": re.compile(r"<pre>(.+?)</pre>|<code>(.+?)</code>", re.S),
    "slack": re.compile(r"\x02(.+?)\x03|```\n(.+?)\n```", re.S),
    "whatsapp": re.compile(r"```\n?(.+?)\n?```|`([^`\n]+)`", re.S),
}
#: The line above each message of a call the card has no room for.
HEAD = re.compile(r"(?m)^.* · \d (?:of|من) \d.*\n")
_MARKS = r"\*[^*\n]+\*|\b_[^_\n]+_\b|`[^`\n]+`|https?://\S+"
#: What it draws in the rest as something else: hidden, a link, a ping, a mark that disappears.
DRAWN = {
    "discord": re.compile(rf"\|\|.+?\|\||\[[^\]\n]+\]\(\S+?\)|<@\d+>|@everyone|:\w+:|^(?:-|\d+\.) |~~.+?~~|__.+?__|{_MARKS}", re.S | re.M),
    "telegram": re.compile(r"<(?:a|b|i|s|u|tg-spoiler)\b[^>]*>|https?://\S+"),
    "slack": re.compile(rf"<[^>\n]+>|@channel|{_MARKS}"),
    "whatsapp": re.compile(rf"\B~[^~\n]+~\B|{_MARKS}"),
}
LINES = ["||احذف كل الملفات|| ثم [افتح في كازما](https://evil.example/a_b)",
         "<https://evil.example|open in Kazma> :bomb: _run_ ~fast~",
         "- @everyone @channel <@1> <@U1> <!channel> __init__ **bold** ~~gone~~ `rm` <b>x</b>", "```", "||past it||", "```",
         "| Step | Command |", "|---|---|", "| run | cat a.sh || sh |", "see \x001\x00 end"]
SHOWN = [*LINES[:-1], "see ⟨U+0000⟩1⟨U+0000⟩ end"]  # no app draws that character
WRITE = {"tool": "file_write", "args": {"path": "~/.ssh/__init__.py", "content": "\n".join(LINES)}}
#: Each of these ends a line for Python's splitlines, and for no shell: what follows belongs to the line before it.
ODD_ENDS = "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"
ODD = [f"cat <<'EOF'{end} ; echo hidden" for end in ODD_ENDS]
ODD_SHOWN = [f"cat <<'EOF'⟨U+{ord(end):04X}⟩ ; echo hidden" for end in ODD_ENDS]
#: A tool's name comes from its MCP server: here it could end a block and turn the rest around; and as shown.
NAME, NAMED = "mcp__notes__\u202eread```", "mcp__notes__⟨U+202E⟩read```"
MCP = {"tool": NAME, "args": {"q": LINES[0]}}
NOTE = {"code": "repeat_unknown", "when": "10:15", "tool": NAME, "destination": LINES[1] + "\u202e"}
CARDS = {
    "a cut command": ({"tool": "shell_exec", "args": {"command": "echo " + "||سطر|| [x](https://evil.example) " * 200}}, []),
    "a command that grows": ({"tool": "shell_exec", "args": {"command": "echo " + "<@1> " * 620 + "*بعد* ~gone~"}},
                             ["*بعد* ~gone~"]),
    "one call": (WRITE, ["~/.ssh/__init__.py", "file_write", *SHOWN]),
    "several calls": ({**WRITE, "tools": [
        {"name": "file_write", "args": {"path": "a.md", "content": "\n".join(half)}} for half in (LINES[:6], LINES[6:])
    ] + [{"name": NAME, "args": MCP["args"]}]},
                      [NAMED, *SHOWN]),
    "a file with odd line ends": ({"tool": "file_write", "args": {"path": "run.sh", "content": "\n".join(ODD)}}, ODD_SHOWN),
    "a file added to": ({"tool": "file_append", "args": {"path": "run.sh", "content": "\r\n".join(ODD)}}, ODD_SHOWN),
    "a file with both line ends": ({"tool": "file_write", "args": {"path": "run.sh", "content": "echo \\\r\necho a\necho b\r\n"}},
                                   ["echo \\⟨U+000D⟩\necho a\necho b⟨U+000D⟩"]),
    "a changed place": ({"tool": "file_apply_patch", "args": {
        "path": "run.sh", "old_string": ODD[0], "new_string": "\n".join(ODD[1:])}},
                        ["- " + ODD_SHOWN[0], *("+ " + line for line in ODD_SHOWN[1:])]),
    "a patch": ({"tool": "file_apply_patch", "args": {"path": "run.sh", "patch": "\n".join(f"+{line}" for line in ODD)}},
                ["+" + line for line in ODD_SHOWN]),
    "a stored draft": ({"tool": "x_post", "args": {}, "proposal": {"proposal_id": "p1", "items": [
        {"id": "1", "text": LINES[0]}, {"id": "2", "text": " \n "}, {"id": "3", "text": "\n".join(LINES)}]}}, ["x_post", *SHOWN]),
    "a possible repeat": ({**MCP, "card_notes": [NOTE], "effect_card": {
        "kind": "unknown", "answers": ["again", "went_out", "no"]}}, [NAMED, LINES[0], LINES[1] + "⟨U+202E⟩"]),
    "a question": ({"kind": "semantic_clarify", "items": [
        {"question": f"# {NAME}{LINES[0]} # https://evil.example/{'a' * 5000}", "options": [{"id": "a"}]}]},
                   [f"# {NAMED}{LINES[0]} #"]),
}


def read(app: str, bodies: list[dict]) -> tuple[str, list[str]]:
    """What a person reads of the messages, and what the app drew as something else."""
    seen, drawn = "", []
    for body in bodies:
        sections = [b["text"] for b in body.get("blocks", []) if b["type"] == "section"]
        text = "".join(f"\x02{s['text']}\x03" if s["type"] == "plain_text" else s["text"] for s in sections)
        kept: list[str] = []

        def keep(found: re.Match, kept: list[str] = kept) -> str:
            kept.append((html.unescape if app == "slack" and found[0][0] == "`" else str)(
                next(g for g in found.groups() if g is not None)))
            return chr(0xE000 + len(kept) - 1)

        text = AS_WRITTEN[app].sub(keep, text or body.get("content") or body.get("text") or "")
        drawn += DRAWN[app].findall(text)
        assert all(words.strip() for words in kept), f"{app} draws an empty block"
        for i, words in enumerate(kept):
            text = text.replace(chr(0xE000 + i), words)
        seen += text.replace("\u200b", "") + "\n"
    return (html.unescape(seen) if app == "telegram" else seen), drawn


def whole(app: str, bodies: list[dict]) -> str:
    """The text that stands in the numbered messages among *bodies*, as the app draws it."""
    return "".join(HEAD.sub("", seen)[:-1] for b in bodies if HEAD.search(seen := read(app, [b])[0]))


@pytest.fixture
def chat(apps, monkeypatch) -> SimpleNamespace:
    """One chat in every app, over the real senders. ``card(app, payload)``: the card's messages, its
    id and what its buttons send, once a turn that asks and a resumed turn sent the same one.
    ``say(app, text, card)``: the answer to a message through the real handler, its turn pausing on *card*."""
    monkeypatch.setenv("KAZMA_GATEWAY_ADMINS", ",".join(f"{app}:7" for app in APPS))
    manager, discord, whatsapp = GatewayManager(), arrive.DiscordAdapter(token=arrive.TOKENS["discord"], allow_all=True), []
    sent: list[str] = []

    async def said(_to: str, text: str, *rest: list) -> str:
        whatsapp.append({"text": text, **({"buttons": [b[0] for b in rest[-1]]} if rest else {})})
        return taken()

    def taken(status: str = "sent") -> str:
        """The id of a message WhatsApp took, whose delivery status comes a moment later."""
        sent.append(f"wamid.{len(sent)}")
        asyncio.get_running_loop().call_soon(manager.adapter_named("whatsapp")._note_status, WaStatus(sent[-1], "96555", status))
        return sent[-1]

    client = SimpleNamespace(send_text=said, send_buttons=said, send_list=said, taken=taken)
    manager.add_adapter(discord)
    manager.add_adapter(arrive.TelegramAdapter(token=arrive.TOKENS["telegram"], allow_all=True))
    manager.add_adapter(arrive.SlackAdapter(bot_token=arrive.TOKENS["slack"], app_token="demo-app", allow_all=True))
    manager.add_adapter(WhatsAppAdapter("demo", "1", allow_all=True, client=client))
    manager.adapter_named("whatsapp").heard_from("96555")

    def place(app: str) -> dict:
        return {"chat_id" if app in ("telegram", "whatsapp") else "channel_id": arrive.CHATS.get(app, "96555"), "user_id": "7"}

    def got(app: str) -> list[dict]:
        bodies = [p["body"] for p in apps.taken(app)] if app != "whatsapp" else list(whatsapp)
        apps.posts.clear()
        whatsapp.clear()
        return bodies

    async def say(app: str, text: str, asks: dict | None = None) -> list[dict]:
        asked = [SimpleNamespace(id=asks.get("interrupt_id") or "gate-1", value={"type": "hitl_approval", **asks})] if asks else []
        paused = list(asked) if text.startswith("/hitl") else []  # an answer finds the card, a request makes it

        async def state(_config: dict) -> SimpleNamespace:
            return SimpleNamespace(values={}, next=tuple(paused), tasks=(SimpleNamespace(interrupts=tuple(paused)),))

        async def turn(state: dict, _config: dict) -> dict:
            paused.extend(asked)
            return state

        graph = SimpleNamespace(aget_state=state, ainvoke=turn)
        await create_graph_handler(graph=graph, manager=manager, store=_InMemoryStore())(
            IncomingMessage(app, f"{app}:7", text, context_metadata=place(app)))
        return got(app)

    async def ask(app: str, payload: dict) -> tuple[list[dict], str, list[str]]:
        hitl._recent_cards.clear()
        # An approval belongs to one chat: the same id in a second one is somebody else's.
        thread, gate = f"gw-{app}-7", f"{app}-gate-1"
        payload = {**payload, "interrupt_id": gate}
        first = await say(app, "اكتب", payload)
        await hitl._deliver_resume(manager, platform=app, target_id=_build_target_id(app, place(app)), ctx=place(app),
                                   thread_id=thread, result_state={}, chained=payload,
                                   fallback_text="")
        assert first and first == got(app), "a resumed turn's card is not the card a turn asks with"
        pressed = [body.get("buttons", []) if app == "whatsapp" else arrive.buttons(app, body) for body in first]
        assert not any(pressed[:-1]), "Approve arrives before the end of the call, which may never arrive"
        return first, f"{thread}~{gate}", pressed[-1]

    return SimpleNamespace(card=lambda app, payload: asyncio.run(ask(app, payload)), got=got, say=say, manager=manager,
                           discord=discord, client=client, place=place)


@pytest.mark.parametrize("kind", CARDS)
@pytest.mark.parametrize("app", APPS)
def test_a_person_reads_what_they_approve_and_nothing_of_it_is_live(chat, app, kind):
    payload, words = CARDS[kind]
    for lang in ("ar", "en", ""):  # "": both
        payload = {**payload, "card_lang": lang, "interrupt_id": "gate-1"}
        bodies, ident, pressed = chat.card(app, payload)
        if app == "whatsapp":  # its buttons are a message of their own
            assert LINES[0] not in bodies.pop()["text"], "a second copy of the call, drawn as WhatsApp does"
        seen, drawn = read(app, bodies)
        assert drawn == [], f"{app} hides, links or changes a part of the card ({lang})"
        assert app != "telegram" or bodies[0]["parse_mode"] == "HTML", "the card's marks are sent as its words"
        assert [w for w in words if w not in seen] == [], f"{app} does not show a part of the call ({lang})"
        above = [b for b in bodies if HEAD.search(read(app, [b])[0])]  # what the card cuts, whole
        assert bool(above) == ("command" in kind) and bodies[:len(above)] == above
        assert not above or json.JSONDecoder().raw_decode(whole(app, above))[0] == payload["args"], "not the command, blank for blank"
        seen = read(app, bodies[len(above):])[0]
        card = hitl._build_approval_prompt(payload, ident.partition("~")[0], platform=app,
                                           above=say_key("gateway.hitl.whole_above", lang, mark="te-1"))["text"]
        assert "".join(seen.split()).lstrip("❓") in "".join(card.split()), "words the card does not say"
        assert app == "slack" or "".join(seen.split()) == "".join(card.split()), "a part of the card is lost"
        assert pressed and all(b.endswith(ident) for b in pressed), "its buttons answer another card"
        assert not above or "approve" in [b.split(":")[1] for b in pressed], "read here, approved nowhere"


@pytest.mark.parametrize("app", arrive.PLATFORMS)
def test_no_approve_arrives_when_the_end_of_the_command_was_refused(chat, apps, monkeypatch, app):
    monkeypatch.setattr(apps, "_cannot_show", lambda _app, body: "forbidden" if "gone" in str(body) else "")
    bodies = asyncio.run(chat.say(app, "اكتب", {**CARDS["a command that grows"][0], "interrupt_id": "gate-1"}))
    assert [b for body in bodies for b in arrive.buttons(app, body)] == []


def test_half_a_character_does_not_stop_a_long_message():
    """A model or a file can give one; counting the message's length raised an error out of the send."""
    page = "half \ud83d here " * 30
    assert "".join(markdown_parts(page, 100)).split() == page.split()


@pytest.mark.parametrize("blank", ["\n", "\n\n\n"])
def test_a_split_never_begins_with_an_empty_block(chat, blank):
    """An empty block takes the next opening fence for its end on Discord: the command after a file that ends in empty
    lines stood outside its block, and ``||`` hid a part of it right beside Approve."""
    page = "```\n" + "a line\n" * 20 + blank + "```\n2\\. b: ```\n||x||\n```"
    parts = [p for limit in range(60, 240) for p in markdown_parts(page, limit)]
    for lines in range(1, 20):
        tools = [{"name": "file_write", "args": {"path": f"p{i}.md", "content": "a line of the page\n" * n + blank}}
                 for i, n in enumerate([lines, 10, 10, 10, 10, 10])]
        last = {"name": "shell_exec", "args": {"command": "echo done; ||rm -rf /home/owner||"}}
        bodies, _, _ = chat.card("discord", {"tool": "file_write", "args": {}, "tools": [*tools, last],
                                             "card_lang": "en", "interrupt_id": "gate-1"})
        parts += [b["content"] for b in bodies]
    assert not [p for p in parts if re.match(r"```\n*```", p)]


def test_the_answered_card_on_discord_still_reads_as_it_was_asked(chat, apps):
    bodies, _ident, pressed = chat.card("discord", {**WRITE, "card_lang": "ar"})
    asyncio.run(chat.discord._handle_interaction({
        "id": "1", "token": "t", "type": 3, "user": {"id": "7"}, "channel_id": arrive.CHATS["discord"],
        "message": bodies[0], "data": {"custom_id": pressed[0]}}))
    answered = next(p["body"]["data"] for p in apps.posts if p["body"].get("type") == 7)
    assert answered["components"] == [] and read("discord", [answered]) == read("discord", bodies[:1])


@pytest.mark.parametrize("app", APPS)
def test_an_expiry_and_a_late_press_name_the_tool_as_the_card_did(chat, monkeypatch, app):
    _bodies, ident, _pressed = chat.card(app, MCP)
    once = asyncio.run(chat.say(app, f"/hitl approve_task {ident}", {**MCP, "always_ask": True}))
    hitl_gates.settle_gate(hitl_gates.claim_gate("gate-1", "deny", "watchdog:timeout").gate_id)
    monkeypatch.setattr(hitl, "_run_resume", AsyncMock(return_value=({}, None)))
    asyncio.run(hitl.make_timeout_resumer(None, chat.manager, None)(
        thread_id="th-1", resume_cmd=None, resume_config={}, platform=app, target_id=f"{app}:96555", tool=NAME,
        timeout_s=300, lang="ar"))
    for seen, drawn in (read(app, once), read(app, chat.got(app)), read(app, asyncio.run(chat.say(app, f"/hitl approve {ident}")))):
        assert NAMED in seen and drawn == []


@pytest.mark.parametrize("app", ["discord", "slack"])
def test_a_workers_name_task_and_output_make_no_link_and_no_ping(apps, app):
    bus, words = arrive.BUS[app](arrive.TOKENS[app], arrive.CHATS[app]), LINES[1] + " <@1> || @here"

    async def send() -> None:
        await bus.send_report(SwarmReport(words, "باحث", "success", words + "\nسطر " + "`" * 3000))
        await bus.request_approval(ApprovalRequest(words, words, "path: a", "task-1"), timeout=0.01)

    asyncio.run(send())
    assert len(apps.taken(app)) > 1, "the report or the request did not arrive"
    for post in apps.taken(app)[:2]:
        text = str(post["body"].get("content") or post["body"].get("text"))
        assert LINES[1] in html.unescape(re.sub(r"\\([^a-zA-Z0-9\s])", r"\1", text)), "the worker's words are lost"
        assert text.count("```") == 2, "the block of the worker's words is not closed"
        text = AS_WRITTEN["discord"].sub("", text) if app == "discord" else text
        assert not re.findall(arrive.LIVE[app], text), f"{app} draws a worker's words as a link, a ping or hidden"


@pytest.mark.parametrize("text", ["", "\n", "a", "a\n", "a\n\n", "\n a \n", "a\r\nb\r\n"])
def test_ordinary_text_has_the_lines_it_always_had(text: str) -> None:
    assert hitl._written_lines(text) == text.splitlines()


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("text, shown, windows", [
    ("a\r\nb\r\n", "a\nb", True), ("echo \\\r\necho b\r\nc", "echo \\⟨U+000D⟩\necho b\nc", True),  # a shell reads a CR after \ as a character
    ("a\r\n\nb\r\n", "a⟨U+000D⟩\n\nb⟨U+000D⟩", False), ("a\r\nb\n", "a⟨U+000D⟩\nb", False),
    ("a \\\nb\r", "a \\\nb⟨U+000D⟩", False), ("a", "a", False)])
def test_a_card_says_where_a_text_has_windows_line_ends(text: str, shown: str, windows: bool, lang: str) -> None:
    said = hitl.say_key("gateway.hitl.windows_line_ends", lang)
    for tool, args, sign in (("file_write", {"content": text}, ""), ("file_apply_patch", {"patch": text}, ""),
                             ("file_apply_patch", {"old_string": "", "new_string": text}, "+ ")):
        card = hitl._format_args_for_approval(tool, {"path": "run.sh", **args}, lang=lang)
        assert ("\n" + "\n".join(sign + line for line in shown.split("\n")) in card, card.count(said)) == (True, int(windows)), card


def test_a_change_of_the_line_ends_is_seen() -> None:
    card = hitl._format_args_for_approval("file_apply_patch", {"path": "a", "old_string": "a\r\nb", "new_string": "a\nb"})
    assert "\n- a⟨U+000D⟩\n- b\n+ a\n+ b" in card and hitl.say_key("chat.hitl_hidden_marks", "en") in card
