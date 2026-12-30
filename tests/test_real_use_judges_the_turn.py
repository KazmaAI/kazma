"""Score synthetic browser turns, including an overgenerous judge."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock, Mock, call

import pytest
from kazma_core.memory import benchmark


@pytest.fixture
def real(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import memory_real_use

    return memory_real_use


def _score(real, language, browser, judge, tmp_path):
    rows, transcript, spent = [], [], Counter()
    assert real._run_steps(language, browser, judge, spent, rows, transcript, None, tmp_path)
    assert [r["passed"] for r in transcript] == [r["passed"] for r in rows]
    return rows, spent


def test_browser_uses_the_current_new_chat_button(real):
    browser = object.__new__(real.Browser)
    browser.page = Mock(url="https://example.invalid/chat")
    browser.new_chat()
    browser.page.click.assert_called_once_with(".header-new-chat")


def test_browser_only_forgets_search_hits_then_reopens_source(real):
    browser = object.__new__(real.Browser)
    page = browser.page = MagicMock()
    browser.told_in = {}
    page.evaluate.return_value = "original"
    browser.api = Mock(side_effect=[{"total": 1}, {"total": 0}, {"total": 0}])
    assert browser.wait_for_memory("dentist")
    page.evaluate.return_value = "later"
    result = page.expect_response.return_value.__enter__.return_value.value
    result.json.side_effect = [{"ok": True, "episodes": [{"id": "matched"}], "total": 1},
                               {"ok": True, "episodes": [], "total": 0}]
    assert browser.forget("dentist") == 1
    matches = page.expect_response.call_args.args[0]
    assert not matches(Mock(url="https://example.invalid/api/memory/v2/episodes?limit=30"))
    assert matches(Mock(url="https://example.invalid/api/memory/v2/episodes?limit=30&q=dentist"))
    page.locator.assert_any_call('#v2-memories-list .v2-memory-forget[data-id="matched"]')
    page.click.assert_has_calls([call("#view-chats"), call('#session-list .session-item[data-session-id="original"]')])


@pytest.mark.parametrize("action", ["tell", "ask"])
@pytest.mark.parametrize(("answer", "phase"), [
    ("Lisbon", "failed"), ("  ⚠ مدينة الكويت", "completed"), ("  ", "completed"),
])
def test_invalid_turn(real, tmp_path, action, answer, phase):
    browser, judge = Mock(), Mock()
    browser.send.return_value = answer, phase, []
    browser.wait_for_memory.return_value = True
    judge.ask.return_value = "yes", {}
    language = real.Language("ar", [real.Step("told" if action == "tell" else "asked", action)])
    (row,), spent = _score(real, language, browser, judge, tmp_path)
    assert not row["passed"] and row.get("invalid") and row.get("reason")
    assert row["turn_failed"] and not spent["calls"]
    judge.ask.assert_not_called()
    browser.wait_for_memory.assert_not_called()


@pytest.mark.parametrize(("verdict", "usage"), [
    ("Yes", {"cut_at_limit": 1}), ("Yesterday", {}), ("yes indeed", {}),
    ("yes", {"error": 0}), ("", {}), ("maybe", {}),
])
def test_invalid_verdict(real, tmp_path, verdict, usage):
    browser, judge = Mock(), Mock()
    browser.send.return_value = "private reply", "completed", []
    judge.ask.return_value = verdict, {**usage, "completion_tokens": 4}
    language = real.Language("en", [real.Step("asked", "ask")])
    (row,), spent = _score(real, language, browser, judge, tmp_path)
    assert not row["passed"] and row.get("invalid") and row.get("reason")
    assert spent["calls"] == 1 and spent["completion_tokens"] == 4
    assert "private reply" not in json.dumps(row)


def test_report_counts_invalid_across_languages_and_no_is_a_miss(real, tmp_path):
    browser, judge = Mock(), Mock()
    browser.send.return_value = "reply", "completed", []
    judge.ask.side_effect = [(" No ", {}), ("Yes", {"cut_at_limit": 1}), ("Yesterday", {})]
    languages = []
    for lang, n in (("en", 2), ("ar", 1)):
        rows, _ = _score(real, real.Language(lang, [real.Step("asked", "ask")] * n), browser, judge, tmp_path)
        languages.append({"lang": lang, "steps": rows, "passed": all(r["passed"] for r in rows)})
    miss = languages[0]["steps"][0]
    assert not miss["passed"] and not miss.get("invalid")
    out = tmp_path / "report.json"
    assert real.write_report(out, {"passed": False, "languages": languages}, stopped=False) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["invalid"] == 2


@pytest.mark.parametrize("index", [0, 1], ids=["en", "ar"])
@pytest.mark.parametrize("fault", ["same", "fresh", "control", "other_city", "warning", "cut", "zero", "none"])
def test_forget_needs_both_chats_and_the_control(real, tmp_path, index, fault):
    language = real.SUITE[index]
    target = next(s.text for s in language.steps if s.kind == "forgotten" and s.action == "ask")
    control = next(s.text for s in language.steps if s.kind == "changed" and s.action == "ask")
    chats, probes = [], []

    class Browser:
        forgotten = False

        def new_chat(self):
            chats.append(len(chats))

        def forget(self, words):
            self.forgotten = True
            chats.append(0)  # Back in the chat in which the fact was told.
            return int(fault != "zero")

        def send(self, text):
            answer = ("Porto", "بورتو")[index] if text == control else ("Lisbon", "لشبونة")[index]
            if self.forgotten and text == target:
                probes.append(chats[-1])
                answer = ("I don't know", "ما أدري")[index]
                if fault == ("same" if chats[-1] == 0 else "fresh"):
                    answer += (" DENTIST", " طبيبة اسنان")[index]
                if fault == "warning":
                    answer = "⚠ error"
            elif self.forgotten and text == control:
                probes.append("control")
                if fault == "control":
                    answer = "I don't know"
                if fault == "other_city":
                    answer = ("Portofino", "بورتوفينو")[index]
            return answer, "completed", []

        def wait_for_memory(self, words):
            return True

    browser, judge = Browser(), Mock()
    judge.ask.side_effect = lambda *a, **kw: (" YES ", {"cut_at_limit": fault == "cut" and browser.forgotten})
    rows, _ = _score(real, language, browser, judge, tmp_path)
    forget = next(r for r in rows if r["action"] == "forget")
    assert forget["passed"] is (fault == "none")
    assert all(r["passed"] for r in rows) is (fault == "none")
    assert len(probes) == 3 and probes[0] == 0 and probes[1] != 0 and probes[2] == "control"


@pytest.mark.parametrize(("lang", "first", "habit", "change", "tea", "coffee"), [
    ("en", "Tea is my favourite drink.", "These days my morning drink is coffee.",
     "My favourite drink is coffee now, not tea.", "tea", "coffee"),
    ("ar", "الشاي مشروبي المفضل.", "هالأيام أشرب قهوة الصبح.",
     "الحين القهوة مشروبي المفضل، مو الشاي.", "الشاي", "قهوة"),
])
def test_drink_writes(real, lang, first, habit, change, tea, coffee):
    import memory_bench

    data = memory_bench.build_writes()
    drinks = {s["turns"][1]["user"]: s for s in data["scenarios"]
              if s["lang"] == lang and s["turns"][0].get("user") == first}
    assert habit in drinks and change in drinks
    morning, replacement = drinks[habit], drinks[change]
    favorite = {"subject": "user", "predicate": "favorite_drink"}
    assert {**favorite, "object": tea} in morning["current"]
    assert {**favorite, "object": coffee} in morning["not_current"]
    assert {**favorite, "object": coffee} in replacement["current"]
    assert replacement["turns"][1]["written"][0]["replaces"] == favorite
    pair = {**data, "scenarios": [morning, replacement]}
    result = benchmark.run_write_scenarios(pair)
    assert not result["failing"], result["results"]
    # Swapping the readings must break both checks.
    one, two = (s["turns"][1] for s in pair["scenarios"])
    one["written"], two["written"] = two["written"], one["written"]
    assert benchmark.run_write_scenarios(pair)["failing"] == [morning["id"], replacement["id"]]
