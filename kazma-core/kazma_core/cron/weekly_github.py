"""A single complete GitHub comparison, carried only by the recurring job that requested it."""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date

from kazma_core.cron.timing import looks_recurring
from kazma_core.safety.github_follow import LISTED_LOGIN_RE


@dataclass
class Weekly:
    space: str
    day: str
    prior: str
    snapshot: str = ""
    body: str = ""


_current: ContextVar[Weekly | None] = ContextVar("weekly_github", default=None)


@contextmanager
def weekly_check(job, day):
    """Only an explicitly booked, repeating read task. No additional tool permissions."""
    check = None
    if (job.prompt.strip().partition("\n")[0].strip() == "[github-weekly]"
            and job.kind == "task" and job.capabilities == "read" and looks_recurring(job.timing)):
        check = Weekly(job.tenant_id, day.isoformat(), job.github_snapshot)
    token = _current.set(check)
    try:
        yield check
    finally:
        _current.reset(token)


def _previous(check, login):
    if not check.prior:
        return None
    try:
        row = json.loads(check.prior)
        if row["space"] != check.space or row["login"].casefold() != login.casefold():
            return None
        date.fromisoformat(row["day"])
        for key in ("followers", "following", "not_following_back", "not_followed_back"):
            if not isinstance(row[key], list) or not all(LISTED_LOGIN_RE.fullmatch(n) for n in row[key]):
                return None
        return row
    except (AttributeError, KeyError, ValueError, TypeError):
        return None


def record(login, followers, following, result, *, named=False):
    """Save only the first complete read of the linked account."""
    check = _current.get()
    if check is None or check.snapshot:
        return
    if named:
        check.body = _word("named")
        return
    if not result["complete"]:
        return
    now = dict(login=login, space=check.space, day=check.day, followers=followers, following=following,
               not_following_back=result["not_following_back"], not_followed_back=result["not_followed_back"])
    prior = _previous(check, login)
    changes = {}
    if prior:
        old = {n.casefold(): n for n in prior["followers"]}
        new = {n.casefold(): n for n in followers}
        changes = {"since": prior["day"], "left": [old[k] for k in sorted(old.keys() - new.keys())],
                   "new_followers": [new[k] for k in sorted(new.keys() - old.keys())]}
    result["weekly"] = changes or {"baseline": True}
    check.body = report(now, prior, changes)
    check.snapshot = json.dumps(now, separators=(",", ":"))


def _word(key, **values):
    from kazma_ui.i18n import install_language, t

    return t("weekly_github." + key, install_language(), **values)


def incomplete():
    return _word("incomplete")


def _links(names, previous):
    known = {n.casefold() for n in previous} if previous is not None else None
    def fresh(n):
        return known is not None and n.casefold() not in known

    ordered = sorted(names, key=lambda n: (not fresh(n), n.casefold()))
    links = [("🆕" if fresh(n) else "") + f"[{n}](https://github.com/{n})" for n in ordered]
    return "\n".join(" · ".join(links[i:i + 4]) for i in range(0, len(links), 4))


def report(now, prior, changes):
    """The scheduler delivers the checked names directly, regardless of the model's prose."""
    left = changes.get("left", [])
    status = _word("baseline")
    if prior is not None:
        status = _word("loss", n=len(left)) if left else _word("quiet")
    lines = [f"🐙 **{_word('week', day=now['day'])}**", f"**{status}**"]
    if left:
        lines += ["", f"👉 **{_word('left', day=prior['day'])}**", _links(left, [])]
    lines += ["", "📊 **" + _word("numbers") + "**"]
    for key in ("followers", "following"):
        count = len(now[key])
        change = f" ({count - len(prior[key]):+d})" if prior else ""
        lines.append(f"• {_word(key)} · {count}{change}")
    if changes.get("new_followers"):
        lines += ["", "**" + _word("new") + "**", _links(changes["new_followers"], [])]
    for key, sign in (("not_following_back", "↩️"), ("not_followed_back", "👋")):
        if now[key]:
            lines += ["", f"{sign} **{_word(key)} · {len(now[key])}**",
                      _links(now[key], prior[key] if prior else None)]
    if now["not_followed_back"] or now["not_following_back"]:
        lines += ["", _word("ask")]
        if now["not_followed_back"]:
            lines.append(_word("follow"))
        if now["not_following_back"]:
            lines.append(_word("unfollow"))
    return "\n".join(lines)
