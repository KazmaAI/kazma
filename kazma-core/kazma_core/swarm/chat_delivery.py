"""A swarm task started from a chat app sends its result back to that chat.

``dispatch_swarm`` records the chat a task came from (``source_delivery_target``,
``source_platform``) so the run supervisor can say when it stalls or fails
(``kazma_core.runs``). A task that FINISHED told no one: if the chat's turn
ended before the result arrived -- its waits ran out, or the model stopped
waiting -- the result sat in the Swarm panel until the owner asked (live
2026-11-14: a data-collection task from Telegram).

Now :func:`deliver_finished_task`, called by ``SwarmEngine._finalize_task``
for every ending but a pause, sends it, unless the chat's own turn already
read the result through ``check_swarm_task`` (:func:`note_result_handed`):
the delivery waits :data:`HANDOVER_GRACE_S` for a waiting call to pick it up
first. A result longer than :data:`INLINE_MAX_CHARS` goes as a Markdown file
with a short message, so a long report reaches the chat whole.

Once Spaces is enforced, a task that does not act for the owner is sent only
to its asker's own chat (Spaces S3-04, ``chat_apps.chat_is_the_askers``): a
group bound to the task's space they are a member of, or their own chat in
that space.

Only a task from a chat app (Telegram, Discord, Slack) is sent: a web turn's
delivery target is the operator's Telegram, kept for reminders (AGENTS
§16 B2), and the web page has the Swarm panel. A failed send is a WARNING;
the result stays in the Swarm panel either way.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import threading
from collections import OrderedDict
from typing import Any

from kazma_core import language_lock
from kazma_core.errors import tool_error_reason
from kazma_core.swarm.task import answer_stopped_early

logger = logging.getLogger(__name__)

__all__ = [
    "CHAT_PLATFORMS",
    "HANDOVER_GRACE_S",
    "INLINE_MAX_CHARS",
    "chat_target",
    "partial_message",
    "stopped_findings",
    "STOPPED",
    "gateway_timeout",
    "worker_label",
    "deliver_finished_task",
    "note_result_handed",
]

#: The platforms a result is sent back to (each has a send backend).
CHAT_PLATFORMS = frozenset({"telegram", "discord", "slack"})
#: How long a finished task waits for a ``check_swarm_task`` already waiting
#: on it to take the result first (that call polls every second).
HANDOVER_GRACE_S = 5.0
#: A result longer than this is sent as a file.
INLINE_MAX_CHARS = 3500
_HANDED_MAX = 500

_handed: OrderedDict[str, None] = OrderedDict()
_handed_lock = threading.Lock()


def note_result_handed(task_id: str) -> None:
    """The chat's turn read *task_id*'s result: it is not sent again."""
    with _handed_lock:
        _handed[task_id] = None
        _handed.move_to_end(task_id)
        while len(_handed) > _HANDED_MAX:
            _handed.popitem(last=False)


def _result_was_handed(task_id: str) -> bool:
    with _handed_lock:
        return task_id in _handed


def chat_target(meta: dict[str, Any]) -> tuple[str, str] | None:
    """(platform, target) for a task from a chat app, else None."""
    if str(meta.get("source") or "") != "chat":
        return None
    target = str(meta.get("source_delivery_target") or "")
    platform = target.split(":", 1)[0] if ":" in target else ""
    if platform not in CHAT_PLATFORMS:
        return None
    # A web turn's delivery target is the operator's Telegram (for reminders):
    # its result stays on the web page. A task recorded before the platform
    # was recorded has none, and is judged by its target alone.
    source_platform = str(meta.get("source_platform") or platform)
    if source_platform != platform:
        return None
    return platform, target


def _output_of(result: Any) -> str:
    output = (getattr(result, "aggregated_output", None)
              or getattr(result, "synthesized_output", None) or "")
    if not output:
        for wr in getattr(result, "worker_results", None) or ():
            if getattr(wr, "output", ""):
                output = wr.output
                break
    return str(output or "")


STOPPED = frozenset({"failed", "error", "partial", "timeout", "cancelled"})


def worker_label(name: str) -> str:
    """A worker's name for a chat message: no mention, link or line break in it."""
    return "".join(c for c in name[:64] if c.isalnum() or c in " -_.").strip() or "?"


def stopped_findings(result: Any, prompt: str = "Read") -> str:
    """Keep step order, including repeated workers and equal answers."""
    if getattr(result, "status", "") not in STOPPED:
        return ""
    reason = (getattr(result, "error", "") or "").strip()
    workers = getattr(result, "worker_results", ()) or ()
    combined = getattr(result, "aggregated_output", None) or getattr(result, "synthesized_output", None)
    whole = len(workers) == 1 or (workers and combined)  # else each worker's own answer is listed below
    if result.status == "partial" and whole and all(r.status == "success" for r in workers):
        return _output_of(result)  # all of it is done, only answered early

    def body(text: str, error: str = "") -> str:
        for why in (reason, error):
            if why and text.strip() == why:
                return ""
            if why and text.startswith((why + "\n", why + "\r\n")):
                return text[len(why):].lstrip("\r\n")
        return text if text.strip() else ""

    icons = {"success": "✅", "partial": "⚠️", "timeout": "⏱️", "cancelled": "🚫"}
    several = len({r.error for r in workers if r.error}) > 1

    def line(row: Any, text: str) -> str:
        said = f"{icons.get(row.status, '❌')} **{worker_label(row.worker)}**: {text}"
        seconds, tokens = row.duration_seconds, row.tokens_used
        if seconds or tokens:  # a worker cut off may have recorded neither
            said += "\n" + language_lock.in_their_language(
                prompt, " · ".join([f"{seconds:.2f}s"] * bool(seconds) + [f"Tokens: {tokens}"] * bool(tokens)),
                " · ".join([f"{seconds:.2f} ث"] * bool(seconds) + [f"الرموز: {tokens}"] * bool(tokens)))
        return said

    rows = [(r, t) for r in workers
            if (t := body(r.output or "", getattr(r, "error", "") or ""))]
    report = body(getattr(result, "synthesized_output", None) or getattr(result, "aggregated_output", None) or "")
    if not rows:
        return report
    copies = {t.strip() for _, t in rows}
    for group in (rows, [(r, t) for r, t in rows if r.status == "success"]):
        copies.add("\n\n".join(f"[{r.worker}] {t}" for r, t in group).strip())
        copies.add("\n\n".join(t for _, t in group).strip())
    parts = []
    if report and report.strip() not in copies:
        parts.append(language_lock.in_their_language(prompt, "Summary", "الملخص") + ": " + report)
    parts += [line(row, text) if len(workers) > 1 or parts else text for row, text in rows]
    for row in workers:
        if len(workers) > 1 and not row.output and (row.error or row.tokens_used or row.duration_seconds):
            own = several and row.error and row.worker not in row.error  # the reason line doesn't say whose it is
            words = _diagnostic(tool_error_reason(row.error)) if own else ("No output", "دون نص")
            parts.append(line(row, language_lock.in_their_language(prompt, *words)))
    return "\n\n".join(parts)


# Chat-app delivery also runs without the web UI installed.
_PARTIAL_MESSAGES = {
    "timeout": {
        "en": "Swarm task {task} — Partial result. The task reached its time limit.",
        "ar": "مهمة السرب {task} — نتيجة جزئية. انتهت المهلة المحددة للمهمة.",
    },
    "early": {
        "en": "The worker stopped early to answer before time ran out.",
        "ar": "توقّف العامل مبكرًا ليجيب قبل انتهاء الوقت.",
    },
    "partial": {
        "en": "Swarm task {task} — Partial result.",
        "ar": "مهمة السرب {task} — نتيجة جزئية.",
    },
    "cancelled": {
        "en": "Swarm task {task} — Partial result. The task was cancelled.",
        "ar": "مهمة السرب {task} — نتيجة جزئية. أُلغيت المهمة.",
    },
    "empty": {
        "en": "Swarm task {task} ended without a result ({status}).",
        "ar": "انتهت مهمة السرب {task} دون نتيجة ({state}).",
    },
    "reason": {"en": "Why: ", "ar": "السبب: "},
    "gateway": {
        "en": "Swarm task stopped after {duration} (gateway wait budget). Check Task History before retrying. Tools may have changed things.",
        "ar": "توقفت مهمة السرب بعد {duration} لانتهاء مهلة البوابة. راجع سجل المهام قبل إعادة المحاولة. ربما غيّرت الأدوات بعض الأمور.",
    },
    "wait": {
        "en": "It waited {duration} for approvals.",
        "ar": "مدة انتظار الموافقات: {duration}.",
    },
    "tools": {
        "en": "Its tools may already have changed things. Check before running it again.",
        "ar": "قد تكون أدواتها غيّرت بعض الأمور بالفعل. تحقّق قبل إعادة تشغيلها.",
    },
    "attachment": {
        "en": "All findings are attached.",
        "ar": "كل النتائج الجزئية في الملف المرفق.",
    },
}


def _wait_words(seconds: float, exact: bool = False) -> tuple[str, str]:
    from kazma_core.agent.capacity_commands import _yolo_window_words
    from kazma_core.english_count import count_noun

    if seconds < 90 or (exact and seconds < 600 and round(seconds) % 60):
        n = round(seconds)
        arabic = {1: "ثانية واحدة", 2: "ثانيتان"}.get(n, f"{n} ثوانٍ" if 3 <= n % 100 <= 10 else f"{n} ثانية")
        return count_noun(n, "second"), arabic
    minutes = int(seconds / 60 + 0.5)
    if seconds < 7200:
        # The grant formatter switches exact multiples of 3600 to hours.
        return _yolo_window_words(minutes * 60 + 1)
    hours, rest = divmod(minutes, 60)
    en, ar = _yolo_window_words(hours * 3600)
    if rest:
        more_en, more_ar = _yolo_window_words(rest * 60)
        return f"{en} and {more_en}", f"{ar} و{more_ar}"
    return en, ar


def partial_message(task: Any, result: Any, *, output: str = "", attach: bool = False) -> str:
    """Use the same warning for automatic delivery and a direct /swarm reply."""
    output = output or stopped_findings(result, getattr(task, "prompt", ""))
    metadata = getattr(result, "metadata", None) or {}
    waited = float(metadata.get("approval_wait_seconds") or 0)
    parts = [result.status if result.status in _PARTIAL_MESSAGES else "partial"]
    if answer_stopped_early(task, getattr(result, "worker_results", None) or []):
        parts.append("early")
    if waited >= 1:
        parts.append("wait")
    if metadata.get("invoked_tools") or metadata.get("execution_outcome") == "unknown":
        parts.append("tools")
    if attach:
        parts.append("attachment")
        output = output[:600].rstrip() + "…"
    en, ar = _wait_words(waited) if waited >= 1 else ("", "")
    head = language_lock.in_their_language(
        getattr(task, "prompt", ""),
        " ".join(_PARTIAL_MESSAGES[key]["en"] for key in parts).format(task=task.id, duration=en),
        " ".join(_PARTIAL_MESSAGES[key]["ar"] for key in parts).format(task=task.id, duration=ar),
    )
    return f"{head}{_reason_line(task, result)}\n\n{output}"


def gateway_timeout(prompt: str, seconds: float, broadcast: bool) -> str:
    en, ar = _wait_words(seconds, exact=True)
    if broadcast:
        en = f"{round(seconds)} seconds"
    words = _PARTIAL_MESSAGES["gateway"]
    return language_lock.in_their_language(prompt, words["en"].format(duration=en), words["ar"].format(duration=ar.replace("تان", "تين")))


def _diagnostic(error: str) -> tuple[str, str]:
    arabic = error.replace(" Tools that change things had already run (", " سبق تشغيل أدوات تُجري تغييرات (")
    arabic = arabic.replace("inspect their effects before running it again.", "تحقق من آثارها قبل إعادة المحاولة.")
    arabic = arabic.replace(" It had run tools that change things (", " شغّل أدوات تُجري تغييرات (")
    arabic = arabic.replace("not retried; inspect their effects.", "لم تُعد المحاولة؛ تحقق من آثارها.")
    if error.startswith("Cancelled by user"):
        return error, arabic.replace("Cancelled by user", "ألغى المستخدم المهمة", 1)
    if error.startswith("Stopped: Kazma shut down."):
        return error, arabic.replace("Stopped: Kazma shut down.", "توقفت كاظمه.", 1)
    who, marker, tail = error.partition(" timed out")
    if marker and (who == "Task" or who.startswith(("Worker '", "Router worker '"))):
        name = worker_label(who.partition("'")[2][:-1]) if who != "Task" else ""
        en, ar = (f"Worker '{name}'", f"العامل {name}") if name else ("Task", "المهمة")
        if tail.startswith(" after "):
            number, sep, rest = tail[7:].partition("s")
            if sep and number.count(".") <= 1 and len(number) < 12 and number.replace(".", "", 1).isdecimal():
                arabic_tail = arabic.partition(" timed out after ")[2].replace("(reaped by watchdog)", "(أوقفها المراقب)")
                duration, arabic = _wait_words(float(number), exact=True)
                extra = arabic_tail.partition("s")[2]
                return f"{en} timed out after {duration}{rest}", f"انتهت مهلة {ar} بعد {arabic.replace('تان', 'تين')}{extra}"
        if tail in ("", "."):
            return f"{en} timed out{tail}", f"انتهت مهلة {ar}."
    return error, arabic.replace("(reaped by watchdog)", "(أوقفها المراقب)")


def _reason_line(task: Any, result: Any) -> str:
    workers = getattr(result, "worker_results", ()) or ()
    raw = getattr(result, "error", "") or ""
    reasons = [raw] if raw else []
    for row in workers:
        if row.error and row.error not in "; ".join(reasons):
            reasons.append(row.error)
    error = tool_error_reason("; ".join(reasons)).strip()
    redundant = {"timeout": {"task timed out", "timeout", "timed out", "the task reached its time limit"},
                 "cancelled": {"cancelled", "task cancelled", "task was cancelled", "the task was cancelled"}}
    if not error or error.lower().rstrip(".") in redundant.get(result.status, set()):
        return ""
    count = sum(r.status in ("failed", "error", "timeout", "cancelled") for r in workers)
    messages = [_diagnostic(piece) for piece in re.split(r"(?<!not retried); ", error)]

    def line(lang: str, index: int, label: str) -> str:
        reason = "; ".join(pair[index] for pair in messages)
        if len(reason) > 600:
            reason = reason[:600].rstrip() + "…"
        suffix = f" ({label}: {count})" if count > 1 else ""
        return _PARTIAL_MESSAGES["reason"][lang] + reason + suffix

    return "\n" + language_lock.in_their_language(
        getattr(task, "prompt", ""), line("en", 0, "Failed workers"), line("ar", 1, "عدد العمال المتعثرين")
    )


def _delivery_message(task: Any, result: Any) -> tuple[str, dict[str, Any] | None]:
    """The text to send for *task*'s ending, and the file to attach (or None)."""
    status = str(getattr(result, "status", "") or "")
    output = _output_of(result) if status == "success" else stopped_findings(result, getattr(task, "prompt", ""))
    if not output:
        state = {"timeout": "انتهت المهلة", "cancelled": "أُلغيت", "partial": "نتيجة جزئية",
                 "success": "اكتملت"}.get(status, "فشل")
        head = language_lock.in_their_language(
            getattr(task, "prompt", ""), _PARTIAL_MESSAGES["empty"]["en"], _PARTIAL_MESSAGES["empty"]["ar"]
        ).format(task=task.id, status=status or "failed", state=state)
        return head + _reason_line(task, result), None
    minutes = float(getattr(result, "duration_seconds", 0.0) or 0.0) / 60
    head = f"Swarm task {task.id} finished ({minutes:.0f} min)."
    if len(output) <= INLINE_MAX_CHARS:
        if status != "success":
            return partial_message(task, result, output=output), None
        return f"{head}\n\n{output}", None
    attachment = {
        "kind": "file",
        "filename": f"{task.id}-result.md",
        "mime": "text/markdown",
        "data": output.encode("utf-8"),
    }
    preview = output[:600].rstrip()
    if status != "success":
        return partial_message(task, result, output=output, attach=True), attachment
    return (f"{head} The full result ({len(output):,} characters) is in the attached file.\n\n"
            f"{preview}…"), attachment


async def _deliver(task: Any, result: Any, platform: str, target: str) -> None:
    if _result_was_handed(task.id):
        logger.info("[swarm] task %s: the chat's turn read the result; not sent again", task.id)
        return
    if not await _for_the_owner(task) and not await asyncio.to_thread(
            _the_askers_chat, task, platform, target):
        # Someone else's result goes only to that person's own chat (Spaces
        # S3-04: their linked chat, or a group bound to the task's space they
        # are a member of); anywhere else it stays in its space (O1).
        logger.info("[swarm] task %s: not the owner's, and the chat is not its asker's; its "
                    "result stays in its space", task.id)
        return
    from kazma_core.tools.send_message import send_failed, send_message

    text, attachment = _delivery_message(task, result)
    kwargs: dict[str, Any] = {"attachments": [attachment]} if attachment else {}
    from kazma_core.runs.claims import WORK_FAILURES

    try:
        answer = await send_message(target, text, backend=platform, **kwargs)
    except WORK_FAILURES as exc:  # a platform failure must not escape a background task
        logger.warning("[swarm] task %s: sending the result to %s raised %s", task.id, platform,
                       type(exc).__name__, exc_info=exc)
        return
    if send_failed(answer):
        logger.warning("[swarm] task %s: %s did not take the result (%s); it is in the Swarm panel",
                       task.id, platform, str(answer)[:200])
        return
    note_result_handed(task.id)
    logger.info("[swarm] task %s: result sent to %s", task.id, platform)


def _the_askers_chat(task: Any, platform: str, target: str) -> bool:
    """Whether *target* is the chat of the person the task acts for (Spaces
    S3-04, ``chat_apps.chat_is_the_askers``). A store that cannot say keeps
    the result in its space. Blocking."""
    from kazma_core.spaces.chat_apps import chat_is_the_askers
    from kazma_core.spaces.identity import IdentityUnavailable
    from kazma_core.swarm.single_operator import space_of_task

    meta = dict(getattr(task, "metadata", None) or {})
    try:
        return chat_is_the_askers(space_of_task(task), str(meta.get("asker") or ""),
                                  platform, target, str(meta.get("source_thread_id") or ""))
    except (IdentityUnavailable, sqlite3.Error, OSError) as exc:
        logger.warning("[swarm] task %s: whose chat %s is cannot be read (%s); its result stays in "
                       "its space", getattr(task, "id", "?"), platform, type(exc).__name__)
        return False


async def _for_the_owner(task: Any) -> bool:
    """Whether the task acts for the owner (always, Spaces not enforced). A
    store that cannot say holds the result until it can (an outage), never
    drops the owner's (Spaces S1-16 follow-up)."""
    from kazma_core.swarm.single_operator import wait_for_owner_answer

    return await wait_for_owner_answer(task, label=f"task {task.id}")


def deliver_finished_task(task: Any, result: Any) -> bool:
    """Send *task*'s ending to the chat it came from, in the background.
    Returns whether a delivery was started. Never raises."""
    try:
        where = chat_target(dict(getattr(task, "metadata", None) or {}))
        if where is None:
            return False
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return False
        from kazma_core.background import spawn_background

        # Started after the grace: a check_swarm_task already waiting on the
        # task takes the result first. A stop during the grace sends nothing.
        spawn_background(_deliver(task, result, *where), name=f"swarm-result-to-chat:{task.id}",
                         start_after=HANDOVER_GRACE_S)
        return True
    except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
        logger.warning("[swarm] task %s: could not start sending the result: %s",
                       getattr(task, "id", "?"), type(exc).__name__, exc_info=True)
        return False
