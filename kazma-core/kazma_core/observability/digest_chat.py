"""Daily report for chat apps. Plain diagnostic output remains available separately."""
from __future__ import annotations

import time
from collections import Counter
from datetime import datetime

from kazma_core.observability import daily_digest as d
from kazma_core.observability.alert_catalog import entry_for
from kazma_ui.i18n import install_language, t
from kazma_ui.i18n.catalog.alerts import DIGEST_TERMS


class Digest(str):
    """Only a report built here may request heading formatting."""


def parts(text):
    page = ""
    for line in text.split("\n"):
        if page and len(page) + len(line) >= 850:
            yield Digest(page)
            page = ""
        while len(line) > 850:
            yield Digest(line[:850])
            line = line[850:]
        page += ("\n" if page else "") + line
    if page:
        yield Digest(page)


def draw(platform, text):
    from kazma_gateway.adapters.discord_send import escape_markup
    from kazma_gateway.adapters.slack_send import escape_markup as slack_escape
    from kazma_gateway.telegram_format import tg_escape

    escape, bold = {"telegram": (tg_escape, "<b>{}</b>"), "slack": (slack_escape, "*{}*"),
                    "discord": (escape_markup, "**{}**")}[platform]
    return "\n".join(bold.format(escape(line[2:-2])) if line.startswith("**") and line.endswith("**")
                     else escape(line) for line in text.split("\n"))


def _words(lang):
    def word(key, **values):
        return t("digest." + key, lang, **values)
    return word


def actions(lang, data, others):
    w = _words(lang)
    from kazma_ui.advisory_words import first_five

    notices = []
    counted = Counter()
    for row in {r["id"]: r for r in data["problems"]}.values():
        label = row["title"]
        if row["source"] == "advisory":
            notices.append(Digest(row["detail"]))
            continue
        elif row["source"] == "requirements":
            label = w("pending") + " · " + label
        elif row["source"] == "acquisition" and row.get("reason") == "partial":
            label = ""
        counted[label] += 1
    items = [w("check", n=n) if not title else title + (f" × {n}" if n > 1 else "")
             for title, n in counted.items()]
    items.extend(first_five(notices, lang))
    items.extend(w("unread", name=name) for name in data["unreadable"])
    if others:
        items.append(w("others") + " · " + d._split(others))
    return items


def _memory(since, w, todo):
    from kazma_core.memory.quality_watch import open_incidents
    from kazma_core.memory.recall_records import signals

    for incident in open_incidents():
        entry = entry_for(incident["key"])
        title = _title(entry) if entry else incident["name"]
        day = datetime.fromtimestamp(incident["since"], d._operator_zone()[0])
        todo.append(f"{title} · {day:%Y-%m-%d %H:%M}")
    s = signals(since=since)
    if not s.get("available"):
        todo.append(w("unread", name=w("memory")))
        return []
    if not any(s[k] for k in ("turns", "deep_passes_ok", "deep_passes_failed")):
        return []
    details = [f"{w('searches')} · {s['turns']}"]
    if s["judged"]:
        details.append(w("usage", used=s["used"], judged=s["judged"]))
    if any(s[k] for k in ("failed", "degraded", "deep_passes_failed", "corrected", "empty")):
        details.extend([w("stats", **s), w("deep", **s)])
    if s["failed"] or s["deep_passes_failed"] or s["degraded"]:
        todo.append(w("memory_check"))
    return details


def _online(w, term, todo):
    from kazma_core.observability import outside_watch as watch

    try:
        pairing = watch._read_pairing()
        if not pairing:
            return "", []
        summary = watch._observer_summary(pairing, fresh=True)
    except (OSError, ValueError, RuntimeError):
        summary = {}
    if not summary.get("ok"):
        todo.append(w("unread", name=w("web")))
        return "", []
    pct = summary.get("up_7d_pct")
    incidents = [i for i in summary.get("incidents_7d") or [] if isinstance(i, dict)]
    lines = [f"{w('breaks')} · {len(incidents)}"] if incidents else []
    for i in incidents:
        cause = str(i.get("cause"))
        duration = watch._minutes(i, time.time())
        lines.append(f"{term(watch._CAUSE_WORDS.get(cause, cause))} · {duration} {w('minutes')}"
                     + ("" if i.get("ended_at") else " · " + w("ongoing")))
    return (f"{pct} %" if isinstance(pct, (int, float)) else w("unknown")), lines


def _title(entry):
    return entry.title_ar if install_language() == "ar" else entry.title


def _alerts(alerts, rows, w, todo):
    notices = []
    titles = {r["title"] for r in rows}
    sources = {r["source"] for r in rows}
    for key, tally in alerts.items():
        entry = entry_for(key)
        title = _title(entry) if entry else d._alert_label(key, tally["titles"])
        if title in titles or (key == "security.advisories_new" and "advisory" in sources) or (
                key == "install.requirements_unmet" and "requirements" in sources):
            continue
        held = tally["held"]
        extra = f" · {w('held')} {held}" if held else ""
        attention = tally["attention"] and key not in {"acquisition.done", "acquisition.completed"}
        (todo if attention else notices).append(f"{title} · {tally['sent'] + held}{extra}")
    return notices


def render(hours, since, labels, completed, people, app, approvals, note, pauses, reloads,
           recovered, problems, alerts, unasked):
    lang = install_language()
    w = _words(lang)
    def term(name):
        return DIGEST_TERMS.get(name, name) if lang == "ar" else name

    data = d._open_data(lang, include_hidden=True)
    rows = data["problems"] = [r for r in data["problems"] if r["source"] in {"advisory", "requirements"}
                               or not (r.get("acknowledged") or r.get("snoozed_until"))]
    todo = actions(lang, data, d._others_problems(labels))
    todo.extend(f"{term(k)} · {n}" for k, n in problems.items())
    memory = _memory(since, w, todo)
    pct, breaks = _online(w, term, todo)
    notices = _alerts(alerts, rows, w, todo)
    if "could not" in note:
        todo.append(w("unread", name=w("approvals")))
    urgent = any(r["severity"] == "critical" for r in rows) or bool(
        problems.keys() & {"failed starts", "crash loops", "guard alerts that failed to send"})
    now = datetime.now(d._operator_zone()[0])
    date = f"{w('weekdays').split()[now.weekday()]} {now.day} {w('months').split()[now.month - 1]}"
    status = w("today" if urgent else "soon", n=len(todo)) if todo else w("ok")
    result = [f"**📅 {term('Kazma')} · {date}**", f"**{status}**"]
    def block(title, lines, numbered=False):
        if lines:
            result.extend(["", f"**{title}**"])
            for i, line in enumerate(lines, 1):
                result.append((f"{i}. " if numbered else "• ") + (line if isinstance(line, Digest) else " ".join(line.split())))

    block(w("you"), todo, True)
    total = f"{w('answers')} · {sum(completed.values())}"
    activity = [total + (" · " + " · ".join(f"{k.title()} {v}" for k, v in completed.most_common()) if completed else "")]
    if people:
        activity.append(d._split(people))
    if approvals:
        activity.append(w("approvals") + " · " + " · ".join(
            f"{term(d._outcome_word(k))} {v}" for k, v in approvals.items()))
    if "switched off" in note:
        activity.append(w("disabled"))
    if app.get("scheduled messages delivered"):
        activity.append(f"{w('sent')} · {app['scheduled messages delivered']}")
    plan = [f"{w(k)} · {v}" for k, v in (("reload", reloads), ("forgot", app.get("memory forgets"))) if v]
    if pauses:
        plan.append(w("pauses", n=len(pauses), s=round(max(p or 0 for p in pauses)), lost=pauses.count(None)))
    if not (todo or plan or unasked or breaks or recovered or notices or len(activity) > 1
            or len(memory) > 2 or (pct and pct not in ("100 %", "100.0 %"))):
        result.append(" · ".join(filter(None, [total, w("good") if memory else "", w("web") + " " + pct if pct else ""])))
        return Digest("\n".join(result))
    block(w("day") if hours == 24 else w("window", n=hours), activity)
    block(w("memory"), memory)
    if pct:
        block(w("web"), [pct, *breaks])
    block(w("planned"), plan)
    if unasked:
        block(w("unasked"), d._unasked_lines(unasked, *d._operator_zone(), d._others_chats(unasked), labels))
    block(w("recoveries"), [f"{term(k)} · {v}" for k, v in recovered.items()])
    block(w("notice"), notices)
    return Digest("\n".join(result))
