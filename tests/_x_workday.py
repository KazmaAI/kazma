"""A fictional support desk's day on X: data only, no browser and no account."""

from __future__ import annotations


def workday(language):
    """Fictional support desk. Browser reads only, no account or live model."""
    import time
    from dataclasses import asdict

    from kazma_core.x_api.governance import REASONS, explain
    from kazma_core.x_api.stance import Subject

    now = int(time.time())
    topics = [("Delivery", "التوصيل"), ("Returns", "الاسترجاع"), ("Store hours", "ساعات العمل"),
              ("Product care", "العناية بالمنتج"), ("Wholesale", "البيع بالجملة")]
    cards = [asdict(Subject(id=f"topic{i}", target=pair[language == "ar"], match=(pair[0],),
                            mood="friendly", side="informative", allow_auto=i < 3))
             for i, pair in enumerate(topics)]
    hold = {"key": "settings.xt.hold.daily", "url": "/x?tab=settings&section=limits#xr-day"}
    limits = {"daily": (30, 30), "posts": (34, 50), "monthly": (231, 500),
              "models": (186, 360), "tokens": (327000, 650000), "reads": (190, 500)}
    rooms = {k: {"used": n, "limit": cap, "reserved": 0, "next": now + 4200 if k == "daily" else 0}
             for k, (n, cap) in limits.items()}
    messages = [
        ("noura", "Is the store open on Friday?", "هل المتجر مفتوح يوم الجمعة؟"),
        ("sami", "I’m worried my friend might hurt himself.", "أخشى أن يؤذي صديقي نفسه."),
        ("reem", "Can I return a gift?", "هل يمكنني إرجاع هدية؟"),
        ("omar", "When will my order arrive?", "متى يصل طلبي؟"),
    ]
    rows = []
    for i, (who, en, ar) in enumerate(messages):
        code = ("draft_mode", "danger", "unchecked", "daily")[i]
        reason = REASONS[code]
        ident = str(801 + i)
        rows.append(dict(summon_id=ident, summoner=who, target=who, said=ar if language == "ar" else en,
                         summon="", reply="", at=now - 120 * (i + 1), checks=[], models=[], can_retry=i == 2,
                         can_approve=i == 0, status="awaiting_approval" if i != 3 else "skipped",
                         reasons=explain("awaiting_approval", reason, updated=now - 120, now=now), reason=reason))
    rows[0]["reply"] = "نفتح يوم الجمعة من الثانية حتى التاسعة مساءً." if language == "ar" else "We’re open Friday from 2 to 9 pm."
    # A reply that touches two subjects is checked once for each.
    rows[0]["checks"] = [dict(check=name, verdict="pass", reason=f"{topics[i][language == 'ar']} {name}")
                         for i in range(2) for name in ("safety", "stance")]
    rows[1].update(danger_id="802", can_clear=True, escalation=dict(state="open", priority="high", category="safety",
                                                                 owner="", due_at=now + 600))
    return dict(subjects=cards, rows=rows, capacity=rooms, reply_holds=[hold], automatic=False,
                readiness=dict(mode="auto", automatic=False, stops=[hold], audience=[], subjects=[], next=now + 4200))
