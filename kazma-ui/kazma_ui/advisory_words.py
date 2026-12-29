"""One bilingual presentation for the daily check, problems and reports."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from kazma_ui.i18n import t

logger = logging.getLogger(__name__)

__all__ = ["advisory_rows", "advisory_words"]


def advisory_words(adv: dict[str, Any], lang: str) -> dict[str, str]:
    from kazma_core.cron.scheduler import resolve_cron_zone
    from kazma_core.install_requirements import _install_python
    from kazma_core.paths import installed_project_root

    def word(key, **values):
        return t("packages.advisory." + key, lang, **values)

    case = adv["case"]
    parents = ", ".join(adv["brought_by"])[:120]
    risk = "low" if case == "unused" else "through" if parents else "direct" if adv["used"] else "unknown"
    danger = word("danger", risk=word(risk, via=parents))
    if case == "no_fix" and adv["extra"]:
        danger += " " + word("extra", extra=adv["extra"])
    command = f"{_install_python(installed_project_root())} -m kazma_cli update --reinstall -y" if case == "update" else ""
    step = word("todo", step=word(case, command=command))
    part = word("part", part=f"{adv['package']} {adv['version']}")
    if case == "wait" and adv["fixed"] and not adv["fix_released_at"]:
        part += " " + word("fixed", fixed=adv["fixed"])
    if adv["fix_released_at"] and adv["fixed"]:
        part += " " + word("released", fixed=adv["fixed"])
    since = ""
    if adv["first_seen"]:
        day = datetime.fromtimestamp(adv["first_seen"], resolve_cron_zone()[0])
        since = word("since", date=f"{day.day} {t('digest.months', lang).split()[day.month - 1]}")
    return dict(state=part, meanwhile=danger + " " + step, resolved=since,
                text="\n".join(filter(None, [part, danger, step, since])))


def first_five(lines: list[str], lang: str) -> list[str]:
    shown = lines[:5]
    while len("\n\n".join(shown)) > 3400:
        shown.pop()
    if len(lines) > len(shown):
        shown.append(t("packages.advisory.more", lang, n=len(lines) - len(shown)))
    return shown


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
            "fixed": str(adv.get("fixed") or ""), **advisory_words(adv, lang),
        })
    return rows
