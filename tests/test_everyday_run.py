"""The run of ``scripts/everyday_test.py``: where it may not start, what the person approves,
each limit, what is left behind, the write fence. This file plays Kazma's part: none is started."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import everyday_run as er  # noqa: E402
import longmemeval_bench as lme  # noqa: E402

CHAT = 5550001
KEY = "made-up-value-for-this-test"


def test_it_refuses_the_live_install_and_any_install_with_a_guard(tmp_path: Path) -> None:
    (tmp_path / "guarded" / ".kazma").mkdir(parents=True)
    (tmp_path / "guarded" / ".kazma" / "guard.state.json").write_text("{}")
    assert "9090" in er.refusal(9090, tmp_path)
    for live in er.LIVE:
        assert "live install" in er.refusal(5000, tmp_path, Path(live) / "run")
    assert "guard" in er.refusal(5000, tmp_path / "guarded" / "run")
    assert er.refusal(5000, tmp_path / "run") == ""


def _card(tool: str, args: dict, lang: str = "en", **more: object) -> dict:
    from kazma_gateway.agent_handler.hitl import _build_approval_prompt

    made = _build_approval_prompt({"tool": tool, "args": args, "card_lang": lang, **more}, "t")
    return {"text": made["text"], "buttons": [b for row in made["markup"]["inline_keyboard"] for b in row]}


@pytest.mark.parametrize("lang", ["en", "ar", ""])
def test_the_person_approves_harmless_steps_only(tmp_path: Path, lang: str) -> None:
    """Judged on the cards Kazma really shows, in each language."""
    made = str(tmp_path / "kazma-data" / "documents" / "a.pdf")
    reminder = {"timing": "3m", "prompt": "bread", "kind": "reminder"}
    for tool, args in (("send_file", {"file_path": made}), ("schedule_task", reminder),
                       ("file_apply_patch", {"path": "config.ini", "old_string": "8080", "new_string": "8081"})):
        assert er.answer_card(_card(tool, args, lang), tmp_path) == ([tool], True)
    for tool, args in (("shell_exec", {"command": "echo hi"}), ("python_exec", {"code": "print(1)"}),
                       ("request_path_access", {"path": str(tmp_path)}), ("computer_use", {"action": "click"}),
                       ("install_agent_skill", {"url": "x"}), ("email_send", {"to": "a"}), ("x_post", {"text": "a"}),
                       ("send_file", {"file_path": str(tmp_path.parent / "a.pdf")}), ("file_write", {"path": "a/../../b"}),
                       ("file_apply_patch", {"path": "/etc/hosts", "old_string": "a", "new_string": "b"}),
                       ("file_write", {"path": "~/b"}), ("schedule_task", {**reminder, "kind": "task"})):
        assert not er.answer_card(_card(tool, args, lang), tmp_path)[1], (tool, args)
    assert er.answer_card(_card("schedule_task", {**reminder, "kind": "task"}, lang), tmp_path, later=True)[1]
    both = [{"name": "file_write", "args": {"path": "a", "content": "Tool: file_write"}}, {"name": "shell_exec", "args": {}}]
    assert er.answer_card(_card("file_write", {}, lang, tools=both), tmp_path) == (["file_write", "shell_exec"], False)


def _kazma(tg: er.Telegram, cards: int, buttons: list[dict], done: bool = True) -> None:
    """Kazma's part: *cards* cards, one after the other, then its answer."""
    last = tg.wait(lambda: next(iter(tg.messages), 0), 10)
    for _ in range(cards):
        card = {"chat_id": CHAT, "text": "x\nTool: file_write\nArgs: {}", "reply_markup": {"inline_keyboard": [buttons]}}
        last = tg.call("sendMessage", card, {})["message_id"]
        if not (pressed := tg.wait(lambda: tg._presses, 5)):
            return
        tg.call("answerCallbackQuery", {"callback_query_id": pressed.copy().pop()}, {})
        tg.call("editMessageReplyMarkup", {"chat_id": CHAT, "message_id": last}, {})
    if done:
        tg.call("setMessageReaction", {"chat_id": CHAT, "message_id": last, "reaction": [{"emoji": "✅"}]}, {})


YES, NO = {"text": "✅ Approve", "callback_data": "y"}, {"text": "❌ Deny", "callback_data": "n"}


@pytest.mark.parametrize(("cards", "buttons", "done", "ended", "answers"), [
    (1, [YES, NO], True, "done", ["yes"]), (1, [NO], True, "done", ["no"]), (7, [YES, NO], True, "cards", ["yes"] * 6),
    (0, [], False, "time", [])])
def test_a_request_ends_at_its_answer_or_at_its_limit(tmp_path, cards, buttons, done, ended, answers) -> None:
    with er.Telegram({CHAT}) as tg:
        threading.Thread(target=_kazma, args=(tg, cards, buttons, done), daemon=True).start()
        person = er.Person(tg, er.RequestShare(lme.SpendCap(1.0)), tmp_path)
        person._finished = lambda chat, last, real=person._finished: real(chat, last) or bool(person.share.why)
        trace = person.ask(CHAT, "hello", seconds=1 if ended == "time" else 30)
    assert (trace["ended"], [c["answer"] for c in trace["cards"]]) == (ended, answers)
    assert [c["can be approved"] for c in trace["cards"]] == [YES in buttons] * len(answers)


def test_each_money_limit_holds_by_the_worst_case() -> None:
    cap = lme.SpendCap(0.4)
    share = er.RequestShare(cap)
    assert share.reserve(0.1) and not share.reserve(0.06) and share.why == "money"
    share.refused += 1
    assert not cap.stopped, "one request's limit ended the whole run"
    share.settle_request(0.1, "gemini-2.5-flash-lite", None, billed_unknown=True)
    share.begin()
    assert [share.reserve(0.001) for _ in range(41)] == [True] * 40 + [False] and share.why == "calls"
    for _ in range(3):
        share.begin()
        share.reserve(0.12)
    share.refused += 1
    assert share.why == "run" and cap.stopped


def test_the_folder_goes_and_a_copy_of_the_key_is_named(tmp_path: Path) -> None:
    for file, text, left in (("run/a.db", "placeholder", []), ("run/a.db", f"x{KEY}x", ["the key is in "]), ("kazma.log", KEY, ["the key is in "])):
        (tmp_path / "run").mkdir()
        (tmp_path / file).write_text(text)
        said = er._gone(tmp_path / "run", KEY)
        assert [s[:14] for s in said] == left and KEY not in str(said) and not (tmp_path / "run").exists()


def test_a_program_behind_the_fence_writes_in_the_run_only(tmp_path: Path) -> None:
    if os.name != "nt":  # no fence there: a run with a real model does not start
        with pytest.raises(SystemExit, match="no write fence"), er.private_kazma(
                tmp_path / "run", cap=None, model="x", base_url="http://x", key=KEY, people={CHAT}):
            pass
        return
    (tmp_path / "run" / "in").mkdir(parents=True)
    assert er.fence(tmp_path / "run", [tmp_path, er.REPO, Path.home()])[-1] == "--"
    with pytest.raises(SystemExit, match="does not hold"):
        er.fence(tmp_path / "run", [tmp_path / "run" / "in"])
