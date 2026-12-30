"""Daily OSV notices. Keep evidence per advisory and decide once per package."""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Callable
from importlib import metadata
from typing import Any

from packaging.utils import canonicalize_name

from kazma_core.security import dependency_scanner as scanner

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
_KEEP_OPEN = 500
_SUMMARY_CHARS = 160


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
    state = _read_state()
    found = state.get("open")
    if not isinstance(found, list):
        return []
    out = []
    for row in found:
        if isinstance(row, dict) and _still_open(item := dict(row)):
            item.setdefault("first_seen", item.get("at") or state.get("checked_at"))
            out.append(item)
    return notices(out) if out else []


def _requires(dist: Any, package: str) -> bool:
    """Whether *dist* requires *package* as installed (a requirement behind
    an extra, or a marker this machine does not meet, does not count)."""
    from packaging.markers import UndefinedComparison, UndefinedEnvironmentName
    from packaging.requirements import InvalidRequirement, Requirement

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


@functools.lru_cache(maxsize=128)
def _brought_by(package: str) -> tuple[bool, tuple[str, ...]]:
    """What brings *package* into this install, from the installed
    dependency graph: whether one of Kazma's own packages requires it
    directly, and the other installed packages that require it (sorted).
    Cached: what is installed changes only with an update and a restart."""

    wanted = canonicalize_name(package)
    direct, parents = False, set()
    for dist in metadata.distributions():
        name = str(dist.metadata["Name"] or "")
        if not name or canonicalize_name(name) == wanted or not _requires(dist, wanted):
            continue
        if canonicalize_name(name).startswith("kazma"):
            direct = True
        else:
            parents.add(name)
    return direct, tuple(sorted(parents, key=str.lower))


def _still_open(item: dict[str, Any]) -> bool:
    """Whether the installed version still has this advisory: a package no
    longer installed, one past the fixed version, or one a review covers now,
    has not. With no fixed release, or a version that cannot be compared, it
    stays open."""
    from packaging.version import InvalidVersion, Version

    from kazma_core.security.dependency_scanner import Vulnerability, review_of

    package = str(item.get("package") or "")
    try:
        installed = metadata.version(package)
        Version(installed or "")
    except metadata.PackageNotFoundError:
        return False
    except (ValueError, OSError, TypeError):
        item["version"] = ""
        return True
    scanned = item.get("version")
    item["version"] = installed.split("+", 1)[0]
    if item["version"] == item.get("safe"):
        return False
    if review_of(Vulnerability(package, installed, str(item.get("id") or ""))) is not None:
        return False
    fixed = item.get("fixed")
    if not fixed or item["version"] in (scanned, item.get("checked_pin")):
        return True
    try:
        return Version(installed) < Version(str(fixed))
    except InvalidVersion:
        return True


def notices(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from kazma_core.install_requirements import declared_packages

    pins = scanner.locked_versions()
    try:
        groups = {k: set(map(canonicalize_name, names)) for k, names in declared_packages().items()}
    except (OSError, ValueError, TypeError, metadata.PackageNotFoundError):
        logger.warning("[advisories] could not read optional packages")
        groups = {}
    by_package: dict[str, list] = {}
    for item in items:
        by_package.setdefault(canonicalize_name(item["package"]), []).append(item)
    result = []
    for package, rows in by_package.items():
        direct, parents = _brought_by(package)
        names = {package, *map(canonicalize_name, parents)}
        required, pending = direct, names - {package}
        while pending and pins is not None and not (required or pins.keys() & names):
            required, via = _brought_by(pending.pop())
            pending.update(set(map(canonicalize_name, via)) - names)
            names.update(pending)
        owners = [k for k, deps in groups.items() if k != "all" and deps & names]
        version = rows[0].get("version")
        pin = (pins or {}).get(package)
        fixed = [r["fixed"] for r in rows if r.get("fixed")]
        safe = pin and pin != version and all(
            r.get("safe") == pin if r.get("checked_pin") else r.get("fixed") == pin for r in rows)
        case = "update" if safe else "wait" if len(fixed) == len(rows) else "no_fix"
        if not version:
            logger.warning("[advisories] cannot read installed version")
        risk = "direct" if direct else "through" if parents else "direct" if any(package in g for g in groups.values()) else "unknown"
        if pins is None or not version or not groups:
            case, risk = "no_fix" if case == "no_fix" else "wait", "unknown"
        elif not (required or owners or pins.keys() & names):
            case, risk = "unused", "low"
        result.append(dict(package=package, version=version or "?", case=case, risk=risk,
                           direct=direct, brought_by=list(parents), extra=owners[0] if owners and "base" not in owners else "",
                           fixed=max(fixed, key=scanner._version_key, default=""),
                           id=", ".join(str(r.get("id", "")) for r in rows),
                           first_seen=min((r["first_seen"] for r in rows if r.get("first_seen")), default=None),
                           fix_released_at=max((r.get("fix_released_at", 0) for r in rows), default=0)))
    return result


def _audit() -> Any:
    from kazma_core.eventloop import run_coroutine_sync
    from kazma_core.security.dependency_scanner import audit_installed

    return run_coroutine_sync(audit_installed(), name="kazma-advisory-audit")


def advisory_sweep(*, now: float | None = None, audit: Callable[[], Any] | None = None) -> str:
    """The maintenance sweep's check. Returns what it did: ``not_due``,
    ``osv_unavailable``, ``quiet`` (nothing new) failed or ``told`` (an alert went out)."""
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

    told = set(state.get("told") or ())
    current = {_key(o["package"], o["id"]): o for o in report_items(report, state, now)}
    told.difference_update(k for k, o in current.items() if o.get("fix_released_at") == now)
    pending = {current[k]["package"] for k in current.keys() - told}
    state.update(checked_at=now, open=list(current.values())[:_KEEP_OPEN], told=sorted(told.intersection(current)))
    return _notify(state, current, pending)


def report_items(report: scanner.DependencyReport, state=None, now=None) -> list[dict[str, Any]]:
    from kazma_core.db.pg_helpers import store_errors

    if state is None:
        try:
            state = _read_state()
        except store_errors():
            logger.warning("[advisories] previous check unavailable")
            state = {}
    told = set(state.get("told") or ())
    before = {_key(str(o.get("package")), str(o.get("id"))): o
              for o in state.get("open") or () if isinstance(o, dict)}
    open_now: list[dict[str, Any]] = []
    unfixed = {v.package for v in report.open_vulnerabilities if not v.fixed_version}
    for vuln in report.open_vulnerabilities:
        key = _key(vuln.package, vuln.vuln_id)
        item = {
            "package": vuln.package, "version": vuln.version, "id": vuln.vuln_id,
            "fixed": vuln.fixed_version, "summary": (vuln.summary or "")[:_SUMMARY_CHARS],
            "checked_pin": vuln.checked_pin, "safe": vuln.safe,
        }
        prior = before.get(key) or {}
        item["first_seen"] = prior.get("first_seen") or prior.get("at") or (prior and state.get("checked_at")) or now or time.time()
        released = vuln.fixed_version and key in told and now and vuln.package not in unfixed and any(
            o.get("package") == vuln.package and not o.get("fixed") for o in before.values())
        if released or prior.get("fix_released_at"):
            item["fix_released_at"] = now if released else prior["fix_released_at"]
        open_now.append(item)
    return open_now


def _notify(state, current, pending):
    if not pending:
        _write_state(state)
        return "quiet"
    from kazma_core.observability.ops_alerts import _has_any_sink, alert
    from kazma_ui.advisory_words import advisory_words, first_five
    from kazma_ui.i18n import install_language, t

    lang = install_language()
    parts = notices([o for o in current.values() if o["package"] in pending])
    detail = "\n\n".join(first_five([advisory_words(a, lang)["text"] for a in parts], lang))
    receipts, ready = [], threading.Event()

    def received(result):
        receipts.append(result)
        ready.set()

    queued = alert("security.advisories_new", t("packages.advisory.title", lang), detail,
                   severity="warn", cooldown_s=0.0, max_detail=3500, on_delivery=received)
    if queued and (not ready.wait(60) or False not in receipts or not _has_any_sink()):
        state["told"] = sorted(current)
    else:
        logger.warning("[advisories] notification failed, retrying at next check")
        _write_state(state)
        return "failed"
    _write_state(state)
    return "told"
