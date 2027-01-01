"""An approval card that hides something says how many parts, in the card's language and in the form the number takes:
in every chat app, on the web, in the terminal and on a swarm worker's card."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from kazma_core.safety.card_notes import cards_for_storage, note_lines
from kazma_core.security.approval_args import mask_notes
from tests._js_source import js_function_body
from tests.test_approval_card_says_why import JS, _node, _run, _text, needs_node, worker  # noqa: F401 - a fixture
from tests.test_cut_command_deny_only import _card, _prompt
from tests.test_outside_text_fetch import gate_on  # noqa: F401 - a fixture

KEY = "Zx9" * 9
TWO = f'curl -H "Authorization: Bearer {KEY}" "https://h.example/w?api_key={KEY}"'
DRAFT = {"items": [{"id": "1", "text": f"password={KEY}"}]}

WORDS = {
    1: ("1 part is hidden on this card.", "جزء واحد مخفي في هذه البطاقة."),
    2: ("2 parts are hidden on this card.", "جزءان مخفيان في هذه البطاقة."),
    3: ("3 parts are hidden on this card.", "3 أجزاء مخفية في هذه البطاقة."),
    11: ("11 parts are hidden on this card.", "11 جزءًا مخفيًا في هذه البطاقة."),
    100: ("100 parts are hidden on this card.", "100 جزء مخفي في هذه البطاقة."),
}


def _note(count: int) -> dict[str, Any]:
    return {"code": "hidden_parts", "count": count}


@pytest.mark.parametrize(("tool", "args", "count"), [
    ("shell_exec", {"command": "ls"}, 0),
    ("shell_exec", {"command": TWO}, 2),
    ("shell_exec", json.dumps({"command": TWO}), 2),
    ("shell_exec", {"command": "echo ****; echo [hidden]"}, 0),
    ("shell_exec", {"command": f"echo ****; PASSWORD={KEY} ./x"}, 1),
    ("shell_exec", {"command": "PASSWORD=ab****cd1 ./x"}, 1),
    ("mcp__x__y", {"env": {"API_KEY": KEY, "NODE_ENV": "production"}, "headers": {"X-Key": KEY}, "list": [f"token={KEY}"]}, 3),
    ("email_send", {"to": "ali@example.org", "body": f"password: {KEY}"}, 1),
    ("vault_store", {"name": "k", "value": "hunter"}, 1),
    ("file_read", {"path": "a.txt"}, 0),
])
def test_each_hidden_part_of_a_call_is_counted(tool, args, count):
    for card in ({"tool": tool, "args": args}, {"tools": [{"name": "file_read", "args": {"path": "b"}}, {"name": tool, "args": args}]}):
        assert [n["count"] for n in mask_notes(card) if n["code"] == "hidden_parts"] == [count] * bool(count)


def test_a_draft_s_hidden_parts_are_counted_too():
    assert mask_notes({"tools": [{"name": "x_post", "args": {"proposal_id": "p"}, "proposal": DRAFT}]})[0] == _note(1)


@pytest.mark.parametrize("count", WORDS)
def test_the_count_takes_its_form_in_both_languages(count):
    english, arabic = WORDS[count]
    assert note_lines([_note(count)], "en") == [english] and note_lines([_note(count)], "ar") == [arabic]
    assert note_lines([_note(count)], "") == [f"{arabic}\n{english}"]


def test_the_chat_s_and_a_worker_s_card_carry_the_count(worker):  # noqa: F811
    from kazma_core.swarm.safety import SafetyMiddleware

    for command, notes in ((TWO, [_note(2)]), ("ls", [])):
        card, = _run([("shell_exec", {"command": command})])[0]
        bus = SafetyMiddleware()._worker_notes("shell_exec", json.dumps({"command": command}), False, [])
        assert [n for n in card["card_notes"] if n["code"] == "hidden_parts"] == notes
        assert [n for n in bus if n["code"] == "hidden_parts"] == notes


@pytest.mark.parametrize("lang", ["en", "ar"])
@pytest.mark.parametrize("platform", ["telegram", "discord", "slack", "whatsapp"])
def test_every_chat_app_says_it(platform, lang):
    from kazma_gateway.agent_handler.hitl import _build_approval_prompt

    card = {**_card("shell_exec", {"command": TWO}, lang), "card_notes": [_note(2)]}
    assert WORDS[2][lang == "ar"] in _build_approval_prompt(card, "t", platform=platform)["text"]
    assert WORDS[2][lang == "ar"] not in _prompt({**card, "card_notes": []})["text"]


@needs_node
@pytest.mark.parametrize("lang", ["en", "ar"])
def test_every_page_says_it_in_the_same_words(lang):
    from kazma_ui.i18n import TRANSLATIONS, plural_forms

    def source(name: str) -> str:
        return (JS / name).read_text(encoding="utf-8").replace("\r\n", "\n")

    chat, panel, swarm, form = source("chat.js"), source("hitl_approval.js"), source("swarm.js"), source("locale_format.js")
    base = (JS.parent.parent / "templates" / "base.html").read_text(encoding="utf-8").replace("\r\n", "\n")
    count = re.search(r"window\.kazmaCount = function.*?\n        \};", base, re.S)
    words = {key: entry for key, entry in TRANSLATIONS.items() if key.startswith("chat.hitl_note_hidden_parts.")}
    kept = cards_for_storage({"card_notes": [_note(n) for n in WORDS]})["card_notes"]
    assert all(n["ref"] for n in kept)
    chat_body = "\n".join(js_function_body(chat, name) for name in (
        "escapeHtml", "_pluralCategory", "tiCount", "_hitlNoteLine", "_hitlCardNoteHtml", "_hitlHasNoteRefs"))
    drawn = _node(f"""
    const document = {{ documentElement: {{ getAttribute: function () {{ return {json.dumps(lang)}; }} }} }};
    const window = {{ KAZMA_LANG: {json.dumps(lang)}, KAZMA_I18N: {json.dumps(words)}, t: function (k) {{ return k; }},
      CHAT_I18N: {{ plural: {{ hitl_note_hidden_parts: {json.dumps(plural_forms("chat.hitl_note_hidden_parts", lang))} }} }} }};
    (function () {{ {form} }})();
    {count[0]}
    const notes = {json.dumps([_note(n) for n in WORDS])}, kept = {json.dumps(kept)};
    const chat = (function () {{ const _HITL_REASONS = {{}}; {chat_body}
      return {{ now: notes.map(_hitlCardNoteHtml), kept: kept.map(_hitlCardNoteHtml), refs: _hitlHasNoteRefs({{ card_notes: kept }}) }}; }})();
    const panel = (function () {{ {"".join(js_function_body(panel, n) + chr(10) for n in ("t", "escapeHtml", "noteValue", "fillNote", "cardNotesHtml"))}
      return notes.map(function (n) {{ return cardNotesHtml({{ card_notes: [n] }}, false); }}); }})();
    const swarm = (function () {{ const t = window.t, esc = String; {js_function_body(swarm, "approvalNotes")}
      return notes.map(function (n) {{ return approvalNotes([n]); }}); }})();
    console.log(JSON.stringify({{ chat, panel, swarm }}));
    """)
    expected = [words[lang == "ar"] for words in WORDS.values()]
    for lines in (drawn["chat"]["now"], drawn["chat"]["kept"], drawn["panel"], drawn["swarm"]):
        assert [_text(line) for line in lines] == expected
    assert drawn["chat"]["refs"] is False, "the number is drawn from what the chat keeps"
    page = (JS.parent.parent / "templates" / "chat.html").read_text(encoding="utf-8")
    assert "hitl_note_hidden_parts: {{ plural_forms('chat.hitl_note_hidden_parts') | tojson }}" in page


def test_the_count_changes_no_answer():
    """The terminal still answers a read whose card says it, and a file's task button stays."""
    from kazma_core.safety.task_grants import card_scope
    from kazma_tui.app import KazmaTUI

    only = KazmaTUI._only_floor_reasons
    assert only([{"code": "risk_tier"}, _note(1)]) and not only([{"code": "outside_memory"}, _note(1)])
    calls = [{"name": "read_document", "args": {}}]
    for extra in ([], [_note(1)]):
        assert card_scope(calls, "read_document", {"card_notes": [{"code": "file_task"}, *extra]}) == "file"
