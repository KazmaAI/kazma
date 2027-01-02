"""A settings restore with a yes to every setting that waits for one: for tests about what a restore writes."""
from __future__ import annotations

from kazma_core import settings_restore as sr
from kazma_core.settings_restore import BACKUP_MARKER as BACKUP_MARKER, backup_text as backup_text


def restore(text, store, *, dry_run=False, expect=None, **kw):
    first = sr.restore(text, store, dry_run=dry_run, expect=expect, **kw)
    plan, waiting = first["plan"], [one["key"] for one in first["plan"].get("waiting", [])]
    plan["changed"] = sorted(plan["changed"] + waiting)
    if waiting and not dry_run:
        first["restored"] += sr.restore(text, store, yes=waiting, expect=plan["waiting_digest"], **kw)["restored"]
    return first
