from __future__ import annotations

from collections import Counter

import pytest


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_actions_first_and_all_problems(lang):
    from kazma_core.observability.digest_chat import actions, draw, parts

    partial = dict(source="acquisition", title="Partial", severity="warn", reason="partial")
    rows = [dict(partial, id=str(i)) for i in range(6)]
    rows.append(dict(id="7", source="advisory", title="lib: GHSA-abc", version="2", fix="", detail="lib 2 · repair"))
    items = actions(lang, {"problems": rows + rows, "unreadable": ["observer"]}, Counter())
    assert len(items) == 3 and "6" in " ".join(items)
    assert "lib 2" in " ".join(items) and "GHSA" not in " ".join(items)
    text = "**📅 Kazma**\n" + "\n".join(items * 60)
    pages = list(parts(text))
    assert len(pages) > 1 and "\n".join(pages) == text
    assert draw("telegram", pages[0]).startswith("<b>📅 Kazma</b>\n")
    assert draw("slack", pages[0]).startswith("*📅 Kazma*\n")
    assert draw("discord", pages[0]).startswith("**📅 Kazma**\n")


def test_finished_research_is_a_notice_even_without_severity():
    from kazma_core.observability.open_problems import _bell

    for state in ("completed", "done", "resumed"):
        assert _bell("acquisition", {"status": state}) is None
    assert _bell("acquisition", {"status": "partial"}) is not None


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_chat_summary(monkeypatch, lang):
    from kazma_core.observability import daily_digest as d, digest_chat as chat
    from kazma_core.stores import knowledge_index

    monkeypatch.setattr(chat, "install_language", lambda: lang)
    monkeypatch.setattr(chat, "_online", lambda *a: ("100 %", []))
    monkeypatch.setattr(chat, "_memory", lambda *a: ["7"])
    monkeypatch.setattr(knowledge_index, "digest_problems", dict)
    monkeypatch.setattr(d, "_approvals", lambda since: ({}, ""))
    monkeypatch.setattr(d, "_scan_guard_log", lambda since: (Counter(), [], 0))
    monkeypatch.setattr(d, "_scan_app_log", lambda *a: (Counter(), {"k": ("web", False, None)}, {}, {}))
    data = {"problems": [], "unreadable": []}
    monkeypatch.setattr(d, "_open_data", lambda lang, **kw: data)
    quiet = d.build_digest(chat=True)
    assert "🟢" in quiet and len(quiet.splitlines()) == 3 and "100 %" in quiet
    data["problems"] = [dict(id=str(i), title=f"item{i}", severity="critical", source="incident") for i in range(7)]
    data["problems"].append(dict(id="a", title="a", severity="warn", source="advisory", detail="part\nrisk\nstep\nday"))
    busy = d.build_digest(chat=True)
    assert "part\nrisk\nstep\nday" in busy
    assert "🔴" in busy and busy.index("👉") < busy.index("item6") < busy.index("💬")
    assert ("الإجابات" if lang == "ar" else "Answers") in busy
