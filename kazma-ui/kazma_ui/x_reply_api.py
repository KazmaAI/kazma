"""X auto-reply settings — read, save, and dry-run the operator's subjects.

Sits beside ``x_api.py``, which owns the connector itself (credentials, post,
delete, audit). This owns ``connectors.x.reply.*``: the modes, the caps, the
allowlist, and the declared subjects Kazma is allowed to have a view on.

Why a dedicated router rather than the generic ``PUT /api/settings``: the
subjects list is the only config in the product where a *malformed* entry is
silently harmless — ``stance._parse_subjects`` skips anything missing ``id``,
``match`` or ``view`` so one bad subject cannot disable the rest. That is the
right runtime behaviour and the wrong authoring experience: an operator who
fat-fingers a key gets a subject that simply never fires, with nothing to tell
them why. So saving validates and reports per-subject errors instead.

The dry-run endpoint is the point of the panel. Tuning a ``view`` is guesswork
until you can see what it produces, and the alternative — burning a real
summon per iteration — is slow, rate-capped, and irreversible.
"""

from __future__ import annotations

from kazma_core.x_api.owner_override import reply_limit

import asyncio
import json
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from kazma_core.errors import validation_error
from kazma_core.x_api import editorial, jobs
from kazma_core.x_api.fixed_rules import normalize_fixed_rules
from kazma_core.x_api.ownership import x_config_key, x_tenant_id
from kazma_core.x_api.reply_store import LiftReason, ReviewIssue
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool

logger = logging.getLogger(__name__)


def _invalid_rules(value: Any) -> bool:
    try:
        normalize_fixed_rules(value)
    except ValueError:
        return True
    return False


def _fixed_error(exc: RequestValidationError) -> dict | None:
    """Locate the refused entry without echoing the text the person typed."""
    for error in exc.errors():
        loc, value = error.get("loc", ()), error.get("input")
        if not loc or loc[-1] != "fixed_rules" or not isinstance(value, dict):
            continue
        for field in ("words", "allowed_sites"):
            items = value.get(field)
            if not isinstance(items, list):
                continue
            where = {"card": loc[-2] if len(loc) > 1 and isinstance(loc[-2], int) else None, "field": field}
            if items and all(isinstance(v, str) and not v.strip() for v in items):
                return {**where, "line": 1}
            kept = 0
            for line, item in enumerate(items, 1):
                if isinstance(item, str) and not item.strip():
                    continue
                kept += 1
                if kept > 256 or _invalid_rules({field: [item]}):
                    return {**where, "line": line}
    return None


class _ProblemsRoute(APIRoute):
    """A body these routes cannot read is refused as their other refusals are.

    ``{"ok": false, "error": "Fix these first.", "problems": [...]}`` in plain
    words, with FastAPI's list kept in ``detail`` for the page to word in its
    reader's language and the values posted never answered back. FastAPI's
    own answer put a list of objects in ``detail``, which Settings -> X showed
    as "[object Object],[object Object]" (2026-12-17).
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def worded(request: Request) -> Response:
            from kazma_ui.error_envelope import worded_validation

            try:
                return await handler(request)
            except RequestValidationError as exc:
                reply = worded_validation(exc, error="Fix these first.")
                if issue := _fixed_error(exc):
                    return JSONResponse({**json.loads(reply.body), "fixed_error": issue}, status_code=422)
                return reply

        return worded


router = APIRouter(prefix="/api/x/reply", tags=["x"], route_class=_ProblemsRoute)
protected_router = APIRouter(prefix="/api/x/reply", tags=["x"], route_class=_ProblemsRoute)

_CATEGORY = "connectors"


class _QualificationBody(BaseModel):
    report: dict[str, Any]


class _OwnerOverrideBody(BaseModel):
    """The owner override's switch. Turning it on needs ``confirm`` and the
    version of the words its dialog showed (``owner_override.ACKNOWLEDGEMENT_VERSION``)."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool
    confirm: StrictBool = False
    unrestricted: StrictBool = False
    clear_filters_at: int | None = Field(default=None, ge=0, strict=True)
    unrestricted_version: str = Field(default="", max_length=64)
    acknowledgement: str = Field(default="", max_length=64)


class SubjectBody(BaseModel):
    # `register` shadows a BaseModel attribute, so the field is named
    # `register_hint` and aliased back. The wire key stays `register` —
    # it matches the ConfigStore key and the docs, and renaming it to
    # dodge a Pydantic warning would be the tail wagging the dog.
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    id: str = Field(default="")
    match: list[str] = Field(default_factory=list)
    view: str = Field(default="")
    mood: str = Field(default="dry")
    register_hint: str = Field(default="", alias="register")
    fixed_rules: Annotated[dict[str, Any], AfterValidator(normalize_fixed_rules)] = Field(default_factory=dict)
    hard_lines: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    side: str = Field(default="")
    schema_version: int = 1
    revision: int = 1
    target: str = ""
    aliases: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    scope: str = ""
    exceptions: list[str] = Field(default_factory=list)
    allowed_moods: list[str] = Field(default_factory=list)
    allow_draft: StrictBool = True
    allow_auto: StrictBool = False
    evidence_policy: str = ""
    account_voice: str = ""
    account_facts: str = Field(default="", max_length=1000)
    libraries: list[str] = Field(default_factory=list)
    evidence_max_age_days: int = Field(default=30, ge=1, le=3650, strict=True)
    required_checks: list[str] = Field(default_factory=lambda: ["context", "target", "stance", "evidence", "safety"])
    counterexamples: list[str] = Field(default_factory=list)
    owner: str = ""
    change_reason: str = ""
    reply_style: dict[str, Any] = Field(default_factory=dict)

    def for_save(self):
        omitted = {"fixed_rules"} - self.model_fields_set
        return self.model_dump(by_alias=True, exclude=omitted)


class _PolicyDocumentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, strict=True, ge=1, le=1)
    settings_revision: int = Field(default=0, strict=True, ge=0)
    subjects: list[SubjectBody] = Field(max_length=100)
    editor_ids: list[str] = Field(default_factory=list, max_length=200)


class _XAISelectionBody(BaseModel):
    """An exact X provider/model pair; credentials stay in the registry."""

    model_config = ConfigDict(extra="forbid")
    selection: str = Field(default="global", max_length=20)
    provider: str = Field(default="", max_length=200)
    model: str = Field(default="", max_length=300)
    local_only: StrictBool = False
    roles: dict[str, dict[str, str]] = Field(default_factory=dict)


class ReplyConfigBody(BaseModel):
    fixed_rules: Annotated[dict[str, Any], AfterValidator(normalize_fixed_rules)] = Field(default_factory=dict)
    max_posts_per_day: int | None = Field(default=None, strict=True)
    max_posts_per_month: int | None = Field(default=None, strict=True)
    limits_only: StrictBool = False
    post_length_only: StrictBool = False
    job_review: jobs.Review | None = None
    editorial_review: editorial.Approval | None = None
    expected_revision: int | None = Field(default=None, ge=0, strict=True)
    enabled: bool = Field(default=False)
    mode: str = Field(default="off")
    summoners: list[str] = Field(default_factory=list)
    trigger: str = Field(default="")
    max_replies_per_day: int = Field(default=5, strict=True)
    max_replies_per_target_per_day: int = Field(default=1, strict=True)
    max_replies_per_thread: int = Field(default=20, strict=True)
    cooldown_per_thread_s: int = Field(default=3600, strict=True)
    min_target_followers: int = Field(default=500, strict=True)
    poll_interval_s: int = Field(default=600, strict=True)
    summoner_policy: str = Field(default="allowlist")
    allow_emoji_mood: bool = Field(default=True)
    stance_check: bool = Field(default=True)
    unmatched: str = Field(default="skip")
    use_knowledge: bool = Field(default=False)
    knowledge_library: str = Field(default="")
    open_thread_marker: str = Field(default="")
    close_thread_marker: str = Field(default="")
    #: Files X Agent's post drafting reads (x_api/references.py). None keeps
    #: what is saved, so a client that does not know the field never clears it.
    drafting_references: list[str] | None = Field(default=None)
    #: A Studio post's length (short / standard / full); None keeps it.
    post_length: str | None = Field(default=None)
    subjects: list[SubjectBody] = Field(default_factory=list)
    ai: _XAISelectionBody | None = Field(default=None)
    reply_style: dict[str, Any] | None = Field(default=None)


class _SubjectsBody(BaseModel):
    """Subjects only. A partial settings body must not reset the other keys."""

    model_config = ConfigDict(extra="forbid")

    expected_revision: int | None = Field(default=None, ge=0, strict=True)
    subjects: list[SubjectBody] = Field(max_length=100)


class SummonIdBody(BaseModel):
    summon_id: str = Field(default="")
    approval_token: str = Field(default="", max_length=64)


class _RetryBody(SummonIdBody):
    no_danger: StrictBool = False


class _ApproveBody(SummonIdBody):
    post_anyway: StrictBool = False
    edited: str | None = Field(default=None, max_length=25000)


class _DenyBody(SummonIdBody):
    issue: ReviewIssue = ""


class PreviewBody(BaseModel):
    # The subject as the editor holds it right now, unsaved edits and all.
    # Without this the dry run could only test stored config, so tuning a
    # view meant saving half-finished subjects to live config to see what
    # they produce.
    subject: SubjectBody | None = Field(default=None)
    parent_text: str = Field(default="")
    parent_handle: str = Field(default="")
    subject_id: str = Field(default="")
    mood: str = Field(default="")
    ai: _XAISelectionBody | None = Field(default=None)
    reply_style: dict[str, Any] | None = Field(default=None)
    compare_saved: StrictBool = False
    danger_only: StrictBool = False
    suggest_facts: StrictBool = False
    safety_only: StrictBool = False
    trial_wording: str = Field(default="", max_length=6000)


async def _csrf(request: Request) -> None:
    """Same Origin + X-Requested-With pair the X credential routes use."""
    from kazma_ui.x_api import _verify_same_origin as _shared

    await _shared(request)


def _safe_error(exc: Exception) -> JSONResponse:
    logger.exception("[x_reply_api] %s", exc)
    return JSONResponse(
        {"ok": False, "error": "Request failed. Details are in the server log."},
        status_code=500,
    )


def _actor(request: Request) -> str:
    from kazma_ui.auth import get_request_principal

    principal = get_request_principal(request) or {}
    return str(principal.get("user_id") or principal.get("username") or "local-operator")


def _tenant_keyed(items: list[tuple[str, Any, str]]) -> list[tuple[str, Any, str]]:
    """The batch's keys under the X account's tenant (reads settings: call in a thread)."""
    return [(x_config_key(key), value, category) for key, value, category in items]


def _validate_subjects(subjects: list[SubjectBody]) -> list[str]:
    """Use the same versioned validator as runtime loading."""
    from kazma_core.x_api.subject_policy import AliasConflict, normalize_cards
    from kazma_ui.i18n import current_language, t

    _, problems = normalize_cards(
        [subject.model_dump(by_alias=True) for subject in subjects], reject_catchall=True,
    )
    return [t("settings.xt.alias_conflict", current_language(), alias=issue.alias,
              first=issue.other, second=issue.subject) if isinstance(issue, AliasConflict) else issue
            for issue in problems]


@protected_router.post("/policy/validate", dependencies=[Depends(_csrf)])
def _validate_policy_document(body: _PolicyDocumentBody) -> JSONResponse:
    """Import into an unsaved editor; imported files cannot grant auto permission."""
    from kazma_core.x_api.subject_policy import normalize_cards

    subjects = [subject.model_copy(update={"allow_auto": False}) for subject in body.subjects]
    problems = _validate_subjects(subjects)
    if problems:
        return JSONResponse({"ok": False, "error": "Fix these first.", "problems": problems}, status_code=400)
    cards, _ = normalize_cards([subject.for_save() for subject in subjects])
    # Use the same Unicode comparison as revise_cards, including for older files.
    prior = {key.casefold(): key for key in body.editor_ids}
    matches = [prior.get(card["id"].casefold()) for card in cards]
    return JSONResponse({"ok": True, "subjects": cards, "matches": matches, "mode": "draft", "staged": True})


def _reply_holds(cfg, xcfg, override: bool, projection=None) -> list[dict[str, str]]:
    """All concurrent account holds, with stable destinations shared by both pages."""
    from kazma_core.x_api.governance import _window, load_policy
    from kazma_core.x_api.limits import capacity
    from kazma_core.x_api.qualification import _evaluation_hold_code
    from kazma_core.x_api.reply_store import get_reply_store
    from kazma_core.x_api.stance import _killed

    rows = []
    policy = load_policy()
    settings = "/settings?tab=x#"
    controls = "/x#xs-controls"

    def add(code: str, url: str, subject: str = "") -> None:
        rows.append({"key": "settings.xt.hold." + code, "url": url, "subject": subject})

    if not cfg.enabled or cfg.mode != "auto":
        add("draft" if cfg.enabled and cfg.mode == "draft" else "mode", settings + "xr-mode")
    if cfg.config_errors:
        add("configuration", settings + "xr-subjects-section")
    if cfg.summoner_policy != "anyone":
        add("allowlist" if cfg.summoners else "summoners", settings + "xr-policy")
    if cfg.trigger:
        add("trigger", settings + "xr-trigger", cfg.trigger)
    if cfg.can_draft() and not _poller_running():
        add("poller", settings + "xr-poll")
    if _killed() or not xcfg.can_post() or not xcfg.account_id:
        add("account", settings + "x-account-api-key")
    if not cfg.stance_check:
        add("stance_check_off", settings + "xr-check")
    if not override:
        if cfg.job_limit != "qualified":
            add("job_draft", settings + "xr-active-job")
        if evaluation := _evaluation_hold_code(cfg):
            add(evaluation, "/x?tab=datasets")
        if not xcfg.account_id or policy.permission_account != xcfg.account_id or not policy.disclosure_confirmed:
            add("permission_missing", controls)
    if policy.pause_all:
        add("all", controls)
    if policy.pause_auto:
        add("auto", controls)
    if policy.level != "normal":
        add("publishing_paused", "/x#xs-level")
    now = time.time()
    if _window(policy, now):
        add("hours", controls)
    for index, subject in enumerate(cfg.subjects):
        if not subject.allow_draft or (not subject.allow_auto and not override):
            add("subject", settings + f"xr-allow-{index}", subject.target or subject.id)
        if subject.id in policy.paused_subjects:
            add("paused", controls, subject.target or subject.id)
    room = projection if projection is not None else capacity(cfg, xcfg)
    if room["daily"]["next"] or (cfg.max_replies_per_day and
                                  get_reply_store().posted_since(now - 86400) >= cfg.max_replies_per_day):
        add("daily", settings + "xr-day")
    for code, anchor in (("posts", "x-max-day"), ("monthly", "x-max-month"), ("reads", "xr-budget"),
                         ("models", "xr-budget"), ("tokens", "xr-budget")):
        if room[code]["next"]:
            add(code, settings + anchor)
    return rows


def _limited_values(cfg, xcfg, limits):
    from kazma_core.config_store import get_config_store

    limited_values = {}
    for name in limits:
        prefix = "connectors.x." if name.startswith("max_posts") else "connectors.x.reply."
        saved = get_config_store().get(x_config_key(prefix + name))
        current = getattr(xcfg if name.startswith("max_posts") else cfg, name)
        if type(saved) is int and saved != current:
            limited_values[name] = {"saved": saved, "effective": current}
    return limited_values


def _payload() -> dict[str, Any]:
    """Current config plus the context the panel needs to explain itself."""
    from kazma_core.config_store import get_config_store
    from kazma_core.tenant_context import tenant_scope
    from kazma_core.x_api.config import get_x_config
    from kazma_core.x_api.model_selection import X_MODEL_ROLES, model_options, validate_selection
    from kazma_core.x_api.owner_override import override_state
    from kazma_core.x_api.qualification import HOLD_TEXT, qualification_decision
    from kazma_core.x_api.stance import MOOD_EMOJI, MOODS, get_reply_config

    with tenant_scope(x_tenant_id()):
        settings_revision = get_config_store().get(x_config_key("connectors.x.reply.settings_revision"), 0)
        cfg = get_reply_config()
        xcfg = get_x_config()
        ai = validate_selection(get_config_store().get(x_config_key("connectors.x.ai")))
        ai_options = model_options()
        hold_code, waived_code = qualification_decision(cfg)
        owner_override = override_state()
        from kazma_core.x_api.limits import capacity, mismatches, ranges

        room = capacity(cfg, xcfg)
        changed_handles = mismatches(cfg, xcfg.account_id)
        limits = ranges(bool(owner_override.get("unrestricted")))
        limited_values = _limited_values(cfg, xcfg, limits)
        reply_holds = _reply_holds(cfg, xcfg, owner_override["active"], room)
        if not hold_code:
            from kazma_core.x_api.governance import Action, hold_reason, load_policy

            policy = load_policy()
            # The override's own words confirm X's rules, for the account it is bound to.
            if not owner_override["active"] and (not xcfg.account_id or policy.permission_account != xcfg.account_id
                                                 or not policy.disclosure_confirmed):
                hold_code = "permission_missing"
            elif hold_reason(Action(automatic_reply=True)):
                hold_code = "publishing_paused"
        if hold_code:
            # Held by something the override never waives: it is not what lets replies out.
            waived_code = ""
    live_code, live_values = _live_status(cfg, xcfg, hold_code=hold_code, override=owner_override["active"])

    result = {
        "ok": True,
        "reply_holds": reply_holds,
        "capacity": room, "limit_ranges": limits, "limited_values": limited_values,
        "settings_revision": settings_revision,
        "max_posts_per_day": xcfg.max_posts_per_day,
        "max_posts_per_month": xcfg.max_posts_per_month,
        "enabled": cfg.enabled,
        "mode": cfg.mode if cfg.enabled else "off",
        "ai": ai,
        "ai_options": ai_options,
        "ai_roles": [role for role in X_MODEL_ROLES if role not in ("classification", "evidence")],
        # The page words the codes in its language (settings.xt.hold.<code>,
        # settings.xt.reason.<code>); the English is for API callers and logs.
        "auto_qualification_hold": HOLD_TEXT[hold_code] if hold_code else "",
        "auto_qualification_hold_code": hold_code,
        # The owner's override (x_api.owner_override): whether it is on and
        # holds, and the evaluation hold it waives now ("" when none). Where
        # the page shows the hold, an override that holds reads as on.
        "owner_override": owner_override,
        "auto_owner_override": waived_code,
        "summoners": list(cfg.summoners),
        "changed_handles": changed_handles,
        "trigger": cfg.trigger,
        "saved_filters": {"trigger": cfg.trigger, "allowlist": cfg.summoner_policy != "anyone"},
        "max_replies_per_day": cfg.max_replies_per_day,
        "max_replies_per_target_per_day": cfg.max_replies_per_target_per_day,
        "max_replies_per_thread": cfg.max_replies_per_thread,
        "cooldown_per_thread_s": cfg.cooldown_per_thread_s,
        "min_target_followers": cfg.min_target_followers,
        "poll_interval_s": cfg.poll_interval_s,
        "summoner_policy": cfg.summoner_policy,
        "allow_emoji_mood": cfg.allow_emoji_mood,
        "stance_check": cfg.stance_check,
        "unmatched": cfg.unmatched,
        "use_knowledge": cfg.use_knowledge,
        "knowledge_library": cfg.knowledge_library,
        "open_thread_marker": cfg.open_thread_marker,
        "close_thread_marker": cfg.close_thread_marker,
        "drafting_references": list(cfg.drafting_references),
        "editorial": editorial.presentation(xcfg.account_id),
        "jobs": jobs.presentation(xcfg.account_id),
        "fixed_rules": cfg.fixed_rules,
        "invalid_rules": ([None] if _invalid_rules(cfg.fixed_rules) else []) + [
            card.id for card in cfg.subjects if _invalid_rules(card.fixed_rules)
        ],
        "post_length": cfg.post_length,
        "subjects": [asdict(subject) for subject in cfg.subjects],
        "reply_style": cfg.reply_style,
        "moods": sorted(MOODS),
        # The panel shows the emoji legend rather than making the
        # operator guess which ones are wired.
        "mood_emoji": {e: m for e, m in MOOD_EMOJI.items()},
        # The panel shows these rather than letting the operator discover them
        # by watching nothing happen.
        "connector_ready": xcfg.can_post(),
        "handle": xcfg.handle,
        "can_draft": cfg.can_draft(),
        # Is the poller actually running right now? can_draft() says the SAVED
        # config would allow it; this says whether the loop exists, which is a
        # different question after a config change without a restart.
        "poller_running": _poller_running(),
        "live_reason": _live_text(live_code, live_values),
        "live_reason_code": live_code,
        "live_reason_values": live_values,
    }
    result["readiness"] = _readiness(result)
    return result


def _readiness(shown: dict[str, Any]) -> dict[str, Any]:
    mode = shown["mode"] if shown["enabled"] else "off"
    stops, audience, subjects = [], [], []
    for row in shown["reply_holds"]:
        code = row["key"].rsplit(".", 1)[-1]
        if code == "daily" and set(shown.get("summoners", ())) - set(shown.get("changed_handles", ())):
            audience.append({**row, "key": "settings.xt.hold.unlisted"})
        elif code in ("trigger", "allowlist"):
            audience.append(row)
        elif code in ("subject", "paused"):
            subjects.append(row)
        else:
            stops.append(row)
    ready = mode == "auto" and not stops and shown["live_reason_code"] in ("live", "voice_only")
    return {"mode": mode, "automatic": ready, "stops": stops, "audience": audience, "subjects": subjects,
            "next": max((v["next"] for k, v in shown["capacity"].items()
                         if k != "daily" or not any(r["key"].endswith(".unlisted") for r in audience)), default=0)}


# The English of each live-status code. The page words the same codes from
# its catalog (settings.xt.reason.<code>); a code added here needs both.
_LIVE_TEXT: dict[str, str] = {
    "connector_not_ready": "X is not posting-ready. Save and test credentials in Account and keys.",
    "disabled": "Auto-reply is OFF. Choose Draft or Auto and apply changes.",
    "mode_off": "Mode is 'off'. Pick draft or auto, then press Save.",
    "policy_errors": "Subject policy needs correction before drafting: {errors}",
    "no_summoners": "No trusted handles saved, so nobody can summon it.",
    "poller_stopped": (
        "Saved and live in {mode} mode, but the mentions poller is not "
        "running — Save again to start it, or restart Kazma. /x roast works meanwhile."
    ),
    "auto_held": "Mentions poller running; automatic publishing held. {hold}",
    "all_reviewed": "Mentions poller running; every subject requires review before publishing.",
    "voice_only": "Live in {mode} mode, poller running, voice-only — no subjects, emoji picks the tone.",
    "live": "Live in {mode} mode, poller running, {subjects}.",
}


def _live_status(cfg: Any, xcfg: Any, *, hold_code: str | None = None,
                 override: bool = False) -> tuple[str, dict[str, Any]]:
    """Is this thing actually going to do anything, and if not, why: a code
    and the values its sentence names.

    An operator can have a working dry run and a completely inert feature at
    the same time -- the preview reads the card in the editor, everything else
    reads saved config. That happened on the first live test: subject typed,
    preview drafting happily, `enabled` never saved, and a real mention on X
    went nowhere with nothing to explain it.
    """
    if not xcfg.can_post():
        return "connector_not_ready", {}
    if not cfg.enabled:
        return "disabled", {}
    if cfg.mode == "off":
        return "mode_off", {}
    if cfg.config_errors:
        return "policy_errors", {"errors": "; ".join(cfg.config_errors)}
    if not cfg.summoners and cfg.summoner_policy != "anyone":
        return "no_summoners", {}
    if not _poller_running():
        return "poller_stopped", {"mode": cfg.mode}
    n = len(cfg.subjects)
    if cfg.mode == "auto":
        if hold_code is None:
            from kazma_core.x_api.qualification import qualification_hold_code

            hold_code = qualification_hold_code(cfg)
        if hold_code:
            return "auto_held", {"hold": hold_code}
        if not override and not any(subject.allow_auto for subject in cfg.subjects):
            return "all_reviewed", {}
    if n == 0:
        return "voice_only", {"mode": cfg.mode}
    return "live", {"mode": cfg.mode, "n": n}


def _live_text(code: str, values: dict[str, Any]) -> str:
    """The English sentence of a live-status code."""
    from kazma_core.english_count import count_noun
    from kazma_core.x_api.qualification import HOLD_TEXT

    filled = dict(values)
    if "hold" in filled:
        filled["hold"] = HOLD_TEXT.get(filled["hold"], filled["hold"])
    if "n" in filled:
        filled["subjects"] = count_noun(filled["n"], "subject")
    return _LIVE_TEXT[code].format(**filled)


def _live_reason(cfg: Any, xcfg: Any, *, hold_code: str | None = None) -> str:
    """One sentence, in English: is this thing actually going to do anything."""
    code, values = _live_status(cfg, xcfg, hold_code=hold_code)
    return _live_text(code, values)


@router.get("")
def x_reply_status(request: Request) -> JSONResponse:
    try:
        from kazma_ui.auth import admin_decision

        payload = _payload()
        payload["can_edit_subjects"] = admin_decision(request) == "ok"
        return JSONResponse(payload)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


@router.get("/recent")
def x_reply_recent(limit: int = 20) -> JSONResponse:
    """Recent summons — including the skipped ones, which are the useful half.

    "Why didn't it reply?" is the question this panel exists to answer, and a
    list that showed only successes would answer everything except that.
    """
    try:
        from kazma_core.x_api.reply_store import get_reply_store

        rows = get_reply_store().recent(limit=max(1, min(100, int(limit))))
        return JSONResponse({"ok": True, "rows": [r.to_dict() for r in rows]})
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


def _may_lift(request: Request | None) -> bool:
    """An administrator in their own signed-in session: undoing a person's
    request to stop is a person's decision, never a key's a program holds."""
    from kazma_ui.auth import admin_decision, get_request_principal

    principal = (get_request_principal(request) or {}) if request else {}
    return principal.get("source") == "session" and admin_decision(request) == "ok"


@router.get("/conversations")
def x_reply_conversations(request: Request = None, limit: int = 30, query: str = "", state: str = "",  # type: ignore[assignment]
                          cursor: str = "", side: str = "", mood: str = "", exact: str = "") -> JSONResponse:
    """Whole exchanges, newest first — who summoned, what was said, what Kazma said.

    Distinct from ``/recent``, which is a state list for the settings panel.
    This is the reading view: three turns per row, so "why did it say that?"
    is answerable without opening X and reconstructing the thread by hand.

    Skipped and failed summons are included on purpose. "It did not reply"
    is the most common question, and an exchange showing the incoming post
    with `no declared subject matched` against it is the answer.
    """
    try:
        from kazma_core.x_api.approval import source_age_notice
        from kazma_core.x_api.consent import reading_state, recipient_facts
        from kazma_core.x_api.reply_store import get_reply_store

        from kazma_core.x_api.reply import reply_target_id

        page = get_reply_store().conversation_page(limit=limit, query=query, state=state, cursor=cursor,
                                                   side=side, mood=mood, exact=exact)
        rows = page.pop("rows")
        people = {r.summon_id: recipient_facts(r).get("recipient", "") for r in rows}
        opt_outs = get_reply_store().opt_outs(set(people.values()) - {""})
        from kazma_ui.auth import admin_decision

        from kazma_ui.x_api import own_click_denied

        own_denial = own_click_denied()
        may_lift = _may_lift(request)
        may_clear = request is not None and admin_decision(request) == "ok"
        from kazma_core.x_api.publication_store import get_publication_store

        from kazma_core.x_api.capabilities import draft_char_cap
        from kazma_core.x_api.stance import get_reply_config
        from kazma_core.x_api.text_length import validate_text

        names = {subject.id: subject.target for subject in get_reply_config().subjects}
        maximum = draft_char_cap()
        out = []
        for r in rows:
            from kazma_core.x_api.review_card import actions

            available = actions(r)
            writing = r.status == "drafting" and not available["retry"]
            previous = ""
            if not r.draft_text and r.attempt_no > 1 and (writing or r.status in {"failed", "skipped"}):
                previous = next((entry["record"]["draft_text"] for entry in get_reply_store().history(r.summon_id)
                                 if entry["record"].get("draft_text")), "")
            can_approve = available["approve"]
            duplicate = get_publication_store().duplicate_post(r.draft_text) if can_approve else {}
            original = str(duplicate.get("tweet_id") or "")
            out.append({
                "duplicate": bool(duplicate),
                "duplicate_url": f"https://x.com/i/web/status/{original}" if original.isdigit() else "",
                "summon_id": r.summon_id,
                # Said again when Approve is pressed: the draft may have waited.
                "notice": source_age_notice(r.decision) if can_approve else {},
                "opt_out": _opt_out_view(r, opt_outs.get(people[r.summon_id]), may_lift),
                "reply_to_id": reply_target_id(r.summon_id, r.parent_id),
                "approval_token": r.approval_token,
                "attempt_no": r.attempt_no,
                "parent_id": r.parent_id,
                # Who wrote the post being replied to.
                "target": r.target_handle,
                "said": r.parent_text,
                # Who called Kazma in, and how.
                "summoner": r.summoner,
                "summon": r.summon_text,
                # What Kazma said, or why it did not.
                "reply": r.draft_text,
                "status": r.status,
                "can_approve": can_approve and own_denial is None,
                "approver_required": own_denial is not None and (can_approve or bool(r.tweet_id)),
                "can_deny": available["deny"],
                "max_chars": maximum,
                "weighted_chars": validate_text(r.draft_text, maximum=maximum).weighted,
                "subject_names": [names.get(sid) for sid in
                                  (r.decision.get("subject_ids") or ([r.subject_id] if r.subject_id else []))],
                "final_safety": r.decision.get("final_safety"),
                "facts_rewritten": bool(r.decision.get("facts_rewritten")),
                "writing": writing,
                "previous_reply": previous,
                "can_retry": available["retry"] and not writing,
                "escalation": r.decision.get("escalation"),
                "danger_id": r.danger_id,
                "can_clear": may_clear and bool(r.danger_id) and r.status == "awaiting_approval",
                "needs_reconciliation": r.status in ("sending", "outcome_unknown"),
                "can_archive": r.can_archive and (not r.tweet_id or own_denial is None),
                "subject": r.subject_id,
                "objective": (not (r.subject_id or "").strip()) and r.status != "skipped",
                "checks": r.decision.get("checks", []),
                # Released for automatic publishing by the owner's override,
                # not by an evaluation: the row says "owner override".
                "unrestricted": (r.decision.get("owner_override") or {}).get("unrestricted") is True,
                "owner_override": isinstance(r.decision.get("owner_override"), dict),
                "effective_policy": r.decision.get("effective_policy", {}),
                "context": r.decision.get("context", {}),
                "models": r.decision.get("models", []),
                "reason": r.reason,
                "reasons": r.reasons(),
                "tweet_id": r.tweet_id,
                "url": (
                    f"https://x.com/i/web/status/{r.tweet_id}"
                    if r.tweet_id else
                    (f"https://x.com/i/web/status/{r.parent_id}" if r.parent_id else "")
                ),
                "at": r.created_at,
            })
        return JSONResponse({"ok": True, **page, "rows": out, "reading": reading_state()})
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": validation_error(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


@router.get("/history/{summon_id}")
def x_reply_history(summon_id: str) -> JSONResponse:
    try:
        from kazma_core.x_api.reply_store import ReplyRecord, get_reply_store

        history = get_reply_store().history(summon_id, limit=200)
        return JSONResponse({"ok": True, "rows": [{**entry, "actor": entry["record"].get("decision_actor", ""),
                                                   "issue": entry["record"].get("review_issue", ""),
                                                   "record": ReplyRecord(entry["record"]).to_dict()} for entry in history]})
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


def _save_warnings(body: ReplyConfigBody, *, mode: str, policy: str) -> list[str]:
    """What an operator should know about settings that save as they asked."""
    from kazma_core.x_api.stance import MODE_AUTO, SUMMON_ANYONE

    # `anyone` + `auto` is the one combination where a stranger's tweet
    # causes an unattended post under the operator's name. It is their
    # account and their call, so this warns rather than refuses — but it
    # says so out loud rather than letting it be discovered in the
    # replies. The other rails still hold: subject match, three caps, the
    # follower floor and the content screen.
    warnings: list[str] = []
    if body.enabled and mode == MODE_AUTO and not body.stance_check:
        warnings.append(
            "Stance check is off. Auto mode will hold drafts for approval; "
            "mandatory verification and release qualification cannot be disabled."
        )
    if body.enabled and policy == SUMMON_ANYONE and mode == MODE_AUTO:
        warnings.append(
            "Anyone can summon and replies post unattended. A stranger's "
            "mention will publish under your name without you reading it. "
            "Consider 'draft' until you have watched it for a while."
        )
    if body.enabled and policy == SUMMON_ANYONE and not body.summoners:
        warnings.append(
            "With no handles listed, nobody is a trusted summoner, so the "
            "emoji tone control is inactive — every reply uses the "
            "subject's own mood."
        )
    return warnings


def _save_revision(expected: int | None) -> tuple[str, int] | None:
    """Only the first writer of an untouched configuration may omit its revision."""
    from kazma_core.config_store import get_config_store

    store = get_config_store()
    key = x_config_key("connectors.x.reply.settings_revision")
    prefix = key.rsplit(".", 1)[0]
    snapshot = store.snapshot(prefix)
    revision = snapshot.stored(key, 0)
    if expected is None:
        if snapshot.stored(prefix) is not None:
            return None
        for suffix in ("ai", "drafting", "jobs", "max_posts_per_day", "max_posts_per_month"):
            other = x_config_key("connectors.x." + suffix)
            if store.snapshot(other).stored(other) is not None:
                return None
    elif expected != revision:
        return None
    return key, revision


def _incomplete(body: ReplyConfigBody) -> bool:
    """Optional additions are only written when sent. All defaulted writes require input."""
    from kazma_core.x_api.config import get_x_config
    from kazma_core.x_api.limits import ranges
    from kazma_core.x_api.stance import get_reply_config

    missing = ReplyConfigBody.model_fields.keys() - body.model_fields_set - {
        "limits_only", "post_length_only", "expected_revision", "job_review", "editorial_review",
        "ai", "drafting_references", "reply_style", "post_length", "fixed_rules",
    }
    if not missing:
        return False
    # The editor omits caps held below their saved value so an unrelated edit preserves them.
    limits = ranges(reply_limit() == 500)
    return bool(missing - limits.keys()) or bool(missing - _limited_values(
        get_reply_config(), get_x_config(), limits).keys())


def _reload() -> JSONResponse:
    return JSONResponse({"ok": False, "error": "X settings changed. Reload and review before saving."}, status_code=409)


@protected_router.put("", dependencies=[Depends(_csrf)])
async def x_reply_save(body: ReplyConfigBody) -> JSONResponse:
    try:
        from kazma_core.config_store import get_config_store
        from kazma_core.x_api.stance import MODE_AUTO, MODE_DRAFT, MODE_OFF

        # With no tenant bound, the tenant rule is a settings read: every X
        # key is resolved off the loop (audit 2026-10-26 AUD-111).
        observed = await asyncio.to_thread(_save_revision, body.expected_revision)
        if observed is None:
            return _reload()
        revision_key, revision = observed
        if body.post_length_only or body.limits_only:
            return await _partial_save(body, revision_key, revision)
        try:
            limit_items = await asyncio.to_thread(_limit_items, body)
        except ValueError as exc:
            return _limit_refusal(exc)

        if await asyncio.to_thread(_incomplete, body):
            return JSONResponse({"ok": False, "error": "Incomplete X settings. Reload before saving."}, status_code=400)
        problems = _validate_subjects(body.subjects)
        ai = None
        if body.ai is not None:
            from kazma_core.x_api.model_selection import (
                XModelUnavailableError,
                validate_provider,
                validate_selection,
            )

            try:
                ai = validate_selection(body.ai.model_dump(exclude_unset=True))
                await asyncio.to_thread(validate_provider, ai)
            except XModelUnavailableError as exc:
                problems.append(validation_error(exc))
        if problems:
            return JSONResponse(
                {"ok": False, "error": "Fix these first.", "problems": problems},
                status_code=400,
            )

        mode = (body.mode or MODE_OFF).strip().lower()
        if mode not in (MODE_OFF, MODE_DRAFT, MODE_AUTO):
            mode = MODE_OFF
        if not body.enabled:
            mode = MODE_OFF
        if body.enabled and mode == MODE_OFF:
            return JSONResponse(
                {
                    "ok": False,
                    "error": (
                        "Auto-reply is enabled but the mode is 'off'. Pick "
                        "'draft' (Kazma asks before posting) or 'auto'."
                    ),
                },
                status_code=400,
            )
        from kazma_core.x_api.stance import SUMMON_ALLOWLIST, SUMMON_ANYONE

        policy = (body.summoner_policy or SUMMON_ALLOWLIST).strip().lower()
        if policy not in (SUMMON_ALLOWLIST, SUMMON_ANYONE):
            policy = SUMMON_ALLOWLIST

        if body.enabled and policy == SUMMON_ALLOWLIST and not body.summoners:
            return JSONResponse(
                {
                    "ok": False,
                    "error": (
                        "No summoners listed. An empty allowlist means nobody "
                        "can summon Kazma, so nothing would ever fire. Add "
                        "your own handle, or switch to 'anyone'."
                    ),
                },
                status_code=400,
            )

        warnings = _save_warnings(body, mode=mode, policy=policy)
        from kazma_core.x_api.subject_policy import normalize_cards, revise_cards

        subjects, _ = normalize_cards(
            [subject.for_save() for subject in body.subjects], reject_catchall=True,
        )
        outside = await _library_space_refusal(subjects)
        if outside is not None:
            return outside
        previous = await asyncio.to_thread(
            lambda: get_config_store().get(x_config_key("connectors.x.reply.subjects"), [])
        )
        subjects = revise_cards(previous, subjects)
        from kazma_core.x_api.reply_style import normalize_style

        style = None
        if body.reply_style is not None:
            try:
                style = normalize_style(body.reply_style, general=True)
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": validation_error(exc)}, status_code=400)

        from kazma_core.x_api.references import reference_warnings, validate_paths

        from kazma_core.x_api.reply_style import POST_LENGTHS

        if body.post_length is not None and body.post_length not in POST_LENGTHS:
            return JSONResponse({"ok": False, "error": "Post length must be short, standard or full."},
                                status_code=400)
        references = None
        if body.drafting_references is not None:
            try:
                references = list(validate_paths(body.drafting_references))
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": validation_error(exc)}, status_code=400)
            # Saved either way (the file may be created next); said now, not
            # at the first Generate.
            warnings.extend(await asyncio.to_thread(reference_warnings, tuple(references)))

        items: list[tuple[str, Any, str]] = [
            ("connectors.x.reply.enabled", bool(body.enabled), _CATEGORY),
            ("connectors.x.reply.mode", mode, _CATEGORY),
            (
                "connectors.x.reply.summoners",
                [h.strip().lstrip("@").lower() for h in body.summoners if h.strip()],
                _CATEGORY,
            ),
            ("connectors.x.reply.trigger", body.trigger.strip(), _CATEGORY),
            *limit_items,
            ("connectors.x.reply.summoner_policy", policy, _CATEGORY),
            (
                "connectors.x.reply.allow_emoji_mood",
                bool(body.allow_emoji_mood),
                _CATEGORY,
            ),
            (
                "connectors.x.reply.stance_check",
                bool(body.stance_check),
                _CATEGORY,
            ),
            (
                "connectors.x.reply.unmatched",
                "voice" if (body.unmatched or "").strip().lower() == "voice" else "skip",
                _CATEGORY,
            ),
            (
                "connectors.x.reply.use_knowledge",
                bool(body.use_knowledge),
                _CATEGORY,
            ),
            (
                "connectors.x.reply.knowledge_library",
                (body.knowledge_library or "").strip(),
                _CATEGORY,
            ),
            (
                "connectors.x.reply.open_thread_marker",
                (body.open_thread_marker or "").strip(),
                _CATEGORY,
            ),
            (
                "connectors.x.reply.close_thread_marker",
                (body.close_thread_marker or "").strip(),
                _CATEGORY,
            ),
            ("connectors.x.reply.subjects", subjects, _CATEGORY),
        ]
        if ai is not None:
            items.append(("connectors.x.ai", ai, _CATEGORY))
        if references is not None:
            items.append(("connectors.x.drafting.reference_files", references, _CATEGORY))
        if body.job_review is not None:
            if body.expected_revision is None or body.mode.strip().lower() == MODE_AUTO:
                return JSONResponse({"ok": False, "error": "Save job changes in draft or off mode first."}, status_code=409)
            try:
                limits = await asyncio.to_thread(jobs.approve, body.job_review, revision)
            except ValueError:
                return JSONResponse({"ok": False, "error": "Verify the account and review job limits."}, status_code=409)
            items.append(("connectors.x.jobs", limits, _CATEGORY))
        if body.editorial_review is not None:
            if body.expected_revision is None:
                return JSONResponse({"ok": False, "error": "Refresh before approving public sources."}, status_code=409)
            try:
                approved = await asyncio.to_thread(editorial.approve, body.editorial_review, revision)
            except ValueError:
                return JSONResponse({"ok": False, "error": "Check the verified account and sources."}, status_code=409)
            items.append(("connectors.x.drafting.editorial", approved, _CATEGORY))
        if "fixed_rules" in body.model_fields_set:
            items.append(("connectors.x.reply.fixed_rules", body.fixed_rules, _CATEGORY))
        if body.post_length is not None:
            items.append(("connectors.x.drafting.post_length", body.post_length, _CATEGORY))
        if style is not None:
            items.append(("connectors.x.reply.style", style, _CATEGORY))
        return await _commit_settings(items, revision_key, revision, warnings)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


async def _partial_save(body: ReplyConfigBody, revision_key: str, revision: int) -> JSONResponse:
    from kazma_core.x_api.reply_style import POST_LENGTHS

    if body.expected_revision is None or body.job_review or body.editorial_review:
        return JSONResponse({"ok": False, "error": "Reload settings before applying changes."}, status_code=409)
    if body.post_length_only:
        if body.limits_only or body.post_length not in POST_LENGTHS:
            return JSONResponse({"ok": False, "error": "Review the post length."}, status_code=400)
        items = [("connectors.x.drafting.post_length", body.post_length, _CATEGORY)]
    else:
        try:
            items = await asyncio.to_thread(_limit_items, body)
        except ValueError as exc:
            return _limit_refusal(exc)
    return await _commit_settings(items, revision_key, revision, [])


class _LimitRange(ValueError):
    def __init__(self, field: str, low: int, high: int):
        super().__init__(f"{field} outside {low}–{high}")
        self.field, self.low, self.high = field, low, high


_LIMIT_LABELS = {
    "max_posts_per_day": "settings.x_max_day",
    "max_posts_per_month": "settings.x_max_month",
    "max_replies_per_day": "settings.xt.max_day",
    "max_replies_per_target_per_day": "settings.xt.max_account",
    "max_replies_per_thread": "settings.xt.max_thread",
    "cooldown_per_thread_s": "settings.xt.cooldown",
    "min_target_followers": "settings.xt.min_followers",
    "poll_interval_s": "settings.xt.poll",
}


def _limit_refusal(exc: ValueError) -> JSONResponse:
    from kazma_core.errors import safe_error
    from kazma_ui.i18n import current_language, t

    lang = current_language()
    if isinstance(exc, _LimitRange) and exc.field in _LIMIT_LABELS:
        label = t(_LIMIT_LABELS[exc.field], lang)
        # The form displays minutes while the API accepts seconds.
        scale = 60 if exc.field == "poll_interval_s" else 1
        bounds = t("settings.xt.limit_range", lang, low=exc.low // scale, high=exc.high // scale)
        logger.info("[x_reply_api] refused range for %s", exc.field)
        return JSONResponse({"ok": False, "error": f"{label} · {bounds}", "field": exc.field}, status_code=400)
    return JSONResponse({"ok": False, "error": t("x_studio.check_limits", lang),
                         "ref": safe_error(exc).ref}, status_code=400)


def _limit_items(body: ReplyConfigBody) -> list[tuple[str, Any, str]]:
    from kazma_core.x_api.limits import CONFIRMED, LEGACY, confirmed, ranges

    maxima = ranges(reply_limit() == 500)
    values = confirmed()
    items = []
    for name, (low, high) in maxima.items():
        if name not in body.model_fields_set:
            continue
        if name == "max_replies_per_target_per_day":
            from kazma_core.x_api.stance import get_reply_config

            daily = (body.max_replies_per_day if "max_replies_per_day" in body.model_fields_set
                     else get_reply_config().max_replies_per_day)
            high = min(high, daily or high)
        value = getattr(body, name)
        if type(value) is not int or not low <= value <= high:
            raise _LimitRange(name, low, high)
        prefix = "connectors.x." if name.startswith("max_posts") else "connectors.x.reply."
        items.append((prefix + name, value, _CATEGORY))
        if name in LEGACY:
            values[name] = value
    if values:
        items.append((CONFIRMED, values, _CATEGORY))
    return items


async def _commit_settings(items, revision_key, revision, warnings):
    from kazma_core.config_store import ConfigRevisionConflict, get_config_store

    items.append(("connectors.x.reply.settings_revision", revision + 1, _CATEGORY))
    try:
        # The tenant rule behind x_config_key is a settings read, so the
        # keys are resolved in the thread too (AUD-111).
        keyed = await asyncio.to_thread(_tenant_keyed, items)
        await asyncio.to_thread(get_config_store().batch_set, keyed,
                                expected=(revision_key, revision))
    except ConfigRevisionConflict:
        return JSONResponse({"ok": False, "error": "Settings changed. Reload and review before saving."}, status_code=409)

    # Start/stop the poller now so Save is the action, not a restart.
    try:
        from kazma_core.x_api.mentions_fire import ensure_mentions_loop

        await ensure_mentions_loop()
    except Exception:
        logger.exception("[x_reply_api] ensure_mentions_loop failed")

    payload = await asyncio.to_thread(_payload)
    # A newer revision means another tab saved after this write: it is stored.
    if payload.get("settings_revision", 0) < revision + 1:
        return _reload()
    payload["saved"] = True
    payload["warnings"] = warnings
    payload["restart_required_for_poller"] = bool(
        payload.get("can_draft") and not payload.get("poller_running")
    )
    return JSONResponse(payload)



async def _library_space_refusal(subjects: list) -> JSONResponse | None:
    """400 when a card names a library this space cannot read."""
    library_ids: list[str] = []
    for card in subjects:
        for library_id in card.get("libraries") or []:
            if library_id not in library_ids:
                library_ids.append(library_id)
    if not library_ids:
        return None
    try:
        refused = await asyncio.to_thread(_libraries_outside_space, library_ids)
    except (PermissionError, ValueError):
        return JSONResponse({"ok": False, "error": "Cannot verify library access in this space."}, status_code=400)
    if refused:
        return JSONResponse(
            {"ok": False, "error": "One or more libraries are not in this space."},
            status_code=400,
        )
    return None


def _libraries_outside_space(library_ids: list[str]) -> list[str]:
    """Library ids this space cannot read. Call off the event loop."""
    from kazma_core.stores.knowledge import get_knowledge_store
    from kazma_core.x_api.ownership import x_tenant_id

    store = get_knowledge_store()
    tenant = x_tenant_id()
    refused: list[str] = []
    for library_id in library_ids:
        row = store.get_library_for_tenant(library_id, tenant)
        if row is None or row.get("archived"):
            refused.append(library_id)
    return refused


@protected_router.put("/subjects", dependencies=[Depends(_csrf)])
async def x_reply_save_subjects(request: Request, body: _SubjectsBody) -> JSONResponse:
    """Write only the subject list. An administrator saves; others get 403.

    The role middleware does not list this path. ``require_admin`` is the lock.
    """
    from kazma_ui.auth import require_admin

    denied = await asyncio.to_thread(require_admin, request)
    if denied is not None:
        return denied
    from kazma_core.config_store import ConfigRevisionConflict, get_config_store
    from kazma_core.x_api.subject_policy import normalize_cards, revise_cards

    observed = await asyncio.to_thread(_save_revision, body.expected_revision)
    if observed is None:
        return _reload()
    revision_key, revision = observed
    problems = _validate_subjects(body.subjects)
    if problems:
        return JSONResponse(
            {"ok": False, "error": "Fix these first.", "problems": problems},
            status_code=400,
        )
    subjects, _ = normalize_cards(
        [subject.for_save() for subject in body.subjects],
        reject_catchall=True,
    )
    refusal = await _library_space_refusal(subjects)
    if refusal is not None:
        return refusal
    previous = await asyncio.to_thread(
        lambda: get_config_store().get(x_config_key("connectors.x.reply.subjects"), [])
    )
    subjects = revise_cards(previous, subjects)
    items = [
        ("connectors.x.reply.subjects", subjects, _CATEGORY),
        ("connectors.x.reply.settings_revision", revision + 1, _CATEGORY),
    ]
    try:
        keyed = await asyncio.to_thread(_tenant_keyed, items)
        await asyncio.to_thread(
            get_config_store().batch_set, keyed, expected=(revision_key, revision),
        )
    except ConfigRevisionConflict:
        return JSONResponse({"ok": False, "error": "Settings changed. Reload and review before saving."}, status_code=409)
    payload = await asyncio.to_thread(_payload)
    # A newer revision means another tab saved after this write: it is stored.
    if payload.get("settings_revision", 0) < revision + 1:
        return _reload()
    payload["saved"] = True
    payload["can_edit_subjects"] = True
    return JSONResponse(payload)


def _poller_running() -> bool:
    try:
        from kazma_core.x_api.mentions_fire import get_mentions_task

        task = get_mentions_task()
        return task is not None and not task.done()
    except Exception:  # noqa: BLE001
        return False


def _summon_payload(result: Any) -> dict[str, Any]:
    payload = result.to_dict() if hasattr(result, "to_dict") else dict(result)
    payload["ok"] = bool(getattr(result, "ok", payload.get("ok")))
    return payload


@protected_router.post("/poll", dependencies=[Depends(_csrf)])
async def x_reply_poll() -> JSONResponse:
    """Fetch mentions from X now. Conversations Refresh is this, not a DB reread.

    Ignores the since_id cursor: a deleted mention as cursor made X report
    zero results forever, which is why a new @KazmaAI mention did not appear
    after hard-refresh.
    """
    from kazma_core.x_api.client import XApiError

    try:
        from kazma_core.tenant_context import tenant_scope
        from kazma_core.x_api.mentions_fire import poll_once, poll_remedy
        from kazma_core.x_api.stance import get_reply_config

        with tenant_scope(await asyncio.to_thread(x_tenant_id)):
            cfg = await asyncio.to_thread(get_reply_config)
            if not cfg.can_draft():
                return JSONResponse(
                    {
                        "ok": False,
                        "error": (
                            "Auto-reply is not live — enable it in Settings → X "
                            "and Save first."
                        ),
                    },
                    status_code=400,
                )
            rows = await poll_once(cfg=cfg, ignore_cursor=True)
        n = len(rows)
        acted = sum(1 for r in rows if r.get("action") not in ("skipped", None))
        if n == 0:
            msg = (
                "No mentions in X's latest window. If you just posted, wait a "
                "few seconds and poll again."
            )
        else:
            msg = f"Polled {n} mention(s): {acted} new, {n - acted} already handled or skipped."
        return JSONResponse({"ok": True, "rows": rows, "count": n, "message": msg, "checked_at": time.time()})
    except XApiError as exc:
        from kazma_core.x_api.governance import REVIEW_ACTIONS

        action = poll_remedy(exc.status)
        return JSONResponse({"ok": False, "error": REVIEW_ACTIONS[action], "action": action},
                            status_code=429 if exc.status == 429 else 502)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


@protected_router.post("/read-rest", dependencies=[Depends(_csrf)])
async def x_reply_read_rest() -> JSONResponse:
    """Read the older mentions polling left unread. Approvals wait for them."""
    from kazma_core.db.pg_helpers import store_errors
    from kazma_core.tenant_context import tenant_scope
    from kazma_core.x_api.client import XApiError
    from kazma_core.x_api.mentions_fire import read_the_rest

    try:
        with tenant_scope(await asyncio.to_thread(x_tenant_id)):
            return JSONResponse({"ok": True, "done": await read_the_rest()})
    except XApiError as exc:
        from kazma_core.errors import safe_error
        from kazma_core.x_api.mentions_fire import poll_remedy
        from kazma_ui.i18n import current_language, t

        action = poll_remedy(exc.status)
        message = t("x_studio.poll_" + action, current_language())
        return JSONResponse({"ok": False, "error": message, "action": action,
                             "ref": safe_error(exc).ref}, status_code=502)
    except store_errors() as exc:
        return _safe_error(exc)


class _LiftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summon_id: str = Field(min_length=1, max_length=300)
    #: The opt-out the person looked at: a request made since is not undone.
    seen_at: float
    why: LiftReason


def _opt_out_view(record: Any, found: dict[str, Any] | None, may_lift: bool) -> dict[str, Any] | None:
    """How the person a conversation is with stands, for its card."""
    from kazma_core.x_api.mentions_fire import written_at

    if not found:
        return None
    manual = record.summon_id.lower().startswith("manual:")
    return {**found, "person": record.target_handle if manual else record.summoner, "may_lift": may_lift,
            # When it was written: the first read finds requests months old.
            "said_at": written_at({"id": found.get("mention_id", "")}) or found["at"]}


@protected_router.post("/opt-out/lift", dependencies=[Depends(_csrf)])
def x_reply_lift_opt_out(body: _LiftBody, request: Request) -> JSONResponse:
    """Let a person be answered again, as an administrator decided. Sends and
    approves nothing: a held draft still needs its own approval."""
    from kazma_core.x_api.consent import recipient_facts
    from kazma_core.x_api.reply_store import get_reply_store

    if not _may_lift(request):
        return JSONResponse({"ok": False, "code": "session_only",
                             "error": "Only a signed-in administrator can undo an opt-out."}, status_code=403)
    store = get_reply_store()
    record = store.get(body.summon_id)
    person = recipient_facts(record).get("recipient") if record else ""
    if not person:
        return JSONResponse({"ok": False, "code": "not_found", "error": "No such conversation."}, status_code=404)
    if not store.lift_opt_out(person, seen_at=body.seen_at, actor=_actor(request), why=body.why):
        return JSONResponse({"ok": False, "code": "conflict",
                             "error": "The opt-out changed. Refresh and look at it again."}, status_code=409)
    logger.info("[x-reply] an opt-out was lifted (%s)", body.why)
    return JSONResponse({"ok": True})


class _HandoffBody(SummonIdBody):
    resolve: bool = Field(strict=True)
    note: str = Field(default="", max_length=1000)


@protected_router.post("/handoff", dependencies=[Depends(_csrf)])
def x_reply_handoff(body: _HandoffBody, request: Request) -> JSONResponse:
    from kazma_core.x_api.reply_store import get_reply_store

    changed = get_reply_store().handle_escalation(body.summon_id, token=body.approval_token,
                                                  actor=_actor(request), resolve=body.resolve, note=body.note)
    if not changed:
        return JSONResponse({"ok": False, "code": "conflict", "error": "Review the current case and owner."},
                            status_code=409)
    return JSONResponse({"ok": True})


def _review_response(result: Any) -> JSONResponse:
    """Do not report an obsolete decision as an ordinary skipped action."""
    from kazma_core.x_api.governance import REASONS

    conflict = (result.action == "skipped" or result.reason == REASONS["final_changed"]
                or result.reason.startswith(("Approval revision", "Draft revision", "Conversation revision")))
    return JSONResponse(_summon_payload(result), status_code=200 if result.ok else 409 if conflict else 400)


@protected_router.post("/approve", dependencies=[Depends(_csrf)])
async def x_reply_approve(body: _ApproveBody, request: Request) -> JSONResponse:
    from kazma_ui.x_api import own_click_denied

    denied = await asyncio.to_thread(own_click_denied)
    if denied is not None:
        return denied
    sid = (body.summon_id or "").strip()
    if not sid:
        return JSONResponse({"ok": False, "error": "summon_id required"}, status_code=400)
    try:
        from kazma_core.tenant_context import tenant_scope
        from kazma_core.x_api.reply import approve_summon

        with tenant_scope(await asyncio.to_thread(x_tenant_id)):
            result = await approve_summon(sid, approval_token=body.approval_token, edited=body.edited, post_anyway=body.post_anyway,
                                          actor=await asyncio.to_thread(_actor, request))
        return _review_response(result)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


@protected_router.post("/delete", dependencies=[Depends(_csrf)])
async def x_reply_delete(body: SummonIdBody) -> JSONResponse:
    """Delete the posted reply on X (if any) and drop the Conversations row."""
    sid = (body.summon_id or "").strip()
    if not sid:
        return JSONResponse({"ok": False, "error": "summon_id required"}, status_code=400)
    try:
        from kazma_core.tenant_context import tenant_scope
        from kazma_core.x_api.reply import forget_summon
        from kazma_ui.x_api import own_click_denied

        with tenant_scope(await asyncio.to_thread(x_tenant_id)):
            denied = await asyncio.to_thread(own_click_denied)
            result = await forget_summon(sid, approval_token=body.approval_token, allow_remote=denied is None)
            if denied is not None and result.action == "approval_required":
                return denied
        return _review_response(result)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


@protected_router.post("/deny", dependencies=[Depends(_csrf)])
async def x_reply_deny(body: _DenyBody, request: Request) -> JSONResponse:
    sid = (body.summon_id or "").strip()
    if not sid:
        return JSONResponse({"ok": False, "error": "summon_id required"}, status_code=400)
    try:
        from kazma_core.tenant_context import tenant_scope
        from kazma_core.x_api.reply import deny_summon

        with tenant_scope(await asyncio.to_thread(x_tenant_id)):
            result = await deny_summon(sid, approval_token=body.approval_token,
                                       actor=await asyncio.to_thread(_actor, request), issue=body.issue)
        return _review_response(result)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


@protected_router.post("/retry", dependencies=[Depends(_csrf)])
async def x_reply_retry(body: _RetryBody, request: Request) -> JSONResponse:
    """Re-run a skipped/failed/held summon against current config."""
    sid = (body.summon_id or "").strip()
    if not sid:
        return JSONResponse({"ok": False, "error": "summon_id required"}, status_code=400)
    try:
        from kazma_core.tenant_context import tenant_scope
        from kazma_core.x_api.reply import retry_summon

        with tenant_scope(await asyncio.to_thread(x_tenant_id)):
            if not body.approval_token:
                return JSONResponse({"ok": False, "error": "Reload this conversation."}, status_code=409)
            if body.no_danger:
                from kazma_ui.auth import require_admin

                denied = await asyncio.to_thread(require_admin, request)
                if denied is not None:
                    return denied
            result = await retry_summon(sid, actor=await asyncio.to_thread(_actor, request),
                                        approval_token=body.approval_token, no_danger=body.no_danger)
        from kazma_core.x_api.governance import REASONS

        if result.reason in (REASONS["final_changed"], "could not reopen this summon", "already handled",
                             "Review the current case."):
            return JSONResponse(_summon_payload(result), status_code=409)
        status = 200 if result.ok or result.action in ("skipped", "awaiting_approval", "posted") else 400
        # failed drafts still 200 — the operator needs the reason, not a 400
        if result.action == "failed":
            status = 200
        return JSONResponse(_summon_payload(result), status_code=status)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


def _guide_proposal() -> str:
    """Extract the public introduction only on an explicit request about this product."""
    from pathlib import Path

    guide = Path(__file__).resolve().parents[2] / "docs/docs/guide/what-is-kazma.md"
    if not guide.is_file():
        return ""
    intro = guide.read_text(encoding="utf-8").partition("**Kazma is ")[2]
    text, end, _ = intro.partition(". Every ability")
    if not end or not text.strip():
        return ""
    return "Kazma is " + " ".join(text.replace("**", "").split())[:900] + ".\nhttps://kazma.ai"


@protected_router.post("/preview", dependencies=[Depends(_csrf)])
async def x_reply_preview(body: PreviewBody, request: Request = None) -> JSONResponse:
    """Draft against pasted text. Publishes nothing, records nothing."""
    try:
        if body.trial_wording and not body.safety_only:
            return JSONResponse({"ok": False, "error": "Safety preview only."}, status_code=400)
        if body.suggest_facts:
            from kazma_ui.auth import require_admin

            if request is None or await asyncio.to_thread(require_admin, request) is not None:
                return JSONResponse({"ok": False}, status_code=403)
            if not body.subject or body.safety_only or body.danger_only or body.compare_saved:
                return JSONResponse({"ok": False}, status_code=400)
            from kazma_core.x_api.reply import _knowledge_notes

            from kazma_core.x_api.account_voice import PROFILE_QUERY, is_kazma

            card = body.subject
            if card.account_voice and is_kazma(card.target):
                proposal = await asyncio.to_thread(_guide_proposal)
                if proposal:
                    return JSONResponse({"ok": True, "suggestion": proposal})
            from kazma_core.memory.knowledge_excerpt import knowledge_excerpt

            query = card.target + " " + PROFILE_QUERY
            notes = await _knowledge_notes(query, libraries=tuple(card.libraries[:20]))
            excerpts = "\n".join(await asyncio.to_thread(
                lambda: [knowledge_excerpt(str(row["content"]), query, 320) for row in notes.sources[:3]]))
            return JSONResponse({"ok": True, "suggestion": excerpts})
        if body.safety_only:
            from kazma_ui.auth import require_admin

            if request is None:
                return JSONResponse({"ok": False}, status_code=403)
            denied = await asyncio.to_thread(require_admin, request)
            if denied is not None:
                return denied
            if body.danger_only or body.compare_saved:
                return JSONResponse({"ok": False, "error": "Choose one preview mode."}, status_code=400)
        text = (body.parent_text or "").strip()
        if not text:
            return JSONResponse(
                {"ok": False, "error": "Paste the post you want a reply to."},
                status_code=400,
            )
        from kazma_core.tenant_context import tenant_scope
        from kazma_core.x_api.reply import preview_reply

        # Settings requests carry a tenant, but provider keys are tenant-scoped
        # vault rows and this is the one endpoint that spends a model call.
        with tenant_scope(await asyncio.to_thread(x_tenant_id)):
            if body.safety_only:
                from kazma_core.x_api.verification import reply_safety

                if body.trial_wording.strip():
                    from kazma_core.x_api.verification import trial_safety

                    answers = await trial_safety(body.parent_text, body.trial_wording)
                    return JSONResponse({"ok": bool(answers), "answers": answers})
                check = await reply_safety(body.parent_text)
                return JSONResponse({"ok": True, "safety": check.to_dict()})
            override = None
            if body.subject is not None:
                from kazma_core.x_api.stance import _parse_subjects

                edited = body.subject.model_dump(by_alias=True)
                edited["id"] = edited["id"].strip() or "unsaved"
                edited["target"] = edited["target"].strip() or edited["id"]
                from kazma_core.x_api.subject_policy import normalize_cards

                _, errors = normalize_cards([edited])
                if errors:
                    return JSONResponse({"ok": False, "error": "; ".join(errors)}, status_code=400)
                parsed = _parse_subjects([edited])
                if parsed:
                    override = parsed[0]
            from dataclasses import replace

            from kazma_core.x_api.model_selection import x_model_scope
            from kazma_core.x_api.reply_style import normalize_style
            from kazma_core.x_api.stance import get_reply_config

            cfg = await asyncio.to_thread(get_reply_config)
            saved_cfg = cfg
            if body.reply_style is not None:
                try:
                    cfg = replace(cfg, reply_style=normalize_style(body.reply_style, general=True))
                except ValueError as exc:
                    return JSONResponse({"ok": False, "error": validation_error(exc)}, status_code=400)

            # Unsaved model selection is tested without activating it.
            async with x_model_scope(body.ai.model_dump(exclude_unset=True) if body.ai else None):
                result = await preview_reply(
                    danger_only=body.danger_only,
                    parent_text=text,
                    parent_handle=(body.parent_handle or "").strip().lstrip("@"),
                    subject_id=(body.subject_id or "").strip(),
                    mood=(body.mood or "").strip().lower(),
                    subject_override=override,
                    cfg=cfg,
                )
            original = None
            if body.compare_saved and not body.danger_only and result.danger in ("", "no danger"):
                async with x_model_scope():
                    original = await preview_reply(parent_text=text, _checked_text=text,
                                                   parent_handle=(body.parent_handle or "").strip().lstrip("@"),
                                                   subject_id=override.id if override and saved_cfg.subject_by_id(override.id) else "",
                                                   cfg=saved_cfg)
        payload = result.to_dict()
        payload["preview_scope"] = "card_only" if override is not None or body.subject_id else "full_policy"
        payload["publishing_eligible"] = False
        if result.draft:
            from kazma_core.x_api.capabilities import draft_char_cap
            from kazma_core.x_api.text_length import validate_text

            cap = await asyncio.to_thread(draft_char_cap)
            length = await asyncio.to_thread(validate_text, result.draft, maximum=cap)
            payload.update(weighted_chars=length.weighted, max_chars=cap)
        if original is not None:
            payload["saved_comparison"] = original.to_dict()
        payload["ok"] = result.ok
        return JSONResponse(payload)
    except Exception as exc:  # noqa: BLE001
        return _safe_error(exc)


@protected_router.post("/model-test", dependencies=[Depends(_csrf)])
async def x_reply_model_test(body: PreviewBody) -> JSONResponse:
    """Test selected X roles on a fixed opinion-only sample without any X write."""
    sample = SubjectBody(id="model_check", target="Coffee proposal", match=["coffee"],
                         side="support", mood="professional", evidence_policy="opinion_only")
    response = await x_reply_preview(PreviewBody(subject=sample,
                                                parent_text="The coffee proposal seems sensible to me.",
                                                ai=body.ai, reply_style=body.reply_style))
    if response.status_code != 200:
        return response
    import json

    payload = json.loads(response.body)
    # Pasted context intentionally has no verified X identity; compatibility
    # still requires all four content checks, never an unavailable checker.
    checks = {item["check"]: item["verdict"] for item in payload.get("checks", [])}
    compatible = payload.get("ok") is True and all(checks.get(name) == "pass" for name in ("target", "stance", "evidence", "safety"))
    payload.update(compatible=compatible, ok=compatible, publishing_eligible=False)
    if not compatible:
        payload["reason"] = "X model sample did not pass all content checks. Inspect the check reasons; compatibility remains unconfirmed."
    return JSONResponse(payload)


@router.get("/qualification")
def x_qualification_status() -> JSONResponse:
    from kazma_core.x_api.qualification import qualification_status

    shown = _payload()
    # Whether a reply can go out by itself now: the page never says "on" while one is held.
    return JSONResponse({"ok": True, **qualification_status(), "automatic": shown["readiness"]["automatic"],
                         "readiness": shown["readiness"], "reply_holds": shown["reply_holds"],
                         "capacity": shown["capacity"], "subjects": shown["subjects"],
                         "post_length": shown["post_length"], "settings_revision": shown["settings_revision"]})


@protected_router.put("/qualification", dependencies=[Depends(_csrf)])
def x_qualification_install(body: _QualificationBody) -> JSONResponse:
    from kazma_core.x_api.qualification import install_report

    try:
        metrics = install_report(body.report)
    except ValueError as exc:  # the qualification check's own refusals
        return JSONResponse({"ok": False, "error": validation_error(exc)}, status_code=400)
    except (TypeError, KeyError):
        # A report missing a field or holding the wrong type: Python's words
        # name the field, not what to fix.
        logger.warning("[x_reply_api] qualification report has the wrong shape", exc_info=True)
        return JSONResponse({"ok": False, "error": "The report is not in the shape a qualification report has."},
                            status_code=400)
    return JSONResponse({"ok": True, "metrics": metrics})


@protected_router.put("/owner-override", dependencies=[Depends(_csrf)])
def x_reply_owner_override(body: _OwnerOverrideBody, request: Request) -> JSONResponse:
    """Turn the owner's override of the release qualification on or off.

    The admin's alone (``auth.require_admin``), refused before anything is
    written. On needs ``confirm: true`` and the version of the words the
    switch's dialog showed: replies then post with no human review of a
    release evaluation, while each reply's own checks, the caps, the
    publishing controls and Pause all X writes still apply
    (``x_api.owner_override``). Off needs neither."""
    from kazma_core.errors import refusal_message
    from kazma_core.tenant_context import tenant_scope
    from kazma_core.x_api.governance import unreadable_errors
    from kazma_core.x_api.owner_override import ACKNOWLEDGEMENT_VERSION, UNRESTRICTED_VERSION, OverrideRefused, set_override
    from kazma_ui.auth import require_admin

    refused = require_admin(request)
    if refused is not None:
        return refused
    if body.enabled and (body.confirm is not True or body.acknowledgement != ACKNOWLEDGEMENT_VERSION
                         or (body.unrestricted and body.unrestricted_version != UNRESTRICTED_VERSION)):
        return JSONResponse({"ok": False, "code": "confirm_required",
                             "error": "Read and confirm the override's warning on the X settings page first."},
                            status_code=400)
    actor = _actor(request)
    try:
        with tenant_scope(x_tenant_id()):
            set_override(enabled=body.enabled, actor=actor, unrestricted=body.unrestricted,
                         clear_filters_at=body.clear_filters_at)
    except OverrideRefused as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": refusal_message(exc)}, status_code=409)
    except unreadable_errors() as exc:  # the settings store could not be written: nothing changed
        return _safe_error(exc)
    logger.info("[x-reply] the X owner override was turned %s by %s", "on" if body.enabled else "off", actor)
    try:
        # The hold as the page shows it, decided again with the override as it is now.
        payload = _payload()
    except unreadable_errors():  # written; only the answer's details could not be read
        logger.warning("[x_reply_api] the override was saved; its new hold could not be read", exc_info=True)
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": True, **{field: payload[field] for field in (
        "readiness", "limited_values", "limit_ranges", "capacity", "saved_filters", "settings_revision", "reply_holds", "owner_override", "auto_owner_override", "auto_qualification_hold", "auto_qualification_hold_code",
        "live_reason", "live_reason_code", "live_reason_values")}})
