"""Count hidden parts once, in the reader's language, on every approval surface."""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from kazma_core.safety.card_notes import cards_for_storage, note_lines
from kazma_core.security.approval_args import covered_notes, mask_notes
from tests import test_approval_card_says_why as cards
from tests._js_source import js_function_body
from tests.test_approval_card_says_why import JS, _node, _text, needs_node, worker  # noqa: F401 - a fixture
from tests.test_cut_command_deny_only import _card, _offers_approve, _prompt
from tests.test_outside_text_fetch import gate_on  # noqa: F401 - a fixture
from tests.test_swarm_card_says_why import _ask, _local  # noqa: F401 - a fixture

TWO = "PASSWORD=apple1 ./x; PASSWORD=pear2 ./x"
DRAFT = {"items": [{"id": "1", "text": "password=apple1"}, {"id": "2", "text": "****"}]}

WORDS = {
    1: ("1 part is hidden on this card.", "جزء واحد مخفي في هذه البطاقة."),
    2: ("2 parts are hidden on this card.", "جزءان مخفيان في هذه البطاقة."),
    3: ("3 parts are hidden on this card.", "3 أجزاء مخفية في هذه البطاقة."),
    10: ("10 parts are hidden on this card.", "10 أجزاء مخفية في هذه البطاقة."),
    11: ("11 parts are hidden on this card.", "11 جزءًا مخفيًا في هذه البطاقة."),
    100: ("100 parts are hidden on this card.", "100 جزء مخفي في هذه البطاقة."),
}


def _note(count: int) -> dict:
    return {"code": "hidden_parts", "count": count}


@pytest.mark.parametrize(("tool", "args", "count"), [
    ("shell_exec", {"command": "ls"}, 0),
    ("shell_exec", {"command": TWO}, 2),
    ("shell_exec", json.dumps({"command": TWO}), 2),
    ("shell_exec", {"command": "echo ****; echo [hidden]"}, 0),
    ("shell_exec", {"command": "[hidden]"}, 0),
    ("shell_exec", {"command": "echo ?key=**** ; " + TWO}, 2),
    ("shell_exec", {"command": "echo ****; PASSWORD=apple1 ./x"}, 1),
    ("shell_exec", {"command": "PASSWORD=ab****cd1 ./x; PASSWORD=pear2 ./x"}, 2),
    ("shell_exec", {"command": "echo **** [hidden]; " + TWO}, 2),
    ("shell_exec", {"command": "echo ?key=****; " + TWO}, 2),
    ("python_exec", {"code": "password = None"}, 0),
    ("mcp__x__y", {
        "env": {"API_KEY": "apple1", "NODE_ENV": "production"},
        "headers": {"X-Key": "pear2"},
        "list": ["password=plum3", "token=apple1"],
    }, 3),
    ("email_send", {"to": "ali@example.org", "body": "password: apple1"}, 1),
    ("email_send", {"body": ["****", {"password": "apple1"}, ["password=pear2", "****"]]}, 2),
    ("vault_store", {"name": "k", "value": "apple1"}, 1),
    ("config_save", {"key": "llm.api_key", "value": "pear2"}, 1),
    ("file_read", {"limit": float("nan")}, 0),
])
def test_each_hidden_part_of_a_call_is_counted(tool, args, count):
    for card in ({"tool": tool, "args": args}, _card(tool, args, "en")):
        notes = [n for n in mask_notes(card) if n["code"] == "hidden_parts"]
        assert notes == ([_note(count)] if count else [])


def test_a_batch_counts_each_call_and_draft_once():
    calls = [
        {"name": "x_post", "args": {"proposal_id": "p"}, "proposal": DRAFT},
        {"name": "shell_exec", "arguments": {"command": TWO}},
    ]
    assert mask_notes({"tools": calls}) == [_note(3)]
    assert covered_notes({"tools": calls}) == []
    card = _card("x_post", {"proposal_id": "p"}, "en")
    card["tools"][0]["proposal"] = DRAFT
    assert "apple1" in _prompt(card)["text"]  # an older saved card
    prompt = _prompt({**card, "card_notes": mask_notes(card)})
    assert WORDS[1][0] in prompt["text"] and _offers_approve(prompt)
    assert "apple1" not in prompt["text"] and "1: ****" in prompt["text"] and "2: ****" in prompt["text"]
    card["tools"][0]["proposal"] = {"items": [{"text": "password=" + "apple1" * 600}]}
    clipped = _prompt({**card, "card_notes": mask_notes(card)})
    assert not _offers_approve(clipped) and "apple1" not in clipped["text"]


def test_the_number_never_decides_approval():
    for command, approve in ((TWO, True), ("PASSWORD=apple1;reboot", False)):
        card = _card("shell_exec", {"command": command}, "en")
        before = _prompt(card)
        assert "hidden on this card" not in before["text"]
        notes = mask_notes(card)
        denied = [_note(1), {"code": "text_missing"}, {"code": "hidden_with_key"}]
        assert notes == ([_note(2)] if approve else denied)
        assert mask_notes({"tools": card["tools"]}) == notes
        assert mask_notes({"tool": card["tool"], "args": json.dumps(card["args"])}) == notes
        after = _prompt({**card, "card_notes": notes})
        assert _offers_approve(before) is _offers_approve(after) is approve
        assert after["text"].count("hidden on this card") == 1


@pytest.mark.parametrize("count", WORDS)
def test_the_count_takes_its_form_in_both_languages(count):
    from kazma_tui.widgets.hitl_modal import card_notes_for

    english, arabic = WORDS[count]
    for lang, words in (("en", english), ("ar", arabic)):
        assert card_notes_for({"card_notes": [_note(count)], "card_lang": lang})[0] == [words]
    assert note_lines([_note(count)], "") == [f"{arabic}\n{english}"]


def test_a_turn_has_one_count_for_the_batch(worker):  # noqa: F811
    batch = [("shell_exec", {"command": TWO}), ("file_write", {"path": "a.txt", "content": "password=apple1"})]
    script = cards._Steps([[batch]])
    graph = cards._graph(script, cards._registry([], outside=False))
    card, = cards._cards(asyncio.run(cards._turn(graph, script, "Do it.")))
    assert [n for n in card["card_notes"] if n["code"] == "hidden_parts"] == [_note(3)]


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_worker_shows_the_count_in_chat_and_on_the_web(lang):
    result = _ask("shell_exec", {"command": TWO}, [], lang)
    assert WORDS[2][lang == "ar"] in result["posted"]
    for page in ("chat", "dashboard", "swarm"):
        assert _note(2) in result[page]["card_notes"]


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
    from kazma_ui.i18n import TRANSLATIONS

    def functions(file: str, *names: str) -> str:
        source = (JS / file).read_text(encoding="utf-8")
        return "\n".join(js_function_body(source, name) for name in names)

    chat = functions("chat.js", "escapeHtml", "_hitlNoteLine", "_hitlCardNoteHtml", "_hitlHasNoteRefs")
    panel = functions("hitl_approval.js", "t", "escapeHtml", "noteValue", "fillNote", "cardNotesHtml")
    swarm = functions("swarm.js", "approvalNotes")
    form = (JS / "locale_format.js").read_text(encoding="utf-8")
    base = (JS.parent.parent / "templates" / "base.html").read_text(encoding="utf-8")
    count = re.search(r"window\.kazmaCount = function.*?\n        \};", base, re.S)
    words = {key: entry for key, entry in TRANSLATIONS.items() if key.startswith("chat.hitl_note_hidden_parts.")}
    notes = [_note(0), *map(_note, WORDS)]
    kept = cards_for_storage({"card_notes": notes})["card_notes"]
    assert all(n["ref"] for n in kept)
    drawn = _node(f"""
    const document = {{ documentElement: {{ lang: {json.dumps(lang)} }} }};
    const window = {{ document, KAZMA_LANG: document.documentElement.lang, KAZMA_I18N: {json.dumps(words)} }};
    {form}
    {count[0]}
    const notes = {json.dumps(notes)};
    const kept = {json.dumps(kept)};
    const chat = (function () {{
      const _HITL_REASONS = {{}};
      {chat}
      return {{
        now: notes.map(_hitlCardNoteHtml),
        kept: kept.map(_hitlCardNoteHtml),
        refs: _hitlHasNoteRefs({{ card_notes: kept }})
      }};
    }})();
    const panel = (function () {{
      {panel}
      return notes.map(n => cardNotesHtml({{ card_notes: [n] }}, false));
    }})();
    const swarm = (function () {{
      const t = key => key, esc = String;
      {swarm}
      return notes.map(n => approvalNotes([n]));
    }})();
    console.log(JSON.stringify({{ chat, panel, swarm }}));
    """)
    expected = [""] + [pair[lang == "ar"] for pair in WORDS.values()]
    for lines in (drawn["chat"]["now"], drawn["chat"]["kept"], drawn["panel"], drawn["swarm"]):
        assert [_text(line) for line in lines] == expected
    assert drawn["chat"]["refs"] is False, "the number is drawn from what the chat keeps"


def test_only_the_count_is_kept_and_only_positive_counts_are_spoken():
    notes = [{**_note(2), "text": "apple1"}, {"code": "risk_tier", "count": 4}]
    assert cards_for_storage({"card_notes": notes})["card_notes"] == [
        {**_note(2), "ref": True},
        {"code": "risk_tier", "ref": True},
    ]
    assert note_lines([_note(0), {"code": "hidden_parts.one"}]) == []


def test_the_count_changes_no_answer():
    """The terminal still answers a read whose card says it, and a file's task button stays."""
    from kazma_core.safety.task_grants import card_scope
    from kazma_tui.app import KazmaTUI

    only = KazmaTUI._only_floor_reasons
    assert only([{"code": "risk_tier"}, _note(1)])
    assert not only([{"code": "outside_memory"}, _note(1)])
    assert not only([{"code": "hidden_with_key"}, _note(1)])
    calls = [{"name": "read_document", "args": {}}]
    for extra in ([], [_note(1)]):
        assert card_scope(calls, "read_document", {"card_notes": [{"code": "file_task"}, *extra]}) == "file"
