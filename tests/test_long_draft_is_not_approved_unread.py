"""Nobody approves a post, or a set of saved drafts, from a card that did not show all of it.

What can go wrong for the owner: a card cuts a draft after its 600th character, or leaves out the ninth of
ten, and says nothing; "Approve" then publishes, in their name, words they never read. The real store, tool
worker, chat-app senders, press handler and approval record run; only the chat apps are stand-ins.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace

import pytest
from kazma_ui.gate_view import resolve_gate_views
from kazma_ui.hitl_gate_bridge import gate_pending_from_payload, gate_row_to_pending_item, pending_items_from_registry
from kazma_ui.i18n import t

from kazma_core.agent.artifacts import get_artifact_store
from kazma_core.safety.commitment.proposals import PROPOSAL_TOOLS
from kazma_core.safety.hitl_gates import GateRow, live_gates_async
from kazma_core.swarm.approval_card import render_arguments
from kazma_core.swarm.safety import SafetyMiddleware
from kazma_core.x_api import policy
from kazma_core.x_api.config import XCredentials
from tests import test_chat_app_cards_arrive as arrive
from tests.test_chat_approval_card_shows_the_call import APPS, HEAD, apps, chat, read  # noqa: F401 -- the fixtures
from tests.test_hitl_card_readability import _card_of
from tests.test_no_card_no_approve import _typed
from tests.test_swarm_approval_page import _client
from tests.test_swarm_bus_approvals import _until

WRITE = {"name": "file_write", "arguments": {"path": "a.txt", "content": "x"}}
#: The lengths of a call's drafts, for each call of a card; whether a chat app's card has room for all of it (None: nor
#: has the chat above it).
CARDS = {
    "a post that fits": ([[2900]], True),
    "a post too long": ([[3600]], False),
    "drafts too long for the chat": ([[7900] * 27], None),
    "ten drafts that fit": ([[900] + [200] * 9], True),
    "ten drafts too long": ([[500] * 10], False),
    "two posts that fit": ([[350], [350]], True),
    "a post too long among others": ([[900], []], False),
    "three drafts too long among others": ([[500] * 3, []], False),
}


def _draft(name: str, length: int) -> str:
    """*length* characters whose last words are its own."""
    end = f"نهاية المسودة {name}"
    return ("كلمة word " * length)[: length - len(end)] + end


def _calls(sets: list[list[int]]) -> tuple[list[dict], list[str]]:
    """A call for each set of saved drafts (one: a post; more: a write that names the whole set; none: a
    write), and the drafts."""
    calls, drafts = [], []
    for n, lengths in enumerate(sets):
        words = [_draft(f"{n}-{i}", length) for i, length in enumerate(lengths)]
        drafts += words
        saved = get_artifact_store().save_proposal("default", "th-1", "tweets", words) if words else {}
        named = {"proposal_id": saved["proposal_id"]} if words else {}
        calls.append({"name": "x_post", "arguments": {"proposal_id": saved["items"][0]["id"]}} if len(words) == 1 else
                     {**WRITE, "arguments": WRITE["arguments"] | named})
    return calls, drafts


@pytest.fixture(autouse=True)
def _connected_to_x(monkeypatch):
    connected = replace(policy.get_x_config(), enabled=True, credentials=XCredentials("k", "s", "t", "ts"))
    monkeypatch.setattr(policy, "get_x_config", lambda: connected)


def _squeezed(text: str) -> str:
    return "".join(text.split())


@pytest.mark.parametrize("lang", ["ar", "en"])
@pytest.mark.parametrize("kind", CARDS)
def test_a_chat_app_approves_only_drafts_it_showed_to_their_end(chat, monkeypatch, kind, lang):  # noqa: F811
    sets, fits = CARDS[kind]
    calls, drafts = _calls(sets)
    card = {**asyncio.run(_card_of(monkeypatch, *calls)), "card_lang": lang, "interrupt_id": "gate-1"}
    for i, app in enumerate(APPS, 1):  # an approval belongs to one chat, so each app has its own
        bodies, _ident, pressed = chat.card(app, {**card, "interrupt_id": f"gate-{i}"})
        seen = _squeezed(HEAD.sub("", read(app, bodies)[0]))
        assert any("approve" in button for button in pressed) is (fits is not None), f"{app}: {pressed}"
        assert any("deny" in button for button in pressed), f"{app} offers no Deny"
        if fits is not None:
            assert [d[-20:] for d in drafts if _squeezed(d) not in seen] == [], f"{app} approves a draft it did not show"
        else:
            assert _squeezed(t("gateway.hitl.command_cut", lang)) in seen, f"{app} does not say where to approve it"
            how_much = _squeezed(t("gateway.hitl.clip_hidden", lang)).split("{shown}")
            assert re.search(r"[\d,]+".join(map(re.escape, how_much)), seen), f"{app} does not say how much is missing"
    said, recorder = _typed(monkeypatch, "/hitl approve thread~gate-1", card)
    if fits:
        assert recorder.await_args.kwargs["decision"] == "approved"
    else:
        why = "gateway.hitl.command_cut_refused" if fits is None else "gateway.hitl.whole_elsewhere"  # shown in the apps above
        assert said == [t(why, lang)], "a typed approve took what was not shown"
        recorder.assert_not_awaited()
    _said, recorder = _typed(monkeypatch, "/hitl deny thread~gate-1", card)
    assert recorder.await_args.kwargs["decision"] == "denied"


@pytest.mark.parametrize("tool", sorted(PROPOSAL_TOOLS))
def test_a_workers_post_too_long_for_a_chat_card_is_not_offered_there(tool):
    assert render_arguments(json.dumps({"text": _draft("1", 5000)}), tool=tool).complete is False
    assert render_arguments(json.dumps({"text": _draft("1", 200)}), tool=tool).complete is True


@pytest.mark.parametrize("decision", ["approve", "deny"])
def test_a_workers_long_post_is_read_and_answered_on_the_web_page_the_chat_names(apps, monkeypatch, decision):  # noqa: F811
    arrive._bus(monkeypatch, *arrive.PLATFORMS)
    web, post = _client(monkeypatch), {"text": _draft("1", 3000)}

    async def ask() -> bool:
        waiting = asyncio.create_task(SafetyMiddleware(enabled=True).check("x_post", json.dumps(post)))
        await _until(lambda: waiting.done() or all(apps.taken(app) for app in arrive.PLATFORMS))
        links = set()
        for app in arrive.PLATFORMS:
            (body,) = [p["body"] for p in apps.taken(app)]
            told = arrive.shown(app, body)
            assert "واجهة الويب" in told and "web UI" in told, f"{app} does not say where to answer"
            assert not arrive.buttons(app, body), f"{app} approves a post it did not show"
            link = re.search(r"/swarm\?approval=(\S+)", told)
            assert link, f"{app} gives no link to the post"
            links.add(link[1])
        url = f"/api/swarm/approvals/{links.pop()}"
        assert not links, "the apps name different requests"
        view = (await asyncio.to_thread(web.get, url)).json()["approval"]
        assert (json.loads(view["arguments"]), view["status"]) == (post, "pending")
        await asyncio.to_thread(web.post, f"{url}/decide", json={"decision": decision})
        return await waiting

    assert asyncio.run(ask()) is (decision == "approve")


@pytest.mark.parametrize("why", ["no app takes the message", "the page has no record of it"])
def test_a_worker_does_not_wait_for_an_answer_nobody_can_give(apps, monkeypatch, why):  # noqa: F811
    arrive._bus(monkeypatch, *arrive.PLATFORMS)
    if "app" in why:
        apps.answers = {app: ["refused"] * 9 for app in arrive.PLATFORMS}
    else:
        monkeypatch.setenv("KAZMA_GATE_REGISTRY", "off")
    asked = SafetyMiddleware(enabled=True).check("x_post", json.dumps({"text": _draft("1", 3000)}))
    assert asyncio.run(asyncio.wait_for(asked, 9)) is False


def _drawn_again(monkeypatch, calls: list[dict]) -> tuple[dict, dict]:
    """A waiting card as the Dashboard and the chat page draw it again, from its record."""
    card = asyncio.run(_card_of(monkeypatch, *calls))

    async def recorded() -> tuple[dict, dict]:
        await gate_pending_from_payload({**card, "thread_id": "th-1", "interrupt_id": "gate-1"})
        (item,) = await pending_items_from_registry() or []
        (view,) = resolve_gate_views(None, await live_gates_async("th-1"), authoritative=True)
        return item, view.get("payload") or {}

    return asyncio.run(recorded())


def _says_text_is_missing(card: dict) -> bool:
    return "text_missing" in [note["code"] for note in card.get("card_notes") or []]


def test_the_web_page_still_has_every_draft_of_a_card_it_draws_again(monkeypatch):
    """The page a chat app sends the person to draws a waiting card from its record."""
    calls, drafts = _calls([[7900] * 5] * 3)
    item, _view = _drawn_again(monkeypatch, calls)
    shown = [i["text"] for call in item["tools"] for i in call["proposal"]["items"]]
    assert shown == drafts, "the page offers to approve drafts it no longer has"


def test_a_long_call_is_drawn_again_whole(monkeypatch):
    call = {**WRITE, "arguments": {"path": "a.txt", "content": _draft("1", 30_000)}}
    item, view = _drawn_again(monkeypatch, [call])
    assert (item["arguments"], view["args"]) == (call["arguments"],) * 2, "the card asks about a call it does not show"
    assert not _says_text_is_missing(item) and not _says_text_is_missing(view), "it can only be denied, though nothing is missing"


@pytest.mark.parametrize("calls", [1, 3])
def test_a_card_whose_text_the_record_lost_says_so(monkeypatch, calls):
    """Each page then offers Deny alone (tests/js/test_hitl_drafts_whole.js)."""
    write = {**WRITE, "arguments": {"path": "a.txt", "content": _draft("1", 1_700_000 // calls)}}
    for page, card in zip(("the Dashboard", "the chat page"), _drawn_again(monkeypatch, [write] * calls), strict=True):
        assert _says_text_is_missing(card), f"{page} asks to approve a call it cannot show"
        assert card.get("yolo_allowed") is False, f"{page} offers YOLO for a call it cannot show"


def test_a_call_kept_only_in_part_says_so():
    """A call of ``kazma mcp`` has no card in its record, only its arguments."""
    for kept, missing in (('{"text": "كلمة', True), ('{"text": "كلمة"}', False), ("{}", False)):
        item = gate_row_to_pending_item(GateRow(gate_id="g", thread_id="t", tool="x_post", args_json=kept))
        assert _says_text_is_missing(item) is missing, f"the card is wrong about whether text is missing: {kept}"
        assert item["yolo_allowed"] is not missing, f"the card is wrong about YOLO: {kept}"
