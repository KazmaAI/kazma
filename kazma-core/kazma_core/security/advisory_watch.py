"""A dependency advisory reaches the owner the day it is published.

The functional audit of 2026-11 (roadmap theme 11, after FA-258): the boot
check (:func:`kazma_core.install_requirements.report_unmet_requirements`)
speaks only at a start, and only once a commit has raised a floor. An
advisory published against a package this install runs said nothing until
someone ran the security report by hand; the owner, using Kazma daily, never
saw a notice.

:func:`advisory_sweep` is a maintenance sweep (``worker_bootstrap``): once a
day it asks OSV about every installed version (the security report's own
:func:`~kazma_core.security.dependency_scanner.audit_installed`), and an
advisory it has not told before -- reviewed ones
(``REVIEWED_ADVISORIES``) never -- is told in ONE ops alert per check.
The notice names the part, its danger and one step, never a hand install.
One alert per check, never one per
advisory: the first check on an install can find a dozen, and a channel
that sends a dozen messages at once is a channel the owner mutes (§33).

The advisories still open are kept (:data:`ADVISORIES_KEY`) so the daily
digest names them until they are gone (theme 12). OSV not answering raises
nothing and is asked again in an hour; a check that found nothing new is
quiet.

An advisory no release fixes yet says so (live, 12 Dec 2026: four orjson
advisories with ``last_affected`` and no ``fixed`` event told the owner to
"see the version that fixes it"): "no fixed version released yet", the
installed version, and what Kazma does meanwhile -- the packages that bring
it in, read from the installed dependency graph (:func:`_brought_by`), and
that this check names the release the day it is out. That day the check
tells it in the same one alert ("a fixed version is released"), and the
advisory carries ``fix_released_at``; the bump itself is a ``uv.lock``
change.
"""

from __future__ import annotations

import functools
import logging
import re
import time
from collections.abc import Callable
from importlib import metadata
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["ADVISORIES_KEY", "advisory_sweep", "open_advisories"]

#: What the last check found: when it ran, the advisories still open (for
#: the digest) and the ones already told (so each is told once).
ADVISORIES_KEY = "system.security.advisories"
#: A successful check is good for a day.
_CHECK_EVERY_S = 24 * 3600.0
#: OSV not answering is asked again after this long, not every pass.
_RETRY_AFTER_S = 3600.0
#: Bounds on what is kept: every open advisory a sane install could have.
_KEEP_OPEN = 50
_SUMMARY_CHARS = 160
#: Extra-only requirement for a package, or None when it could not be judged.
_HIDDEN: dict[str, bool | None] = {}
_ADVISORY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_RATINGS = {"low": "low", "medium": "medium", "moderate": "medium", "high": "high", "critical": "critical"}


def _key(package: str, vuln_id: str) -> str:
    return f"{package}:{vuln_id}"


def _read_state() -> dict[str, Any]:
    from kazma_core.config_store import get_config_store

    raw = get_config_store().get(ADVISORIES_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


def _write_state(state: dict[str, Any]) -> None:
    from kazma_core.config_store import get_config_store

    get_config_store().set(ADVISORIES_KEY, state, category="security")


def open_advisories() -> list[dict[str, Any]]:
    """The advisories the last check found open (newest check) that the
    installed versions still have, for the digest and Open problems.
    Raises what the settings store raises: the digest says it could not read.

    The check runs once a day; an update in between installs the fix. Read
    as stored, the advisories stayed on the Dashboard for up to a day under
    "It closes when the installed version is past the fix" (the drill VM,
    2026-11-07, after `kazma update`). Each is held against the version
    installed now (:func:`_still_open`).

    Each also says what brings its package in (``direct``, ``brought_by``:
    :func:`_brought_by`), and one no release fixes is worded now
    (:func:`_no_fix_words`): a list stored before said only "no fixed release
    yet"."""
    state = _read_state()
    found = state.get("open")
    if not isinstance(found, list):
        return []
    out = []
    for item in found:
        if not isinstance(item, dict) or not _still_open(item):
            continue
        item = dict(item)
        direct, parents = _brought_by(str(item.get("package") or ""))
        item["direct"], item["brought_by"] = direct, list(parents)
        if not item.get("fixed"):
            item["fix"] = _no_fix_words(str(item.get("package") or ""), str(item.get("version") or ""))
        out.append(item)
    return out


def _requires(dist: Any, package: str) -> bool:
    """Whether *dist* requires *package* as installed (a requirement behind
    an extra, or a marker this machine does not meet, does not count)."""
    from packaging.markers import UndefinedComparison, UndefinedEnvironmentName
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name

    for line in dist.requires or ():
        try:
            req = Requirement(line)
        except InvalidRequirement:
            continue
        if canonicalize_name(req.name) != package:
            continue
        try:
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                return True
        except (UndefinedComparison, UndefinedEnvironmentName):
            # A marker this machine cannot judge: it may bring it in.
            logger.debug("[advisories] a marker of %s could not be judged", dist.metadata["Name"])
            return True
    return False


def _extra_only(dist: Any, package: str) -> bool | None:
    """An extra of *dist* names *package*. None when a line cannot be judged."""
    from packaging.markers import UndefinedComparison, UndefinedEnvironmentName
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name

    found = False
    for line in dist.requires or ():
        try:
            req = Requirement(line)
        except InvalidRequirement:
            if package in str(line).lower().replace("_", "-"):
                return None
            continue
        if canonicalize_name(req.name) != package or req.marker is None:
            continue
        try:
            if req.marker.evaluate({"extra": ""}):
                continue
        except (UndefinedComparison, UndefinedEnvironmentName):
            return None
        if "extra" in str(req.marker):
            found = True
    return found


@functools.lru_cache(maxsize=128)
def _brought_by(package: str) -> tuple[bool, tuple[str, ...]]:
    """What brings *package* into this install, from the installed
    dependency graph: whether one of Kazma's own packages requires it
    directly, and the other installed packages that require it (sorted).
    An extra-only requirement is noted in :data:`_HIDDEN`.
    Cached: what is installed changes only with an update and a restart."""
    from packaging.utils import canonicalize_name

    wanted = canonicalize_name(package)
    direct, parents = False, set()
    hidden: bool | None = False
    try:
        dists = list(metadata.distributions())
    except (OSError, ValueError):
        _HIDDEN[wanted] = None
        return False, ()
    for dist in dists:
        name = str(dist.metadata["Name"] or "")
        if not name or canonicalize_name(name) == wanted:
            continue
        if _requires(dist, wanted):
            if canonicalize_name(name).startswith("kazma"):
                direct = True
            else:
                parents.add(name)
            continue
        extra = _extra_only(dist, wanted)
        if extra is None:
            hidden = None
        elif extra and hidden is False:
            hidden = True
    _HIDDEN[wanted] = hidden
    return direct, tuple(sorted(parents, key=str.lower))


def _no_fix_words(package: str, version: str) -> str:
    """An advisory no release fixes, in the owner's words: that, the
    installed version, and what Kazma does meanwhile."""
    direct, parents = _brought_by(package)
    if direct:
        meanwhile = f"Kazma uses {package} directly"
    elif parents:
        meanwhile = f"Kazma's own code does not use {package}; it comes in only through {', '.join(parents)}"
    else:
        meanwhile = f"{package} is installed"
    return (f"no fixed version released yet (installed {version or '?'}). Meanwhile: {meanwhile}; "
            f"the daily check names the release that fixes it the day it is out")


def _still_open(item: dict[str, Any]) -> bool:
    """Whether the installed version still has this advisory: a package no
    longer installed, one past the fixed version, or one a review covers now,
    has not. With no fixed release, or a version that cannot be compared, it
    stays open."""
    from importlib import metadata

    from packaging.version import InvalidVersion, Version

    from kazma_core.security.dependency_scanner import Vulnerability, review_of

    package = str(item.get("package") or "")
    try:
        installed = metadata.version(package)
    except (metadata.PackageNotFoundError, ValueError):
        return False
    if review_of(Vulnerability(package, installed, str(item.get("id") or ""))) is not None:
        return False
    fixed = item.get("fixed")
    if not fixed:
        return True
    try:
        return Version(installed) < Version(str(fixed))
    except InvalidVersion:
        return True


def _switched_extras() -> set[str] | None:
    """Extras the owner switched on, or None when that list was not kept."""
    from kazma_core.config_store import get_config_store

    raw = get_config_store().get("system.installed_extras")
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(raw, list):
        return None
    return {str(item).strip().lower() for item in raw if str(item).strip()}


def _declared_use(package: str) -> bool | None:
    """True when base or a switched-on extra declares *package*. None if unreadable."""
    from packaging.utils import canonicalize_name

    from kazma_core.install_requirements import declared_packages

    try:
        groups = declared_packages()
    except (OSError, ValueError):
        return None
    wanted = canonicalize_name(package)
    extras: list[str] = []
    for group, names in groups.items():
        if wanted not in {canonicalize_name(name) for name in names}:
            continue
        if group == "base":
            return True
        extras.append(str(group).lower())
    if not extras:
        return False
    switched = _switched_extras()
    if switched is None:
        return None
    return any(group in switched for group in extras)


def _left_over(package: str) -> bool:
    """True only when both readers know nothing asks. Unknown is not left over."""
    from packaging.utils import canonicalize_name

    direct, parents = _brought_by(package)
    if direct or parents:
        return False
    if _HIDDEN.get(canonicalize_name(package)) is not False:
        return False
    return _declared_use(package) is False


def _choose(package: str, fixed: str | None, unmet: set[str]) -> str:
    from packaging.utils import canonicalize_name

    if _left_over(package):
        return "nothing"
    if not fixed:
        return "none"
    if canonicalize_name(package) in unmet:
        return "update"
    return "wait"


def _data(value: object, limit: int = 80) -> str:
    """A name from outside, short, with no control character and no address."""
    text = _CONTROL.sub("", str(value or "")).replace("https://", "").replace("http://", "")
    text = " ".join(text.split())
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")[:limit]


def _notice_url(vuln_id: str) -> str:
    """The notice's own address, or "" when the id is not one."""
    if not _ADVISORY_ID.fullmatch(vuln_id or ""):
        return ""
    if vuln_id.startswith("GHSA-"):
        return f"https://github.com/advisories/{vuln_id}"
    return f"https://osv.dev/vulnerability/{vuln_id}"


def _title(lang: str) -> str:
    from kazma_core.observability.alert_catalog import entry_for

    entry = entry_for("security.advisories_new")
    return entry.title_ar if lang == "ar" else entry.title


def _plain_no_fix(lang: str, package: str, version: str) -> str:
    """No repair yet, in the words the packages page already uses."""
    from kazma_ui.i18n import t

    direct, parents = _brought_by(package)
    name = _data(package)
    state = t("packages.advisory.no_fix", lang, version=_data(version or "?"))
    if direct:
        meanwhile = t("packages.advisory.meanwhile_direct", lang, package=name)
    elif parents:
        shown = ", ".join(_data(parent) for parent in parents)
        meanwhile = t("packages.advisory.meanwhile_through", lang, package=name, parents=shown)
    else:
        meanwhile = t("packages.advisory.meanwhile_watch", lang)
    return f"{state} {meanwhile}"


def _step_text(lang: str, step: str, package: str, version: str) -> str:
    from kazma_ui.i18n import t

    if step == "none":
        return _plain_no_fix(lang, package, version)
    return t(f"advisories.step.{step}", lang)


def _danger(lang: str, step: str, rating: object) -> str:
    from kazma_ui.i18n import t

    if step == "nothing":
        return t("advisories.danger.leftover", lang)
    word = _RATINGS.get(str(rating or "").strip().lower(), "unknown")
    return t(f"advisories.danger.{word}", lang)


def _block(lang: str, package: str, version: str, vuln_id: str, step: str, rating: object) -> str:
    from kazma_ui.i18n import t

    part = _data(f"{package} {version}".strip())
    if lang == "ar" and part:
        part = "\u200e" + part
    lines = [
        t("advisories.part", lang, part=part),
        t("advisories.danger", lang, danger=_danger(lang, step, rating)),
        t("advisories.do", lang, step=_step_text(lang, step, package, version)),
    ]
    url = _notice_url(vuln_id)
    if url:
        lines.append(url)
    return "\n".join(lines)


def _audit() -> Any:
    from kazma_core.eventloop import run_coroutine_sync
    from kazma_core.security.dependency_scanner import audit_installed

    return run_coroutine_sync(audit_installed(), name="kazma-advisory-audit")


def advisory_sweep(*, now: float | None = None, audit: Callable[[], Any] | None = None) -> str:
    """The maintenance sweep's check. Returns what it did: ``not_due``,
    ``osv_unavailable``, ``quiet`` (nothing new) or ``told`` (an alert went out)."""
    from kazma_core.security.dependency_scanner import DependencyQueryError

    now = time.time() if now is None else now
    state = _read_state()
    if now - float(state.get("checked_at") or 0) < _CHECK_EVERY_S:
        return "not_due"
    if now - float(state.get("attempted_at") or 0) < _RETRY_AFTER_S:
        return "not_due"
    state["attempted_at"] = now
    try:
        report = (audit or _audit)()
    except DependencyQueryError as exc:
        _write_state(state)
        logger.info("[advisories] OSV could not be asked (%s); asked again in an hour", exc)
        return "osv_unavailable"

    from packaging.utils import canonicalize_name

    from kazma_core.install_requirements import unmet_requirements
    from kazma_core.paths import installed_project_root
    from kazma_ui.i18n import install_language, t

    lang = install_language()
    unmet = {canonicalize_name(u.name) for u in unmet_requirements(installed_project_root())}
    told = set(state.get("told") or ())
    before = {_key(str(o.get("package")), str(o.get("id"))): o
              for o in state.get("open") or () if isinstance(o, dict)}
    open_now: list[dict[str, Any]] = []
    blocks: list[str] = []
    for vuln in report.open_vulnerabilities:
        key = _key(vuln.package, vuln.vuln_id)
        if any(_key(item["package"], item["id"]) == key for item in open_now):
            continue
        step = _choose(vuln.package, vuln.fixed_version, unmet)
        prior = before.get(key) or {}
        released = bool(vuln.fixed_version) and key in told and key in before and not prior.get("fixed")
        item = {
            "package": vuln.package, "version": vuln.version, "id": vuln.vuln_id,
            "fixed": vuln.fixed_version, "summary": (vuln.summary or "")[:_SUMMARY_CHARS],
            "fix": _step_text("en", step, vuln.package, vuln.version),
        }
        if released or prior.get("fix_released_at"):
            item["fix_released_at"] = now if released else prior["fix_released_at"]
        open_now.append(item)
        if key not in told or released:
            block = _block(lang, vuln.package, vuln.version, vuln.vuln_id, step, getattr(vuln, "severity", ""))
            if released:
                block += "\n" + t("advisories.released", lang, version=_data(vuln.fixed_version))
            blocks.append(block)
    state.update({
        "checked_at": now,
        "open": open_now[:_KEEP_OPEN],
        # Told = what is open now: an advisory that goes away and comes back
        # (a downgrade) is told again.
        "told": sorted({_key(o["package"], o["id"]) for o in open_now}),
    })
    if not blocks:
        _write_state(state)
        return "quiet"
    from kazma_core.observability.ops_alerts import alert  # never raises

    detail = "\n\n".join(blocks[:_KEEP_OPEN])
    alert("security.advisories_new", _title(lang), detail, severity="warn", cooldown_s=0.0, max_detail=3500)
    logger.warning("[advisories] told %d notice(s)", len(blocks))
    # Told only once the alert was handed on: a crash before it tells again.
    _write_state(state)
    return "told"
