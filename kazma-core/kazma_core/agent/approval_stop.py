"""A request that used five approval cards without a result asks once.

After :data:`LIMIT` approved cards without a result (``side_effects.leaves_result``)
the turn ends with one question, and the person's next message starts anew.
The count is the turn's state, not the approval registry: it says what the calls did,
outlives a restart, and reads the same when the step runs again with an answer.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

logger = logging.getLogger(__name__)

#: Approved cards without a result before Kazma asks instead.
LIMIT = 5
#: What the last model call of a stopped turn is asked for.
ASK_THE_PERSON = (
    "SYSTEM: This turn ends with a question to the person. Write only this, in their language: what is still missing, in "
    "one or two sentences, then ONE question with at most three ways to go on. No headings, lists or tool calls. Say that "
    "something was made, sent or saved only if its tool result above does. If the last one names a button, that is a way."
)


def _used(state: dict[str, Any]) -> list[str]:
    """The cards approved since the turn's last result, each by its tools."""
    kept = state.get("cards_without_result") or []
    if isinstance(kept, list) and all(isinstance(card, str) for card in kept):
        return kept
    logger.warning("[ApprovalStop] the count of approved cards could not be read: counting anew")
    return []


def cards_used_up(state: dict[str, Any]) -> bool:
    """Whether no further card may be shown before the person speaks; a
    ``/long`` task has its own budgets. Blocking (settings, the task)."""
    from kazma_core.agent import task_ledger, task_preset
    from kazma_core.db.pg_helpers import store_errors
    thread = str(state.get("thread_id") or "")
    try:
        return len(_used(state)) >= LIMIT and (
            task_preset.chat_preset(thread) == "standard" or not task_ledger.turn_uses_task_budget(thread))
    except store_errors():
        logger.warning("[ApprovalStop] whether this is a long task could not be read: the card is shown", exc_info=True)
        return False


def cards_after(state: dict[str, Any], approved: list[str], *, pressed: int, arguments: dict[str, Any],
                results: list[Any]) -> list[str]:
    """The count after a step: empty when a call left a result, else with the *pressed* cards for *approved*."""
    from kazma_core.agent.task_check import _is_successful_tool_result
    from kazma_core.safety.side_effects import leaves_result
    from kazma_core.swarm.worker import _history_failed
    for result in results:
        name = str(result.get("name") or "")
        if (_is_successful_tool_result(result) and not _history_failed(name, result)
                and leaves_result(name, arguments.get(str(result.get("tool_call_id") or "")))):
            return []
    return [*_used(state), *([", ".join(approved)] * pressed if approved else [])]


def _standing_button(card: dict[str, Any], used: list[str]) -> str:
    """The catalog key of the button that ends the repeated cards, when the
    *card* not shown has one and asks for a tool of the *used* cards again."""
    from kazma_core.safety.hitl_grants import one_time_only
    from kazma_core.safety.task_grants import card_scope
    from kazma_core.tools.send_message import get_current_platform
    tools = list(card.get("tools") or [])
    again = {str(tool.get("name")) for tool in tools} & set(", ".join(used).split(", "))
    if not again or card.get("effect_card") or one_time_only(tools, card=card):
        return ""
    if (get_current_platform() or "web") == "web":
        return "chat.hitl_allow_tool" if len(tools) == 1 else ""
    return "gateway.hitl.btn_task" if card_scope(tools, str(card.get("tool")), card) else ""


def _expect_the_answer(thread: str) -> None:
    """A short "go on" answers this question; without this a chat with no plan
    is asked again what to do (``task_ledger.resolve_continuation``)."""
    from kazma_core.agent.task_ledger import get_ledger_store
    from kazma_core.db.pg_helpers import store_errors
    try:
        ledger = get_ledger_store().active_for(thread)
        if ledger is not None and not ledger.steps:  # a plan waits at its own step (task_check)
            ledger.clarify_pending = True
            if not get_ledger_store().save(ledger):
                raise RuntimeError("its task record changed meanwhile")
    except store_errors():
        logger.warning("[ApprovalStop] the open question was not kept for the next message", exc_info=True)


def stop_round(state: dict[str, Any], answered: list[Any], card: dict[str, Any], user_text: str) -> dict[str, Any]:
    """A round that would show one card too many, ended as a whole: an answer for every call (*answered*:
    those refused before), the person's words for it (``approval_stop``), its rows for the page (``shown``)."""
    from kazma_core.language_lock import in_their_language
    from kazma_ui.i18n import t
    button = _standing_button(card, _used(state))
    _expect_the_answer(str(state.get("thread_id") or ""))
    def words(lang: str) -> str:
        named = [t("task.approval_stop.button", lang, button=t(button, lang))] if button else []
        return " ".join([t("task.approval_stop.missing", lang), *named, t("task.approval_stop.question", lang)])

    said = in_their_language(user_text, words("en"), words("ar"))
    used = ", ".join(f"{name} ×{n}" for name, n in Counter(_used(state)).items())
    logger.info("[ApprovalStop] approved without a result: %s. The request ends with a question", used)
    results, shown = {str(result["tool_call_id"]): result for result in answered}, []
    calls = [(str(tc.get("id") or ""), str(tc.get("name") or "tool")) for tc in state.get("tool_calls_pending") or []]
    for call_id, name in calls:
        if call_id not in results:
            results[call_id] = {
                "tool_call_id": call_id, "name": name, "is_error": True, "outcome": "policy", "refused": True,
                "content": f"APPROVAL STOP: '{name}' was NOT executed and no approval card was shown. The person has "
                           f"approved cards for this request ({used}) and nothing they asked for came of them. Do NOT "
                           "call another tool. Answer the person now: what is missing, in one or two sentences, then "
                           f"ONE question with at most three ways to go on. In general words: {said}"}
            shown.append({**results[call_id], "content": said})
    return {"messages": [{"role": "tool", "tool_call_id": i, "content": results[i]["content"]} for i, _name in calls],
            "tool_calls_pending": [], "tool_calls_done": list(results.values()),
            "tool_results": {**(state.get("tool_results") or {}), **results}, "approval_stop": said, "shown": shown}
