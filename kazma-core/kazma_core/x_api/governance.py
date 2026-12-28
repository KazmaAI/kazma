"""Account controls shared by X booking, dispatch and the HTTP write boundary."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kazma_core.db.pg_helpers import store_errors
from kazma_core.x_api.ownership import x_config_key

logger = logging.getLogger(__name__)

CONTROL_KEY = "connectors.x.governance"
RULES_VERSION = "2026-12-19"
_CLOCK = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"


class Controls(BaseModel):
    """An administrator edits these fields. Times are civil minutes or UTC epochs."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)
    pause_all: bool = False
    history_days: int = Field(default=0, strict=True)
    pause_auto: bool = False
    paused_subjects: list[str] = Field(default_factory=list, max_length=256)
    statement: str = Field(default="", max_length=1000)
    statement_account: str = Field(default="", pattern=r"^[0-9]{0,20}$")
    daily_at: str = Field(default="", pattern=f"^$|{_CLOCK}")
    daily_account: str = Field(default="", pattern=r"^[0-9]{0,20}$")
    pause_schedule: bool = False
    level: Literal["normal", "watch", "crisis"] = "normal"
    zone: str = Field(default="UTC", min_length=1, max_length=96)
    quiet_start: str = Field(default="", pattern=f"^$|{_CLOCK}")
    quiet_end: str = Field(default="", pattern=f"^$|{_CLOCK}")
    blackout_start: int = Field(default=0, ge=0, le=253402300799)
    blackout_end: int = Field(default=0, ge=0, le=253402300799)

    @model_validator(mode="after")
    def valid_windows(self) -> Controls:
        if self.history_days not in (0, 30, 90, 180, 365):
            raise ValueError("Choose an available X history period.")
        if bool(self.daily_at) != bool(self.daily_account):
            raise ValueError("Briefings require a time and verified account.")
        if bool(self.statement) != bool(self.statement_account) or self.statement != self.statement.strip():
            raise ValueError("A holding statement needs the reviewed account.")
        if (len(set(self.paused_subjects)) != len(self.paused_subjects)
                or any(not sid.strip() or len(sid) > 200 for sid in self.paused_subjects)):
            raise ValueError("Choose distinct X subject identifiers.")
        try:
            ZoneInfo(self.zone)
        except (ZoneInfoNotFoundError, OSError, ValueError) as exc:
            # "America" is a folder of zones: opening it is refused by the system.
            raise ValueError("Choose a known time zone.") from exc
        if bool(self.quiet_start) != bool(self.quiet_end) or (self.quiet_start and self.quiet_start == self.quiet_end):
            raise ValueError("Quiet hours require two different times.")
        if (self.blackout_start or self.blackout_end) and not 0 < self.blackout_start < self.blackout_end:
            raise ValueError("A blackout needs a start and a later end.")
        return self

    def stops_bookings(self) -> bool:
        return self.pause_all or self.pause_schedule or self.level == "crisis"


class Policy(Controls):
    revision: int = Field(default=0, ge=0)
    review_before: float = Field(default=0, ge=0)
    permission_account: str = Field(default="", pattern=r"^[0-9]{0,20}$")
    rules_version: str = Field(default=RULES_VERSION, max_length=64)
    permission_at: float = Field(default=0, ge=0)
    disclosure_confirmed: bool = False

    @model_validator(mode="after")
    def consistent_permission(self) -> Policy:
        if not (bool(self.permission_account) == bool(self.permission_at) == self.disclosure_confirmed):
            raise ValueError("X permission requires a verified account, timestamp and disclosure.")
        return self


class PolicyConflict(ValueError):
    """The form was opened against an older policy."""


def unreadable_errors() -> tuple[type[BaseException], ...]:
    """What reading a saved control, booking or decision back can raise.

    The store's own errors, then a value that is there but not as written: a
    missing key or row (``LookupError``), a list where a mapping belongs
    (``AttributeError``), a time no clock can show (``ArithmeticError``). A
    check that catches these refuses the write. Anything else is a mistake in
    the code: it is raised, and no write follows that either.
    """
    return (*store_errors(), LookupError, AttributeError, ArithmeticError)


def _saved_policy(raw: Any) -> Policy:
    if raw is None:
        return Policy()
    policy = Policy.model_validate(raw)
    if policy.permission_account and raw.get("rules_version") != RULES_VERSION:
        return policy.model_copy(update={"permission_account": "", "permission_at": 0.0,
                                         "disclosure_confirmed": False, "rules_version": ""})
    return policy


def load_policy() -> Policy:
    from kazma_core.config_store import get_config_store

    raw = get_config_store().get(x_config_key(CONTROL_KEY))
    return _saved_policy(raw)


def save_policy(controls: Controls, *, expected_revision: int, permission_account: str | None = None,
                disclosure_confirmed: bool = False, confirm_history_days: int | None = None) -> Policy:
    """Never release old queue entries merely because an emergency ended."""
    from kazma_core.config_store import get_config_store
    from kazma_core.x_api.config import get_x_config

    verified = get_x_config().account_id if permission_account or controls.statement or controls.daily_at else ""
    if controls.daily_at:
        from kazma_core.spaces.scope import OWNER_SPACE_ID
        from kazma_core.x_api.ownership import x_tenant_id

        if x_tenant_id() != OWNER_SPACE_ID:
            raise PolicyConflict("Daily X notices use the owner's configured ops channels.")
    if permission_account and (not disclosure_confirmed or permission_account != verified):
        raise PolicyConflict("Verify the X account and disclosure before confirming permission.")

    def update(raw: Any) -> dict[str, Any]:
        previous = _saved_policy(raw)
        if previous.revision != expected_revision:
            raise PolicyConflict("X controls changed. Refresh before saving.")
        if previous.history_days != controls.history_days and confirm_history_days != controls.history_days:
            raise PolicyConflict("Review the Space history period before changing it.")
        if (controls.daily_at and (controls.daily_at, controls.daily_account, controls.zone)
                != (previous.daily_at, previous.daily_account, previous.zone)
                and controls.daily_account != verified):
            raise PolicyConflict("Verify the account before enabling X briefings.")
        if (controls.statement and (controls.statement, controls.statement_account)
                != (previous.statement, previous.statement_account)):
            from kazma_core.x_api.text_length import validate_text

            if controls.statement_account != verified or not validate_text(controls.statement).valid:
                raise PolicyConflict("Check the account and length of the holding statement.")
        cutoff = previous.review_before
        if previous.stops_bookings() and not controls.stops_bookings():
            cutoff = max(cutoff, time.time())
        account = previous.permission_account if permission_account is None else permission_account
        stamp = previous.permission_at if account == previous.permission_account else (time.time() if account else 0)
        return Policy(**controls.model_dump(), revision=previous.revision + 1, review_before=cutoff,
                      permission_account=account, permission_at=stamp, rules_version=RULES_VERSION if account else "",
                      disclosure_confirmed=bool(account)).model_dump()

    saved = get_config_store().atomic_update(x_config_key(CONTROL_KEY), update, category="connectors")
    return Policy.model_validate(saved)


@dataclass(frozen=True)
class Action:
    automatic_reply: bool = False
    scheduled: bool = False
    booking: bool = False
    reviewed_at: float = 0
    due_at: float = 0
    subjects: tuple[str, ...] = ()


def action_for(row: dict[str, Any]) -> Action:
    import json

    metadata = row.get("metadata") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    return Action(
        automatic_reply=row["origin"] == "reply" and not metadata.get("approval_actor"),
        scheduled=row["origin"] == "schedule",
        reviewed_at=float(row.get("reviewed_at") or row["created_at"]),
        due_at=float(row["due_at"]),
    )


def _window(policy: Policy, at: float) -> str:
    if policy.blackout_start <= at < policy.blackout_end:
        return "blackout"
    start, end = policy.quiet_start, policy.quiet_end
    if start:
        clock = datetime.fromtimestamp(at, ZoneInfo(policy.zone)).strftime("%H:%M")
        quiet = start <= clock < end if start < end else clock >= start or clock < end
        if quiet:
            return "quiet_hours"
    return ""


def decide(policy: Policy, action: Action, *, now: float) -> str:
    """First hold wins. Empty means the existing approvals and caps still apply."""
    if policy.pause_all:
        return "pause_all"
    if policy.level == "crisis":
        return "crisis"
    if action.automatic_reply and (policy.pause_auto or policy.level == "watch"):
        return "pause_auto"
    if action.automatic_reply and set(action.subjects).intersection(policy.paused_subjects):
        return "pause_subject"
    if action.scheduled:
        if policy.pause_schedule:
            return "pause_schedule"
        if policy.review_before and action.reviewed_at <= policy.review_before:
            return "review_schedule"
    if action.scheduled or action.automatic_reply:
        # A service restart during quiet hours must not catch up at the boundary.
        return _window(policy, action.due_at or now) or ("" if action.booking else _window(policy, now))
    return ""


REVIEW_ACTIONS = {
    "test": "X could not read mentions. Test the connection. · تعذّرت قراءة الإشارات. اختبر الاتصال.",
    "wait": "X did not answer. Try later. · لم تستجب إكس. حاول لاحقًا.",
    "write": "Draft · اكتب ردًا",
    "clear": "No danger, write a reply · لا خطر، اكتب ردًا",
    "open": "Open on X · افتح في إكس",
    "approve": "Post reply · انشر الرد",
    "deny": "Don’t reply · لا ترد",
    "retry": "Write again · اكتبه من جديد",
    "inbox": "Open in the Inbox · افتح في الوارد",
    "review": "Review X reply · مراجعة رد إكس",
    "hidden": "⟨U+…⟩: an invisible character · حرف غير مرئي",
    "posted": "Posted · نُشر الرد",
    "denied": "Denied · رُفض الرد",
    "retry_done": "New draft ready · المسودة الجديدة جاهزة",
    "stale": "Review the latest card · راجع أحدث بطاقة",
}


_WORDS = {
    "words": ("The reply contains a forbidden word.", "يحتوي الرد على كلمة ممنوعة."),
    "no_prices": ("The reply may include a price.", "قد يتضمن الرد سعراً."),
    "no_contacts": ("The reply may include an email address or phone number.", "قد يتضمن الرد بريداً إلكترونياً أو رقم هاتف."),
    "no_links": ("The reply includes a link outside the allowed sites.", "يتضمن الرد رابطاً لموقع غير مسموح به."),
    "no_other_accounts": ("The reply mentions another account.", "يشير الرد إلى حساب آخر."),
    "invalid_rules": ("Check the saved reply rules.", "راجع قواعد الرد المحفوظة."),
    "declined": ("You chose not to reply.", "اخترت عدم الرد."),
    "draft_disabled": ("Drafts are off for this subject.", "كتابة المسودات متوقفة لهذا الموضوع."),
    "voice_mismatch": ("Review the reply language and length.", "راجع لغة الرد وطوله."),
    "daily": ("Reply limit reached in the last 24 hours.", "بلغت حد الردود خلال آخر 24 ساعة."),
    "person": ("Reply limit for this person reached in the last 24 hours.", "بلغت حد الردود لهذا الشخص خلال آخر 24 ساعة."),
    "posts": ("Post limit reached in the last 24 hours.", "بلغت حد المنشورات خلال آخر 24 ساعة."),
    "monthly": ("30-day post limit reached.", "بلغت حد النشر خلال 30 يومًا."),
    "models": ("Model call budget reached. Check usage.", "بلغت حد استدعاءات النموذج. راجع الاستهلاك."),
    "tokens": ("Output budget reached. Check usage.", "بلغت حد رموز الإخراج. راجع الاستهلاك."),
    "reads": ("Read budget reached. Check usage.", "بلغت حد القراءات. راجع الاستهلاك."),
    "drafting": ("Writing a draft. Please wait.", "تكتب كاظمه مسودة. انتظر قليلًا."),
    "stale_draft": ("Drafting stopped. Retry.", "توقفت الصياغة. أعد المحاولة."),
    "trigger": ("The required phrase is missing.", "عبارة الاستدعاء المطلوبة غير موجودة."),
    "audience_filter": ("Outside the selected audience.", "خارج الجمهور المحدد."),
    "floor": ("Below the follower minimum.", "عدد المتابعين أقل من الحد الأدنى."),
    "cooldown": ("Wait before replying in this thread.", "انتظر قبل الرد في هذا الحوار."),
    "draft_only": ("This subject permits drafts only.", "هذا الموضوع يسمح بالمسودات فقط."),
    "qualify": ("Review the reply evaluation.", "راجع تقييم الردود."),
    "unchecked": ("Couldn’t check this message. Retry now or wait for the next automatic check.",
                  "تعذّر فحص هذه الرسالة. أعد المحاولة الآن أو انتظر الفحص التلقائي التالي."),
    "danger": ("Someone may be in danger. Review their words before drafting.",
               "قد يكون شخص في خطر. راجع كلامه قبل كتابة الرد."),
    "different_reply": ("Enter a different reply.", "اكتب ردًا مختلفًا."),
    "duplicate_reply": ("Already used. Edit before approval.", "سبق استخدام الرد. عدّله قبل الموافقة."),
    "same_answer_limit": ("This answer reached its limit of five in the last 24 hours. Approve to send it again.",
                          "بلغت هذه الإجابة حدّ الخمس مرات خلال آخر 24 ساعة. وافق لإرسالها مرة أخرى."),
    "thread_limit": ("Reply limit for this person in this thread in the last 24 hours. Review before sending another.",
                     "بلغت حد الردود لهذا الشخص في هذا الحوار خلال آخر 24 ساعة. راجع الرد التالي قبل إرساله."),
    "safety_unavailable": ("Safety check unavailable.", "تعذّر فحص السلامة."),
    "draft_mode": ("This reply was requested in draft mode.", "طُلب هذا الرد في وضع المسودات."),
    "final_review": ("Safety could not clear this text. Edit it or review before posting anyway.",
                     "لم يجتز الرد فحص السلامة. عدّله أو راجعه قبل النشر على أي حال."),
    "final_changed": ("The reply changed. Review it again.", "تغيّر الرد. راجعه مرة أخرى."),
    "harm": ("Threat or wish of harm", "تهديد أو تمنّي الأذى"),
    "slur": ("Group slur", "إهانة موجّهة إلى جماعة"),
    "harassment": ("Harassment of a private person", "مضايقة شخص عادي"),
    "pause_all": ("All X writes are paused.",
                  "جميع إجراءات الكتابة في إكس متوقفة."),
    "pause_auto": ("Automatic replies are paused. Review this reply.",
                  "الردود التلقائية متوقفة. راجع هذا الرد."),
    "pause_subject": ("Automatic replies are paused for a matched subject. Review this reply.",
                  "الردود التلقائية متوقفة لأحد المواضيع المطابقة. راجع هذا الرد."),
    "pause_schedule": ("Scheduled X publishing is paused.",
                  "النشر المجدول على إكس متوقف."),
    "review_schedule": ("Review and reschedule this booking after the pause.",
                  "راجع المنشور وأعد جدولته بعد الإيقاف."),
    "crisis": ("Crisis mode is holding outgoing X actions.",
                  "وضع الأزمة يعلّق الإجراءات الصادرة إلى إكس."),
    "blackout": ("A publishing blackout applies at this time.",
                  "هذا الوقت ضمن فترة حظر النشر."),
    "quiet_hours": ("This time falls within quiet hours.",
                  "هذا الموعد ضمن ساعات الهدوء."),
    "unavailable": ("X publishing controls are unavailable. No write was authorized.",
                  "تعذّر التحقق من ضوابط نشر إكس. لم يُسمح بالكتابة."),
    "opt_out": ("This person opted out of replies.",
                  "اختار هذا الشخص إيقاف الردود."),
    "recipient": ("Kazma could not check who wrote this post, so it cannot tell whether they asked for replies "
                  "to stop. Check that the X account can read posts, then approve again. If the post is gone, "
                  "do not reply.",
                  "تعذّر التحقق من كاتب هذا المنشور، فلا نعرف إن كان قد طلب إيقاف الردود. تأكّد من أن حساب إكس "
                  "يستطيع قراءة المنشورات ثم اعتمد الرد مجددًا. وإن حُذف المنشور فلا ترد عليه."),
    "reading": ("Kazma is still reading older mentions, in case this person asked to stop. Approve once it has finished.",
                "ما زالت كاظمه تقرأ إشارات أقدم، فربما طلب هذا الشخص إيقاف الردود. اعتمد الرد بعد أن تنتهي."),
    "reading_stopped": ("Kazma stopped reading older mentions over an hour ago, so it cannot tell whether this person "
                        "asked to stop. Choose Read the rest now in the X Studio inbox, then approve.",
                        "توقفت كاظمه عن قراءة الإشارات الأقدم منذ أكثر من ساعة، فلا تعرف إن كان هذا الشخص قد طلب إيقاف "
                        "الردود. اختر «اقرأ الباقي الآن» في وارد استوديو إكس ثم اعتمد الرد."),
    "before_start": ("Older than when you switched this on. Retry drafts a reply.",
                     "أقدم من وقت تشغيلك للردود. إعادة المحاولة تكتب ردًا."),
    "intent": ("No direct request for an automated reply was verified.",
                  "لم نتحقق من طلب مباشر لرد تلقائي."),
    "account": ("The mention belongs to a different or unverified X account.",
                  "الإشارة تخص حساب إكس آخر أو غير مؤكّد."),
    "permission": ("Confirm in Publishing controls that this account follows X’s automation rules.",
                  "أكّد في ضوابط النشر أن هذا الحساب يتبع قواعد الأتمتة في إكس."),
    "permission_unknown": ("X reply permissions could not be verified.",
                  "تعذّر التحقق من أذونات الرد في إكس."),
    "disabled": ("Automatic replies are disabled.",
                  "الردود التلقائية معطلة."),
    "job_draft": ("This job allows drafts only. Review the active job for this account.",
                  "تسمح هذه المهمة بالمسودات فقط. راجع المهمة النشطة لهذا الحساب."),
    "subject": ("Every matched subject must permit automatic replies.",
                  "يجب أن يسمح كل موضوع مطابق بالردود التلقائية."),
    "verification": ("Every required verification must pass before an automatic reply.",
                  "يجب اجتياز كل فحص مطلوب قبل الرد التلقائي."),
    "check_failed": ("A check did not pass. Read why, then approve it, deny it or retry.",
                  "لم ينجح أحد الفحوص. اقرأ السبب، ثم وافق عليها أو ارفضها أو أعد المحاولة."),
    "no_answer": ("The selected libraries hold no answer to this. Change the draft, then approve it.",
                  "لا تحتوي المكتبات المحددة على جواب لهذا. عدّل المسودة ثم وافق عليها."),
    "unproven": ("The notes do not confirm this answer about the account. Approve it if it is true.",
                 "لا تؤكد الملاحظات هذا الجواب عن الحساب. وافق عليه إذا كان صحيحًا."),
    "source_policy": ("The source policy changed. Generate and review a fresh draft.",
                  "تغيّرت سياسة المصادر. أنشئ مسودة جديدة وراجعها."),
    "source_access": ("A reviewed source is no longer accessible. Check the approved references.",
                  "تعذّر الوصول إلى مصدر راجعته. تحقّق من المراجع المعتمدة."),
    "source_changed": ("The references changed. Generate and review a fresh draft.",
                  "تغيّرت المراجع. أنشئ مسودة جديدة وراجعها."),
    "source_stale": ("A source would be past its age limit at publication. Review this post again, or refresh the references for a fresh draft.",
                  "سيتجاوز أحد المصادر حد عمره عند النشر. راجع هذا المنشور مجددًا، أو حدّث المراجع لمسودة جديدة."),
    "source_unrecorded": ("The version of this draft's references was not recorded. Review this post again before it is sent.",
                  "لم يُسجَّل إصدار مراجع هذه المسودة. راجع هذا المنشور مجددًا قبل إرساله."),
    "audience": ("The last verified X audience changed. Review the account again.",
                  "تغيّر آخر جمهور مؤكّد في إكس. راجع الحساب مجددًا."),
    "identity_changed": ("X posting permission, account or credentials changed. Verify the account again.",
                         "تغيّر إذن النشر أو حساب إكس أو بيانات الدخول. تحقّق من الحساب مجددًا."),
    "attachment": ("An attachment is unavailable, unverified or expires too soon. Review the media.",
                  "أحد المرفقات غير متاح أو غير مؤكّد أو تنتهي صلاحيته قريبًا. راجع الوسائط."),
    "missed_time": ("Scheduled time was missed by more than five minutes. Review and reschedule.",
                    "فات موعد النشر بأكثر من خمس دقائق. راجع المنشور وأعد جدولته."),
    "schedule_off": ("X scheduling is disabled. Check the scheduling settings.",
                     "الجدولة في إكس معطّلة. تحقّق من إعدادات الجدولة."),
    "approval": ("Draft approval is missing or expired. Review a fresh draft.",
                 "اعتماد المسودة مفقود أو منتهي الصلاحية. راجع مسودة جديدة."),
    "pipeline": ("X subject policy, models or pipeline changed. Review a fresh draft.",
                 "تغيّرت سياسة الموضوع أو النماذج أو خطوات الصياغة. راجع مسودة جديدة."),
    "claim": ("The current publication claim could not be verified. Check Activity before acting.",
              "تعذّر التحقق من حجز عملية النشر. راجع النشاط قبل المتابعة."),
    "reservation": ("A cap, cooldown or duplicate reservation blocks this action. Check Calendar and Activity.",
                    "يمنع حدّ النشر أو مهلة الانتظار أو حجز مكرّر هذا الإجراء. راجع التقويم والنشاط."),
    "post_policy": ("Check the posting permissions, length and tag limits before publishing.",
                    "تحقّق من أذونات النشر وحدود طول النص والوسوم قبل النشر."),
    "review_changed": ("The X account or saved draft changed. Refresh X Studio and review the post again.",
                       "تغيّر الحساب أو المسودة المحفوظة. حدّث استوديو إكس وراجع المنشور مجددًا."),
    "other": ("X held this action. Review the current account, evidence and permissions.",
                  "تم تعليق الإجراء. راجع الحساب والأدلة والأذونات الحالية."),
}
REASONS = {code: f"[x.{code}] {english} · {arabic}" for code, (english, arabic) in _WORDS.items()}

def hold_together(first: str, later: str) -> str:
    """Keep the original reason even when verification adds another one."""
    return first if not later or later in first else " · ".join(filter(None, (first, later)))


def thread_reason(cap: int, available: float) -> str:
    return f"{REASONS['thread_limit']} [limit={cap}] [next={available}]"


def explain(status: str, reason: str, *, updated: float, now: float) -> list[dict[str, Any]]:
    from kazma_core.x_api.qualification import HOLD_TEXT

    fields = {"thread_limit": "xr-thread", "daily": "xr-day", "person": "xr-target", "posts": "x-max-day", "monthly": "x-max-month",
              "floor": "xr-floor", "cooldown": "xr-cooldown", "trigger": "xr-trigger", "audience_filter": "xr-policy",
              "reads": "xr-budget", "tokens": "xr-budget", "models": "xr-budget", "draft_only": "xr-subjects-section"}
    links = {"qualify": "/x?tab=datasets", **{k: "/settings?tab=x&section=publishing"
             for k in ("pause_auto", "pause_all", "permission", "hours", "subject_paused")}}
    codes = [code for code in _WORDS if f"[x.{code}]" in reason]
    codes.sort(key=lambda code: reason.index(f"[x.{code}]"))
    if status == "drafting":
        codes = ["stale_draft" if now - updated >= 600 else "drafting"]
    old = {"operator denied": "declined", "Drafting is disabled for this subject": "draft_disabled",
           "daily auto-reply cap": "daily", "already replied to @": "person", "Daily cap": "posts",
           "Monthly cap": "monthly", "thread cooldown": "cooldown", "trigger phrase absent": "trigger",
           "This subject permits drafts only": "draft_only", "recipient opted out": "opt_out"}
    for prefix, code in old.items():
        if reason.startswith(prefix) and code not in codes:
            codes.insert(0, code)
    if reason.startswith(tuple(HOLD_TEXT.values())):
        codes.insert(0, "qualify")
    if not codes and reason:
        return [{"code": "legacy", "en": reason, "ar": reason, "url": "", "at": updated}]
    def next_time(code: str) -> float:
        part = reason.partition(f"[x.{code}]")[2].partition("[x.")[0]
        raw = part.partition("[next=")[2].partition("]")[0]
        if len(raw) <= 24 and raw.replace(".", "", 1).isascii() and raw.replace(".", "", 1).isdigit():
            value = float(raw)
            return value if now < value < 253402300800 else 0
        return 0

    limit = reason.partition("[limit=")[2].partition("]")[0]
    def label(code: str, index: int) -> str:
        suffix = f" ({limit})" if code == "thread_limit" and limit.isdecimal() else ""
        if code in ("words", "no_links", "no_other_accounts", "no_prices", "no_contacts"):
            suffix = reason.partition(REASONS[code])[2].partition(" · ")[0]
        return _WORDS[code][index] + suffix

    return [{"code": code, "en": label(code, 0), "ar": label(code, 1), "at": updated, "next": next_time(code),
             "url": "/settings?tab=x#" + fields[code] if code in fields else links.get(code, "")}
            for code in codes]


#: What a person sending or booking a post is told about its sources. These
#: stop nothing for them: they are the ones reviewing it.
_SOURCE_NOTICES = {
    "days": ("The oldest source of this post is {days} days old at publication. The limit for an unattended post is {limit}. Check that it still holds.",
             "عمر أقدم مصدر لهذا المنشور عند نشره بالأيام: {days}. الحد للنشر دون مراجعة: {limit}. تأكّد من أنه ما زال صحيحًا."),
    "unrecorded": ("The version of this post's reference documents was not recorded. Check that they still say the same.",
                   "لم يُسجَّل إصدار الوثائق المرجعية لهذا المنشور. تأكّد من أن محتواها لم يتغيّر."),
}


def source_notice(told: dict[str, Any] | None) -> dict[str, str]:
    """``{"en", "ar"}`` for what was found (``references.attended_review_hold``), or empty."""
    said = [words for key, words in _SOURCE_NOTICES.items() if (told or {}).get(key)]
    return {lang: " ".join(words[index].format(**(told or {})) for words in said)
            for index, lang in enumerate(("en", "ar"))} if said else {}


def audience_changed(metadata: dict[str, Any], audience: str) -> bool:
    """Whether the account's *audience* is no longer the one a post was reviewed for.

    "unknown" names no audience. Its review said the audience was unverified,
    so verifying the account later changes nothing that was relied on.
    """
    reviewed = metadata.get("expected_audience")
    return reviewed in ("public", "protected") and reviewed != audience


def record_hold(reason: str, stage: str, operation_id: str = "") -> str:
    """Only catalogued text reaches the shared audit. No draft, handle, target or URL."""
    if not reason:
        return ""
    from kazma_core.x_api.audit import log_policy_hold
    from kazma_core.x_api.operation_context import current_operation_id
    from kazma_core.x_api.shadow import shadow_transport_blocked

    if not shadow_transport_blocked():
        code = next((key for key, message in REASONS.items() if reason == message or reason.startswith(message + " (")), "other")
        log_policy_hold(code, stage, operation_id or current_operation_id())
    return reason


def hold_reason(action: Action, *, stage: str = "", operation_id: str = "") -> str:
    try:
        code = decide(load_policy(), action, now=time.time())
    except unreadable_errors():
        logger.warning("Could not verify X publishing controls", exc_info=True)
        code = "unavailable"
    reason = REASONS[code] if code else ""
    return record_hold(reason, stage, operation_id) if stage else reason


def transport_hold(*, signed_revision: str = "") -> str:
    """Check again after authentication, including uploads and generic API writes."""
    return record_hold(_transport_problem(signed_revision), "transport")


def _transport_problem(signed_revision: str) -> str:
    from kazma_core.x_api.account_binding import credential_revision
    from kazma_core.x_api.config import _env_flag, get_x_config
    from kazma_core.x_api.operation_context import current_operation_id
    from kazma_core.x_api.ownership import x_tenant_id
    from kazma_core.x_api.publication_store import get_publication_store
    from kazma_core.x_api.restore import restore_paused

    try:
        if _env_flag("KAZMA_X_POST") is False or restore_paused():
            return REASONS["pause_all"]
        ident = current_operation_id()
        if not ident:
            return hold_reason(Action())
        row = get_publication_store().get(ident, tenant_id=x_tenant_id())
        if not row or row["state"] != "sending" or row["lease_until"] <= time.time():
            return REASONS["unavailable"]
        action = action_for(row)
        held = hold_reason(action)
        if held:
            return held
        import json

        metadata = json.loads(row["metadata"])
        if metadata.get("source_review"):
            from kazma_core.x_api.references import source_review_hold

            stale = source_review_hold(metadata["source_review"])
            if stale:
                return stale
        cfg = get_x_config()
        if (not cfg.can_post() or cfg.account_id != row["account_id"]
                or credential_revision(cfg.credentials) != row["credential_revision"]
                or signed_revision != row["credential_revision"]):
            return REASONS["identity_changed"]
        if audience_changed(metadata, cfg.audience):
            return REASONS["audience"]
        if metadata.get("media_ids"):
            from kazma_core.x_api.media_receipts import attachment_hold

            held = attachment_hold(metadata["media_ids"])
        if held or row["origin"] != "reply":
            return held
        from kazma_core.x_api.approval import binding_hold, evidence_binding_hold
        from kazma_core.x_api.consent import dispatch_hold
        from kazma_core.x_api.reply_store import get_reply_store

        summon_id = metadata["summon_id"]
        record = get_reply_store().get(summon_id)
        if not record or record.status != "sending" or record.draft_text != row["text"]:
            return REASONS["unavailable"]
        return (binding_hold(record.decision.get("approval_basis"))
                or evidence_binding_hold(record.decision, automatic=action.automatic_reply)
                or dispatch_hold(record, automatic=action.automatic_reply))
    except unreadable_errors():
        logger.warning("Could not verify X write permission", exc_info=True)
        return REASONS["unavailable"]
