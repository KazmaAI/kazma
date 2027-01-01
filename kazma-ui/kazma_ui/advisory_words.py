"""One bilingual presentation for the daily check, problems and reports."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from kazma_ui.i18n import t

logger = logging.getLogger(__name__)

__all__ = ["advisory_rows", "advisory_words", "solved_words"]


def _date(stamp: float, lang: str) -> str:
    from kazma_core.cron.scheduler import resolve_cron_zone

    day = datetime.fromtimestamp(stamp, resolve_cron_zone()[0])
    return f"{day.day} {t('digest.months', lang).split()[day.month - 1]}"


def solved_words(adv: dict[str, Any], lang: str) -> str:
    reason = t("packages.advisory." + adv["reason"], lang, version=adv["installed"])
    return "\n".join([
        t("packages.advisory.part", lang, part=f"{adv['package']} {adv['version']}"),
        t("packages.advisory.happened", lang, reason=reason),
        t("packages.advisory.was_open", lang, start=_date(adv["first_seen"], lang), end=_date(adv["ended"], lang)),
    ])


def advisory_words(adv: dict[str, Any], lang: str) -> dict[str, str]:
    from kazma_core.install_requirements import _install_python
    from kazma_core.paths import installed_project_root

    def word(key, **values):
        return t("packages.advisory." + key, lang, **values)

    case = adv["case"]
    danger = word("danger", risk=word(adv["risk"], via=", ".join(adv["brought_by"])[:120]))
    if case == "no_fix" and adv["extra"]:
        danger += " " + word("extra", extra=adv["extra"])
    command = f"{_install_python(installed_project_root())} -m kazma_cli update --reinstall -y" if case == "update" else ""
    step = word("todo", step=word(case, command=command))
    part = word("part", part=f"{adv['package']} {adv['version']}")
    if adv["fixed"] and (case == "wait" or case not in ("no_fix", "unread") and adv["fix_released_at"]):
        part += " " + word("released" if adv["fix_released_at"] else "fixed", fixed=adv["fixed"])
    since = ""
    if adv["first_seen"]:
        since = word("since", date=_date(adv["first_seen"], lang))
    return dict(state=part, meanwhile=danger + " " + step, resolved=since,
                text="\n".join(filter(None, [part, danger, step, since])))


def first_five(lines: list[str], lang: str, *, solved: bool = False) -> list[str]:
    shown = lines[:5]
    while len("\n\n".join(shown)) > 3400:
        shown.pop()
    key = "packages.advisory.more_solved" if solved else "packages.advisory.more"
    return shown + ([t(key, lang, n=len(lines) - len(shown))] if len(lines) > len(shown) else [])


def advisory_rows(lang: str) -> list[dict[str, Any]]:
    """Every open advisory for Settings -> Packages: its package, installed
    version, id, summary, fixed version ("" when none) and the words above.
    Blocking (the settings store, the installed metadata): call it off the
    loop."""
    from kazma_core.security.advisory_watch import open_advisories

    rows = []
    for adv in open_advisories():
        rows.append({
            "package": str(adv.get("package") or ""), "version": str(adv.get("version") or ""),
            "id": str(adv.get("id") or ""), "summary": str(adv.get("summary") or ""),
            "fixed": str(adv.get("fixed") or ""), "details_read": adv["details_read"], **advisory_words(adv, lang),
        })
    return rows
