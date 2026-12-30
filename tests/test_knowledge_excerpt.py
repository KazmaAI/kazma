"""Knowledge must show the evidence, even when a single code block is huge."""
from __future__ import annotations

from unittest.mock import Mock

import pytest

from kazma_core.memory import federated_search as fs
from kazma_core.memory.knowledge_excerpt import knowledge_excerpt
from kazma_core.stores import knowledge_index as ki
from kazma_core.stores.knowledge_chunker import chunk_markdown_doc
from tests.test_kb_gateway_commands import _publish, _say, kb  # noqa: F401 (fixture)


def _cases(ar):
    pad = ("ملحوظة عادية " if ar else "ordinary note ") * 190
    for i in range(16):
        fence = "~~~" if i % 2 else "```"
        query = "What is the Project Ember server port?"
        line = f"Project Ember server port {4601 + i}"
        if ar:
            query = "شنو منفذ سيرفر الجمر؟" if i % 2 else "ما منفذ خادم مشروع الجمر؟"
            line = ("منفذ سيرفر الجمر " if i % 2 else "منفذ خادم مشروع الجَمْر ") + str(4601 + i)
        code = f"{fence}ini\n" + ("setting = 0\n" * (350 + 31 * i)) + line + "\n" + fence
        chunk, = chunk_markdown_doc(code, library_id="lib", source_url="example")
        yield query, chunk.content, line
    q, line = ("وين موعد الفحص؟", "موعد الفَحْص الأحد") if ar else ("inspection date", "inspection date Sunday")
    yield q, "| A | B |\n|---|---|\n" + "| other | 12 |\n" * 160 + f"| {line} | ٧ |", line
    yield q, "- 12\n" * 520 + "- " + line, "- " + line
    yield q, pad + line, line
    for query, wrong, answer in ([
        ("شلون أوصل لمتحف؟", "حديقة", "وبالمُتْحَف بوابة"),
        ("تذكرة ۷۳", "تذكرة 730", "مقعد ٧٣"),
        ("وين «باب البحر»؟", "البحر قرب باب", "باب البَحر جنوب"),
        ("رقم المخزن", "رقم " * 60, "بالمخزن طرد"),
        ("ملف /tmp/data.cfg", "ملف tmp cfg data", "هني /tmp/data.cfg"),
    ] if ar else [
        ("Ember", "Emberton", "Ember ready"),
        ("ticket 73", "ticket 730", "seat ٧٣"),
        ('"sea gate"', "gate by the sea", "sea gate south"),
        ("stock depot", "stock " * 60, "depot parcel"),
        ("file /tmp/data.cfg", "file tmp cfg data", "here /tmp/data.cfg"),
    ]):
        yield query, wrong + " " + pad + answer, answer
    for query, opening, decoy in ([
        ("كرة", "كرة بالبيت", "بكرة ما عندي دوام"),
        ("طيف", "طيف أزرق", "الجو لطيف مو بارد"),
        ("موعد ٧", "موعد 7 مساء", "موعد ٧١ مو اليوم"),
        ("قمة", "قمة الجبل", "ما بقت لقمة"),
        ("رحلة", "رحلة الجمعة", "لم نذهب للمرحلة الثانية"),
        ("كتاب", "كتاب جديد", "ما جبت ٣ دفاتر"),
    ] if ar else [
        ("port", "port open", "I did not visit the airport"),
        ("tea", "tea at noon", "the team isn't late"),
        ("room 7", "room 7 upstairs", "room 71 is not booked"),
        ("rain", "rain tomorrow", "the train is not here"),
        ("bus", "bus arrived", "I am not busy"),
        ("book", "book returned", "I did not buy 3 pens"),
    ]):
        yield query, opening + "  " + decoy, opening
        yield query, opening + " " + pad + decoy, opening


_CASES = {f"{lang}-{i}": case for lang in ("en", "ar") for i, case in enumerate(_cases(lang == "ar"))}


@pytest.mark.parametrize("key", _CASES)
def test_shown_line(key, monkeypatch):
    query, text, answer = _CASES[key]
    index = Mock()
    index.search_all_sync.return_value = [ki.KnowledgeHit("1", text, 1, "lib", "", "run.ini", "Config", 0, True)]
    monkeypatch.setattr(ki, "get_knowledge_index", lambda: index)
    monkeypatch.setattr(fs, "resolve_kb_library_ids", lambda *a, **kw: ["lib"])
    hits = fs._search_knowledge(query)
    block = fs.format_kb_hits_for_prompt(hits)
    shown = hits[0]["content"]
    assert answer in block and answer in shown, f"{key}: missing {answer}"
    assert "run.ini" in block and "Config" in block and len(shown) <= 2000
    if len(text) <= 2000:
        assert shown == text
    elif text.startswith(("```", "~~~")):
        assert shown.startswith(text[:7]) and shown.endswith("\n" + text[-3:]) and "…" in shown
    elif text.startswith("|"):
        assert shown.startswith("| A | B |\n|---|---|\n") and "…" in shown
    elif text.startswith(answer):
        assert shown.startswith(answer) and shown.endswith("…")
    else:
        assert shown.startswith("…")


def test_smaller_windows_and_both_cuts(monkeypatch):
    from kazma_core.memory.recall import build_memory_explain_payload
    from kazma_ui.turn_document import memory_part

    query = "Ember port"
    line = "Project Ember server port 4601"
    pad = "port\n" * 550
    text = "```ini\n# config.ini\n" + pad + line + "\n" + pad + "```"
    index = Mock()
    hit = ki.KnowledgeHit("1", text, 1, "lib", "", "run.ini", "Config", 0, True)
    index.search_all_sync.return_value = [hit] * 3
    monkeypatch.setattr(ki, "get_knowledge_index", lambda: index)
    monkeypatch.setattr(fs, "resolve_kb_library_ids", lambda *a, **kw: ["lib"])
    hits = fs.federated_search(query, include_memory=False)["hits"]
    assert len(hits) == 3 and index.search_all_sync.call_count == 1
    assert all(line in h["preview"] and len(h["preview"]) <= 220 for h in hits)
    for detail in ("full", "summary"):
        payload = build_memory_explain_payload(query=query, kb_hits=hits, explain=detail)
        excerpt = memory_part(payload)["hits"][0]["text"]
        assert line in excerpt and len(excerpt) <= (160 if detail == "full" else 120)
        assert excerpt.startswith("```ini\n# config.ini\n…") and excerpt.endswith("…\n```")
    for size in (120, 160, 200, 220, 320, 800, 2000, 2400):
        shown = knowledge_excerpt(text, query, size)
        assert len(shown) <= size and shown.count("…") == 2 and line in shown
        assert knowledge_excerpt(pad, "unrelated", size) == pad[:size - 1] + "…"
        assert knowledge_excerpt(line, query, size) == line


def test_gateway_and_injection(kb):
    line = "Project Ember server port 4601"
    text = "## run.ini\n\n```ini\n" + "setting = 0\n" * 550 + line + "\n```"
    _publish(kb.store, "docs", text)
    kb.store.update_library("docs", auto_inject=True)
    query = "Ember server port"
    assert _say("/kb search docs " + query)
    reply = kb.replies[-1]
    assert line in reply and "run.ini" in reply and reply.count("```") == 2
    assert len(reply[reply.index("```"):].rstrip()) <= 800 and "…" in reply
    block = ki.build_knowledge_inject(query, store=kb.store).block
    assert line in block and "run.ini" in block and block.endswith("```")


def test_web_table_and_long_fence():
    pad = "Other\t0\n" * 50
    row = "الجَمْر\t4601"
    for header, footer in (("Name\tPort\n", ""), ("````ini\n", "\n````")):
        text = header + pad + row + "\n" + pad + footer
        shown = knowledge_excerpt(text, "الجمر", 120)
        assert shown.startswith(header + "…\n") and shown.endswith("\n…" + footer)
        assert len(shown) <= 120 and row in shown
        ending = knowledge_excerpt(header + pad + row + footer, "الجمر", 120)
        assert ending.endswith(row + footer)


def test_a_row_stands_under_its_own_heading():
    first = "| Tool | Tier |\n|---|---|\n" + "| other | safe |\n" * 60
    heading, spare = "| Port | Use |\n|:--|--:|\n", "| 1 | spare |\n" * 60
    text = "## Tables\n\n" + "Some words before. " * 30 + f"\n\n{first}\nMore words.\n\n{heading}{spare}| 4601 | Ember |\n{spare}"
    for size in (160, 220, 800, 2000):
        shown = knowledge_excerpt(text, "Ember", size)
        assert shown.startswith("## Tables\n\n…\n") and len(shown) <= size
        assert ("| Tool" in shown) == (size == 2000)  # the rows shown first are that table's
        assert shown.index(heading) < shown.index("| 4601 | Ember |\n")
    # Rows whose heading went to another hit: no row is taken for one.
    assert knowledge_excerpt(spare * 2 + "| 4601 | Ember |", "Ember", 160).startswith("…| 1 | spare |\n")


@pytest.mark.parametrize("asked", ["alpha", "bravo", "charlie", "delta", "echo", "nothing"])
def test_every_code_block_shown_is_closed(asked):
    pad = "filler line\n" * 40
    parts = [f"{pad}{word} value\n{pad}" for word in ("alpha", "bravo", "charlie", "delta", "echo")]
    for shape, coded in (("```ini\n{}   ```\n{}   ```sh\n{}   ```\n{}```\n{}", "alpha charlie echo"),
                         ("{}```\n{}```\n{}~~~\n{}~~~\n{}", "bravo delta")):
        for size in (120, 320, 1600):
            shown = knowledge_excerpt(shape.format(*parts), asked, size)
            before, found, _ = shown.partition(f"\n{asked} value\n")
            assert len(shown) <= size and (shown.count("```") + shown.count("~~~")) % 2 == 0
            assert asked == "nothing" or found
            assert asked == "nothing" or (before.count("```") + before.count("~~~")) % 2 == (asked in coded)


def test_whole_words_and_a_question_that_opens_with_a_capital():
    pad = "nineteen 14601 " * 90
    shown = knowledge_excerpt(f"{pad}Ember port 4601 {pad}", "Ember port", 300)
    assert set(shown.strip("…").split()) == {"nineteen", "14601", "Ember", "port", "4601"}
    text = "Restart is a word. " * 9 + "filler " * 60 + "To restart the server, press the button twice."
    assert "press the button" in knowledge_excerpt(text, "Restart the server button?", 200)
