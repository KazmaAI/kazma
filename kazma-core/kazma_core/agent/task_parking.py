"""Approval parking, unknown-outcome (EffectUncertain) parking, and active_s clock (Spec §6).

When the long-task runtime is enabled:
- An approval pause parks the task (``task_state="waiting"``,
  ``waiting_on={"kind": "approval", "ref": gate_id, "parked_at": ...}``)
  and stops ``active_s``. ``parked_at`` is the wall time of the first park
  and is kept across later ticks, so a restart does not start the wait again.
- Passing ``safety.hitl.approval_timeout_seconds`` does NOT auto-deny a runtime
  task; the gate stays pending until ``agent.task_runtime.approval_wait_hours``
  (default 24h), and one EN/AR paused message is sent to the origin chat.
- After ``approval_wait_hours``, the gate expires and the task stops with
  ``stop_reason="approval_expired"``.
- An unknown outcome (``started`` receipt in the effect journal after a restart
  or timeout) is NEVER retried (§30 G): the task parks with
  ``waiting_on={"kind": "effect_uncertain", "ref": effect_id}`` and asks the
  person to retry, mark done, or skip.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from copy import deepcopy
from typing import Any, Awaitable, Callable

from kazma_core import language_lock
from kazma_core.agent.task_ledger import TaskLedger, get_ledger_store

logger = logging.getLogger(__name__)

__all__ = [
    "notices_reach_person",
    "notify_approval_parked",
    "notify_origin",
    "park_task_for_approval",
    "record_active_seconds",
    "resume_parked_task",
]

_Notifier = Callable[[str, str, str], Awaitable[bool] | bool]
_parking_notifier: _Notifier | None = None

def _answer_phrase(text: str) -> str:
    """The answer with runs of space collapsed and trailing punctuation removed.

    A phrase set, not a pattern with overlapping space quantifiers: those grew
    faster than the answer (the regex sweep).
    """
    body = " ".join(str(text or "").split())
    while body and body[-1] in ".!?؟":
        body = body[:-1].rstrip()
    return body.casefold()


_RETRY_PHRASES = frozenset({
    "retry", "try again", "rerun", "re-run", "run again",
    "أعد", "اعادة", "إعادة", "كرر", "أعد المحاولة", "حاول مجدداً", "حاول مرة أخرى",
})
_DONE_PHRASES = frozenset({
    "mark done", "done", "already done", "it succeeded", "succeeded",
    "تم", "منجز", "اكتمل", "تمت", "اعتبرها منجزة",
})
_SKIP_PHRASES = frozenset({
    "skip", "ignore", "block", "تخطى", "تجاوز", "تجاهل", "اتركها",
})


def _effect_answer(user_text: str) -> str | None:
    """``"retry"``, ``"done"`` or ``"skip"`` when *user_text* is one of the
    answers to a parked task's unknown-outcome question (EN and AR), else
    None. It moves the plan only: the action itself runs again only on the
    person's answer to its card (``effect_journal.repeat_of``)."""
    phrase = _answer_phrase(str(user_text or "").strip())
    if not phrase:
        return None
    if phrase in _RETRY_PHRASES:
        return "retry"
    if phrase in _DONE_PHRASES:
        return "done"
    if phrase in _SKIP_PHRASES:
        return "skip"
    return None


def _register_parking_notifier(notifier: _Notifier | None) -> None:
    """Register (or clear) the origin-chat notifier used when a task parks."""
    global _parking_notifier
    _parking_notifier = notifier


def _step_progress(ledger: TaskLedger) -> tuple[int, int]:
    total = len(ledger.steps)
    if total == 0:
        return 0, 0
    for idx, s in enumerate(ledger.steps, start=1):
        if s.status == "running":
            return idx, total
    done_cnt = sum(1 for s in ledger.steps if s.status == "done")
    return min(done_cnt + 1, total), total


def _catalog_pair(key: str, **kwargs: object) -> tuple[str, str]:
    """The catalog sentence in English and Arabic. The goal still picks which one."""
    from kazma_ui.i18n import t

    return t(key, "en", **kwargs), t(key, "ar", **kwargs)


def _format_approval_paused_note(ledger: TaskLedger) -> str:
    """One-line EN/AR notice when a task parks waiting for approval."""
    k, n = _step_progress(ledger)
    if n > 0:
        en, ar = _catalog_pair("task.approval_paused_step", step=k, total=n)
    else:
        en, ar = _catalog_pair("task.approval_paused")
    return language_lock.in_their_language(ledger.goal or "", en, ar)


def _format_effect_uncertain_question(ledger: TaskLedger, *, tool_name: str = "", effect_id: str = "",
                                      user_text: str = "") -> str:
    """EN/AR question when a side-effecting call has an unknown outcome (§30 G):
    the step, that it was not run again, how to check what it did (by its
    effect, ``unknown_outcome.check_line``; it gave none, 2026-12), and
    retry, done or skip. A step with no name reads "a step" in the
    question's own language (it read "the previous action" in Arabic too)."""
    from kazma_ui.i18n import t

    from kazma_core.agent.unknown_outcome import check_line

    from kazma_core.agent.effect_journal import _when
    def asked(lang: str) -> str:
        label = tool_name or effect_id or t("task.unknown_outcome.a_step", lang)
        wait = getattr(ledger, "waiting_on", {})
        at = wait.get("another_at")
        position = wait.get("position", 2)
        total = wait.get("total", position + len(wait.get("remaining", [])))
        prefix = t("task.another_effect", lang, when=_when(at), total=total, position=position) if at else ""
        return prefix + t("task.effect_uncertain", lang, label=label, check=check_line(tool_name, lang))

    from kazma_core.agent.task_check import _said, message_words

    # A message with no words of its own, such as a file name, leaves the language to the task.
    words = " ".join(w for w in message_words(user_text).split() if not re.search(r"[.@/\\]\w", w))
    return _said(user_text if language_lock.language_by_words(words) else ledger.goal, asked)


def record_active_seconds(thread_id: str, elapsed_s: float) -> float:
    """Close the segment on the same clock as TASK_CHECK.

    Only a legacy row with no clock needs the driver's elapsed duration.
    A zero anchor means frozen, even before the first second of work.
    """
    from kazma_core.agent.task_check import _accrue_active_time

    if not thread_id:
        return 0.0
    store = get_ledger_store()
    led = store.active_for(thread_id)
    if led is None or not led.task_id or led.task_state != "running":
        return 0.0
    if "running_since" not in led.spend:
        led.spend["running_since"] = time.time() - max(0.0, elapsed_s)
    _accrue_active_time(led, freeze=True)
    led.touch()
    if not store.save(led):
        logger.warning("[tasks] task changed before the segment clock could be closed")
        return 0.0
    return float(led.spend.get("active_s") or 0.0)


def _finite_stamp(value: object) -> float | None:
    """A positive wall-clock time, or None when *value* is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return None
    if stamp != stamp or stamp <= 0:
        return None
    return stamp


def park_task_for_approval(thread_id: str, gate_id: str) -> tuple[bool, TaskLedger | None, bool]:
    """Park *thread_id*'s runtime task on *gate_id*.

    Returns ``(is_runtime_task, ledger, newly_parked)``.
    ``newly_parked`` is True only on the first transition into waiting for this
    *gate_id* (so the origin chat gets at most ONE paused message).

    A new park stores ``waiting_on['parked_at']``. The same approval keeps
    that time. A row already waiting without one is left without one, so the
    caller can use the gate's own time instead of starting the wait now.
    """
    if not thread_id:
        return False, None, False
    store = get_ledger_store()
    led = store.active_for(thread_id)
    if led is None or not led.task_id or led.task_state not in ("running", "waiting"):
        return False, None, False
    ref = str(gate_id or "").strip()
    prior = led.waiting_on if isinstance(led.waiting_on, dict) else {}
    same = (
        led.task_state == "waiting"
        and prior.get("kind") == "approval"
        and (not ref or str(prior.get("ref") or "") == ref)
    )
    already = same and bool(prior.get("notified"))
    waiting: dict[str, Any] = {
        "kind": "approval",
        "ref": ref,
        "notified": True if already else False,
    }
    effect = prior if prior.get("kind") == "effect_uncertain" else prior.get("effect")
    if effect:
        waiting["effect"] = effect
    parked_at = _finite_stamp(prior.get("parked_at")) if same else None
    if parked_at is not None:
        waiting["parked_at"] = parked_at
    elif not same:
        waiting["parked_at"] = time.time()
    from kazma_core.agent.task_check import _accrue_active_time

    _accrue_active_time(led, freeze=True)
    led.task_state = "waiting"
    led.waiting_on = waiting
    led.touch()
    if not store.save(led):
        logger.warning("[tasks] task changed before the approval could be parked")
        return False, None, False
    from kazma_core.agent.plan_card import notify_plan

    notify_plan(led.thread_id)
    return True, led, not already


def remember_parked_at(thread_id: str, parked_at: float) -> None:
    """Store *parked_at* on an approval wait that does not have one yet."""
    stamp = _finite_stamp(parked_at)
    if not thread_id or stamp is None:
        return
    store = get_ledger_store()
    led = store.active_for(thread_id)
    if led is None or not isinstance(led.waiting_on, dict) or led.waiting_on.get("kind") != "approval":
        return
    if _finite_stamp(led.waiting_on.get("parked_at")) is not None:
        return
    waiting = dict(led.waiting_on)
    waiting["parked_at"] = stamp
    led.waiting_on = waiting
    led.touch()
    if not store.save(led):
        logger.warning("[tasks] task changed before the approval time could be recorded")


def notices_reach_person(ledger: TaskLedger) -> bool:
    """Whether a notice of *ledger*'s task may go to its chat now: once
    Spaces is enforced, only while the task's person (its asker, else its
    chat's opener) may act in the task's space -- the rule the chat apps'
    reply drop and the tool refusal ask (``identity.left_here``). A person
    taken out, gone, disabled or deleted hears nothing more of the space's
    work (2026-12: a departed person's task was parked and its question
    sent to their chat), and a group hears nothing of a person's whose Chat
    apps is off (``chat_apps.nothing_more_for``; their own chat is the
    gateway's to drop). A person who cannot be read is not sent to (said).
    Before Spaces, always. Blocking."""
    from kazma_core.spaces.scope import spaces_enforced

    if not spaces_enforced():
        return True
    import sqlite3

    from kazma_core.agent.task_ledger import _task_person
    from kazma_core.spaces import chat_apps, identity

    origin = ledger.origin if isinstance(ledger.origin, dict) else {}
    chat = str(origin.get("chat") or "").strip()
    target = chat if ":" in chat else f"{str(origin.get('platform') or '').strip().lower()}:{chat}"
    try:
        person = _task_person(ledger)
        return not chat_apps.nothing_more_for(ledger.tenant_id, person, target)
    except (identity.IdentityUnavailable, sqlite3.Error, OSError):
        logger.warning("[task_parking] whose task thread=%s is cannot be read; its notice is not sent",
                       str(ledger.thread_id)[:12], exc_info=True)
        return False


async def notify_origin(ledger: TaskLedger, text: str) -> bool:
    """Send *text* once to *ledger*'s origin chat; True when it was delivered.

    A web origin has no chat to send to: its page shows the parked task.
    Nothing goes to the chat of a person who may no longer act in the task's
    space (:func:`notices_reach_person`). A send that does not arrive is
    said at WARNING."""
    origin = ledger.origin if isinstance(ledger.origin, dict) else {}
    platform = str(origin.get("platform") or "").strip().lower()
    chat = str(origin.get("chat") or "").strip()
    sent = False
    if not platform or not chat:
        return False
    if not await asyncio.to_thread(notices_reach_person, ledger):
        logger.info("[task_parking] the task of thread=%s is of a person who may no longer act in its space; "
                    "its notice is not sent", str(ledger.thread_id)[:12])
        return False
    if _parking_notifier is not None:
        res = _parking_notifier(platform, chat, text)
        if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
            sent = bool(await res)
        else:
            sent = bool(res)
    elif platform in ("telegram", "discord", "slack", "whatsapp"):
        try:
            from kazma_core.tools.send_message import send_failed, send_message

            target = chat if ":" in chat else f"{platform}:{chat}"
            ans = await send_message(target, text, backend=platform)
            sent = not send_failed(ans)
            if not sent:
                logger.warning("[task_parking] the notice of thread=%s did not reach its %s chat: %s",
                               str(ledger.thread_id)[:12], platform, str(ans)[:200])
        except (RuntimeError, ValueError, OSError, LookupError, TypeError, AttributeError):
            logger.warning("[task_parking] failed to notify %s:%s", platform, chat, exc_info=True)
    return sent


async def notify_approval_parked(ledger: TaskLedger) -> bool:
    """Send ONE paused notice to *ledger*'s origin chat and mark it notified."""
    if not ledger.task_id:
        return False
    sent = await notify_origin(ledger, _format_approval_paused_note(ledger))
    if sent:
        def _mark() -> None:
            store = get_ledger_store()
            cur = store.active_for(ledger.thread_id)
            if cur is not None and isinstance(cur.waiting_on, dict) and cur.waiting_on.get("kind") == "approval":
                cur.waiting_on["notified"] = True
                cur.touch()
                if not store.save(cur):
                    logger.warning("[tasks] task changed before its approval notice could be recorded")

        await asyncio.to_thread(_mark)
    return sent


def resume_parked_task(thread_id: str, *, approval: bool = True) -> bool:
    """Open a fresh active interval on checkpoint or approval resume.

    A checkpoint continuation never answers a question. Only an approval
    can release an approval wait, and an uncertain effect needs its own answer.
    """
    if not thread_id:
        return False
    store = get_ledger_store()
    led = store.active_for(thread_id)
    if led is None or not led.task_id:
        return False
    if led.task_state == "waiting" and approval and led.waiting_on.get("kind") == "approval":
        led.waiting_on = led.waiting_on.get("effect", {})
        led.task_state = "waiting" if led.waiting_on else "running"
    elif led.task_state != "running":
        return False
    led.spend["running_since"] = 0.0 if led.waiting_on else time.time()
    led.touch()
    if not store.save(led):
        logger.warning("[tasks] task changed before its clock could be resumed")
        return False
    return True


def _queued_effect(row: dict[str, Any], position: int) -> dict[str, Any]:
    return {"ref": row["effect_id"], "tool": row["tool"], "step_id": row.get("step") or "",
            "another_at": row["started_at"], "position": position}


def _park_task_effect_uncertain(
    thread_id: str,
    effect_id: str,
    *,
    tool_name: str = "",
    step_id: str = "",
    remaining: list[dict[str, Any]] | None = None,
    open_ids: set[str] | None = None,
    unless: Any = None,
) -> tuple[TaskLedger | None, str]:
    """Park *thread_id*'s runtime task with ``waiting_on.kind == 'effect_uncertain'`` (§30 G).

    Never retries the uncertain effect. Returns ``(ledger, question_text)``.
    *unless*: asked inside the plan's write; False writes nothing (a turn
    started on the thread meanwhile: ``task_liveness.watching``).
    """
    if not thread_id:
        return None, ""
    store = get_ledger_store()
    led = store.active_for(thread_id)
    if led is None or not led.task_id or led.task_state != "running":
        return None, ""
    # At boot the previous anchor predates downtime. Keep only work
    # already recorded by the last task check or segment close.
    led.spend["running_since"] = 0.0
    # Bound the plan's answer history to receipts still open in the journal.
    if open_ids is not None:
        led.counters["effect_answers"] = [eid for eid in led.counters.get("effect_answers", []) if eid in open_ids]
    led.task_state = "waiting"
    led.waiting_on = {
        "kind": "effect_uncertain",
        "ref": str(effect_id or ""),
        # The watchdog returns the question directly. Restart supplies open_ids
        # and records delivery only after the origin accepts its notice.
        "asked": str(effect_id or "") if open_ids is None else None,
        "total": 1 + len(remaining or ()),
        "tool": str(tool_name or ""),
        "step_id": step_id,
        "remaining": [_queued_effect(r, index) for index, r in enumerate(remaining or (), 2)],
    }
    led.touch()
    if not store.save(led, unless=unless):
        logger.warning("[tasks] task changed (or a turn started on it) before the uncertain operation "
                       "could be parked")
        return None, ""
    from kazma_core.agent.plan_card import notify_plan

    notify_plan(led.thread_id)
    return led, _format_effect_uncertain_question(led, tool_name=tool_name, effect_id=effect_id)


def mark_effect_asked(ledger: TaskLedger, *, unless: Any = None) -> bool:
    store = get_ledger_store()
    current = store.active_for(ledger.thread_id)
    if current is None or current.task_id != ledger.task_id or current.waiting_on != ledger.waiting_on:
        logger.warning("[tasks] plan changed before its question could be recorded")
        return False
    current.waiting_on["asked"] = current.waiting_on["ref"]
    current.touch()
    if store.save(current, unless=unless):
        return True
    logger.warning("[tasks] could not save which interrupted action was asked about")
    return False


def effect_asked(wait: dict[str, Any]) -> bool:
    return wait.get("asked", wait.get("ref")) == wait.get("ref")


def _open_task_effects(ledger: TaskLedger) -> list[dict[str, Any]]:
    """The task's open receipts, in journal order, read as its asker."""
    from kazma_core.agent.effect_journal import Fence, _EffectJournal
    from kazma_core.paths import tool_effects_db
    from kazma_core.spaces.scope import require_scope, spaces_enforced

    journal = _EffectJournal(tool_effects_db(create=False))
    scope = require_scope() if spaces_enforced() else None
    rows = journal.inspect(ledger.thread_id, open_since=float(ledger.task_created_at or 0) - 1,
                           space=scope.space_id if scope else None)
    if not scope or not rows:
        return rows
    people = journal.named(ledger.thread_id, scope.space_id, [r["effect_id"] for r in rows])
    fence = Fence("", "", person=scope.asker, mine_only=True)
    return [r for r in rows if r["effect_id"] in people and not fence.theirs(people[r["effect_id"]])]


def same_effect_wait(active: TaskLedger | None, ledger: TaskLedger, previous: dict[str, Any]) -> bool:
    """A receipt read can outlast its plan, or the plan can switch to an approval."""
    return bool(active and active.task_id == ledger.task_id and active.asker == ledger.asker
                and active.task_state == "waiting" and active.waiting_on == previous)


def refresh_effect_wait(ledger: TaskLedger, *, unless: Callable[[], bool] | None = None) -> bool | None:
    """Before asking or reading a reply, include calls interrupted during this wait.

    True when saved, False when unchanged, None when the caller must drop
    this copy. Runs in the turn's or the startup pass's worker thread.
    """
    from kazma_core.agent.task_ledger import another_persons_task

    if another_persons_task(ledger):
        return None
    wait = ledger.waiting_on
    previous = deepcopy(wait)

    def unchanged() -> bool | None:
        # No write means no transaction guard. Check again before the turn continues.
        active = get_ledger_store().active_for(ledger.thread_id)
        return False if same_effect_wait(active, ledger, previous) else None

    rows = _open_task_effects(ledger)
    if "remaining" not in wait and wait.get("ref") == wait.get("tool"):
        # A question stored by tool name alone needs one clear match.
        matches = [r for r in rows if r["tool"] == wait["ref"]]
        if len(matches) != 1:
            return unchanged()
        wait.update(ref=matches[0]["effect_id"], step_id=matches[0].get("step") or "")
    queue = wait.setdefault("remaining", [])
    _number_effects(wait, queue)
    known = {wait["ref"], *ledger.counters.get("effect_answers", []), *(r["ref"] for r in queue)}
    for row in rows:
        if row["effect_id"] not in known:
            known.add(row["effect_id"])
            wait["total"] += 1
            queue.append(_queued_effect(row, wait["total"]))
    if not _advance_effect(ledger) and wait == previous:
        return unchanged()
    if save_effect_wait(ledger, previous, unless=unless):
        return True
    logger.warning("[tasks] changed plan could not refresh its question")
    return None


def save_effect_wait(ledger: TaskLedger, previous: dict[str, Any], *, unless: Callable[[], bool] | None = None) -> bool:
    """Write a refreshed question or its answer only while the same wait stands."""
    store = get_ledger_store()

    def still_waiting() -> bool:
        # Checked inside save's transaction. The same plan can now be waiting on a card.
        active = store.active_for(ledger.thread_id)
        return same_effect_wait(active, ledger, previous) and (unless is None or unless())

    return store.save(ledger, unless=still_waiting)


def _apply_effect_uncertain_answer(ledger: TaskLedger, user_text: str, *,
                                   caller: str | None = None) -> str | None:
    """Interpret the human's answer to an ``effect_uncertain`` park.

    Returns ``"retry"``, ``"done"``, or ``"skip"`` when *user_text* answers the
    question (mutating *ledger* in place), or ``None`` when *user_text* is
    unrelated steering (leaving the wait in place).

    Only the task's own person answers it (2026-12: another member's "done"
    in a shared chat answered it): *caller*, the account bound now when
    None, is asked about first, and anyone else's words leave the task as it
    is (``None``). Blocking (the thread record, for a task made before its
    person was recorded).
    """
    if not isinstance(ledger.waiting_on, dict) or ledger.waiting_on.get("kind") != "effect_uncertain":
        return None
    from kazma_core.agent.task_ledger import another_persons_task

    if another_persons_task(ledger, caller):
        return None
    decision = _effect_answer(user_text)
    if decision is None:
        return None

    target_step_id = str(ledger.waiting_on.get("step_id") or "").strip()
    effect_ref = str(ledger.waiting_on.get("ref") or "")
    tool_name = str(ledger.waiting_on.get("tool") or "")
    legacy = effect_ref == tool_name and "remaining" not in ledger.waiting_on
    if legacy or not target_step_id:
        rows = _open_task_effects(ledger)
        matches = [r for r in rows if (r["tool"] == tool_name if legacy else r["effect_id"] == effect_ref)]
        match = matches[0] if len(matches) == 1 else {}
        effect_ref = match.get("effect_id", "" if legacy else effect_ref)
        target_step_id = target_step_id or match.get("step")
    target_step = next((s for s in ledger.steps if target_step_id and s.id == target_step_id), None)
    if effect_ref:
        answers = ledger.counters.setdefault("effect_answers", [])
        if effect_ref not in answers:
            answers.append(effect_ref)
    choices = {**ledger.waiting_on.get("choices", {}), effect_ref: [target_step_id, tool_name, decision]}
    ledger.waiting_on |= {"choices": choices}  # in place: the caller keeps this record
    retry = any(sid == target_step_id and act == "retry" for sid, _, act in choices.values())
    if target_step is not None and (decision == "retry" or (not retry and target_step.status not in ("done", "blocked"))):
        if decision == "done":
            target_step.status = "done"
            target_step.evidence = {
                "call_id": effect_ref or "human_confirmed",
                "tool": tool_name or "human_confirmed",
                "summary": "Marked done by user after uncertain effect.",
            }
        elif decision == "skip":
            ledger.settle_step(target_step, "Skipped by user after uncertain effect.")
        elif decision == "retry":
            target_step.status = "running"
            target_step.evidence, target_step.blocked_reason, target_step.settled_by = {}, "", ""
    _advance_effect(ledger, decision)
    return decision


def _number_effects(wait: dict[str, Any], remaining: list[dict[str, Any]]) -> None:
    if "total" not in wait:
        # Older queues have no positions. Number before removing settled cards.
        front = 2 if wait.get("another_at") else 1
        wait["total"] = front + len(remaining)
        for index, item in enumerate(remaining, front + 1):
            item["position"] = index


def _advance_effect(ledger: TaskLedger, decision: str = "") -> bool:
    from kazma_core.agent.effect_journal import _EffectJournal
    from kazma_core.paths import tool_effects_db

    wait = ledger.waiting_on
    remaining = wait.get("remaining", [])
    _number_effects(wait, remaining)
    if remaining or not decision:
        rows = _EffectJournal(tool_effects_db(create=False)).inspect(ledger.thread_id, settled_only=True)
        settled = {r["effect_id"] for r in rows}
        remaining = [r for r in remaining if r["ref"] not in settled]
        if not decision and wait.get("ref") not in settled:
            if len(remaining) == len(wait.get("remaining", [])):
                return False
            wait["remaining"] = remaining
            ledger.touch()
            return True
    if remaining:
        wait.setdefault("asked", wait["ref"])
        wait.update(remaining[0], remaining=remaining[1:])
        ledger.touch()
        return True

    if any(sid for sid, _, _ in wait.get("choices", {}).values()) and not any(s.status == "running" for s in ledger.steps):
        for nxt in ledger.steps:
            if nxt.status == "pending":
                nxt.status = "running"
                break
    ledger.task_state = "running"
    ledger.spend["running_since"] = time.time()
    ledger.waiting_on = {}
    ledger.touch()
    return True


def apply_blocked_step_answer(ledger: TaskLedger, user_text: str, *, is_continuation: bool,
                              caller: str | None = None) -> str | None:
    """The person's short reply to a task that waits for their information
    (``TaskLedger.waits_for_information``), read once, as their turn starts.

    ``"continue"`` when they say to go on, or that it is done: every step the
    model blocked is open again, the one asked about first. ``"skip"`` when
    they leave the step out: it is settled. ``None`` for any other words, the
    task untouched: they may be the information or another subject, and only
    the model can tell (``task_ledger.format_ledger_block`` says how it closes
    the step). Only the task's own person is heard, as in
    :func:`_apply_effect_uncertain_answer`. Blocking, like it.
    """
    if not ledger.waits_for_information:
        return None
    decision = _effect_answer(user_text)
    if decision is None and not is_continuation:
        return None
    from kazma_core.agent.task_ledger import another_persons_task

    if another_persons_task(ledger, caller):
        return None
    asked = str(ledger.waiting_on.get("ref") or "")
    if decision == "skip":
        for step in ledger.steps:
            if step.id == asked:
                ledger.settle_step(step, "Skipped by the user.")
        ledger.end_information_wait()
        return "skip"
    for step in sorted(ledger.steps, key=lambda s: s.id != asked):
        ledger.reopen_step(step)
    return "continue"
