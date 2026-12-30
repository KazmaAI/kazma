"""A dependency problem reaches the owner, and stays in front of them until fixed.

The functional audit of 2026-11 (roadmap themes 11 and 12, after FA-258):
the boot check spoke only at a start, only once a commit had raised a floor,
and its 12-hour cooldown let it drop out of sight; an advisory published
against an installed package said nothing at all. The owner, using Kazma
daily, never saw a notice.

- Theme 11: :func:`advisory_watch.advisory_sweep`, a daily maintenance sweep,
  asks OSV about every installed version and tells each new advisory once,
  in one alert per check, with what fixes it. Reviewed advisories stay
  quiet; OSV not answering raises nothing and is asked again in an hour.
- Theme 12: the boot check keeps its result, and every daily digest names
  each unmet requirement and open advisory, with the command, until a later
  check clears it.

Recorded OSV answers stand in for the network. The boot check alone (an
advisory no floor covers) and the digest without its package lines are the
negative controls.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock
import pytest

from kazma_core import install_requirements
from kazma_core.observability import daily_digest, ops_alerts
from kazma_core.security import advisory_watch
from kazma_core.security.dependency_scanner import (
    REVIEWED_ADVISORIES,
    DependencyQueryError,
    DependencyReport,
    Vulnerability,
)

DAY = 24 * 3600.0
T0 = 1_800_000_000.0


def _report(*vulns: Vulnerability) -> DependencyReport:
    return DependencyReport(total=100, vulnerabilities=list(vulns))


PYJWT = Vulnerability("pyjwt", "2.10.0", "GHSA-test-jwt1-0001", "token forgery", "2.12.0")
LXML = Vulnerability("lxml", "5.1.0", "GHSA-test-lxml-0002", "entity expansion", "5.3.1")
NO_FIX = Vulnerability("somepkg", "1.0.0", "GHSA-test-none-0003", "no fix yet", None)


@pytest.fixture
def alerts(monkeypatch):
    from kazma_core.config_store import get_config_store

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(ops_alerts, "alert", lambda key, title, detail="", **_kw: sent.append((key, detail)) or _kw.get("on_delivery", bool)(True) or True)
    monkeypatch.setattr(install_requirements, "unmet_requirements", lambda *_a, **_k: [])
    # These advisories are made up (pkg0..., fixed versions this environment
    # is past): every stored one counts as still installed. Closing one once
    # the installed version is past its fix is tests/test_advisories_close_when_fixed.py.
    monkeypatch.setattr(advisory_watch, "_still_open", lambda item: True)
    monkeypatch.setattr(advisory_watch, "_brought_by", lambda p: (True, ()))
    store = get_config_store()
    for key in (advisory_watch.ADVISORIES_KEY, install_requirements.REQUIREMENTS_KEY):
        store.delete(key)
    yield sent
    for key in (advisory_watch.ADVISORIES_KEY, install_requirements.REQUIREMENTS_KEY):
        store.delete(key)


# ── theme 11: the daily advisory check ───────────────────────────────────


def test_a_new_advisory_is_told_once_with_its_fix(alerts):
    assert advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(PYJWT)) == "told"
    assert len(alerts) == 1
    key, detail = alerts[0]
    assert key == "security.advisories_new"
    assert "pyjwt 2.10.0" in detail and "install the next" in detail and "GHSA" not in detail
    # The next day, the same advisory: quiet.
    assert advisory_watch.advisory_sweep(now=T0 + DAY + 1, audit=lambda: _report(PYJWT)) == "quiet"
    assert len(alerts) == 1


def test_one_alert_per_check_names_only_what_is_new(alerts):
    advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(PYJWT))
    assert advisory_watch.advisory_sweep(now=T0 + DAY + 1, audit=lambda: _report(PYJWT, LXML, NO_FIX)) == "told"
    assert len(alerts) == 2
    detail = alerts[1][1]
    assert "lxml 5.1.0" in detail and "somepkg 1.0.0" in detail and "pyjwt" not in detail
    assert "No fixed version released yet" in detail


def test_the_check_runs_once_a_day(alerts):
    advisory_watch.advisory_sweep(now=T0, audit=lambda: _report())
    called = []
    assert advisory_watch.advisory_sweep(now=T0 + 3600, audit=lambda: called.append(1)) == "not_due"
    assert called == []


PART = Vulnerability("sample-part", "11.2", "A")
SOLVED = "security.advisories_solved"
DEC23 = 1_798_027_200.0


def _day(day, *items, **installed):
    """One check: OSV was asked about *installed* (``other_part="2"``) and the affected *items*."""
    asked = {name.replace("_", "-"): version for name, version in installed.items()} | {v.package: v.version for v in items}
    return advisory_watch.advisory_sweep(now=DEC23 + day * DAY, audit=lambda: DependencyReport(100, list(items), asked))


def test_solved_once_per_package_then_reopens(alerts):
    assert _day(0, PART, Vulnerability(PART.package, PART.version, "B")) == "told"
    assert _day(1, PART) == "quiet"
    assert _day(6, sample_part="11.3") == "told"
    assert _day(7, sample_part="11.3") == "quiet"
    assert len(alerts) == 2
    key, detail = alerts[1]
    assert key == SOLVED and detail.count("Part: sample-part 11.2") == 1
    assert "What happened: Kazma now has version 11.3, which is repaired." in detail
    assert "Was open: 23 December to 29 December" in detail
    assert _day(8, PART) == "told"
    assert alerts[-1][0] == "security.advisories_new" and "Open since: 31 December" in alerts[-1][1]


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_solved_words_and_routes(alerts, monkeypatch, lang):
    from kazma_core.observability import recent_alerts
    from kazma_ui import i18n

    monkeypatch.setattr(i18n, "install_language", lambda: lang)
    parts = [Vulnerability(f"part{i}", "1", str(i)) for i in range(7)]
    assert _day(0, *parts) == "told"
    monkeypatch.setitem(REVIEWED_ADVISORIES, "2", advisory_watch.scanner.ReviewedAdvisory("part2", "", ""))
    sent = []

    def record(key, title, detail, **kw):
        sent.append((key, title, detail, kw["severity"]))
        kw["on_delivery"](True)
        return True

    monkeypatch.setattr(ops_alerts, "alert", record)
    assert _day(6, parts[2], part0="2", part3="1", part4="1", part5="1", part6="1") == "told"  # part1 is gone
    [(key, title, text, severity)] = sent
    entry = recent_alerts._item("ops", key, "", DEC23)
    assert key == SOLVED and severity == entry["severity"] == "success"
    assert ops_alerts._is_notice(key, severity)
    assert title == entry["title_ar" if lang == "ar" else "title"]
    assert [p.package for p in parts if p.package in text] == [f"part{i}" for i in range(5)]
    if lang == "en":
        assert title == "Security notice solved" and "and 2 more" in text
        assert "Kazma now has version 2" in text and "no longer installed" in text
        assert text.count("The notice no longer applies to your version.") == 3
    else:
        assert "كاظمه" in text and "أُصلحت فيه المشكلة: 2." in text and "لم يعد هذا الجزء مثبّتًا" in text
        assert text.count("لم يعد التنبيه ينطبق على إصدارك.") == 3
        assert "من 23 ديسمبر إلى 29 ديسمبر" in text and "و2" in text


@pytest.mark.parametrize("told", [None, "sample-part:A", {"sample-part:A": True}, [[]], [], ["sample-part:A"]])
def test_old_receipts(alerts, told):
    state = dict(open=[dict(package=PART.package, version=PART.version, id="A", at=DEC23)])
    if told is not None:
        state["told"] = told
    advisory_watch._write_state(state)
    assert _day(1, sample_part="11.2") == ("told" if told == ["sample-part:A"] else "quiet")
    assert len(alerts) == int(told == ["sample-part:A"])


@pytest.mark.parametrize("bad", [DependencyReport(0), DependencyQueryError("down")])
def test_incomplete_check_solves_nothing(alerts, bad):
    def audit():
        if isinstance(bad, Exception):
            raise bad
        return bad

    assert _day(0, PART) == "told"
    assert advisory_watch.advisory_sweep(now=DEC23 + DAY, audit=audit) == "osv_unavailable"
    assert len(alerts) == 1
    assert _day(2, sample_part="11.3") == "told" and alerts[-1][0] == SOLVED


@pytest.mark.parametrize("unreadable", ["", None, OSError("locked"), KeyError("Version"), "11.2"])
def test_a_version_that_cannot_be_read_waits_and_hides_nothing(alerts, monkeypatch, unreadable):
    """One package the check could not read ("11.2": only for a moment, it is readable again a little
    later) holds back neither a new notice nor another package's message."""
    def version(name):
        if isinstance(unreadable, Exception):
            raise unreadable
        return unreadable

    monkeypatch.setattr(advisory_watch.metadata, "version", version)
    assert _day(0, PART, Vulnerability("other-part", "1", "B")) == "told"
    assert _day(1, Vulnerability("new-part", "not a version", "C"), other_part="2") == "told"
    assert [k for k, _ in alerts[1:]] == ["security.advisories_new", SOLVED]
    assert "new-part" in alerts[1][1] and "other-part" in alerts[2][1] and PART.package not in alerts[2][1]
    assert _day(2, Vulnerability("new-part", "not a version", "C"), sample_part="11.3") == "told"
    assert PART.package in alerts[-1][1]


@pytest.mark.parametrize("installed", ["11.1", "a build of my own", "11.2"])
def test_only_a_newer_version_is_called_repaired(alerts, installed):
    assert _day(0, PART) == "told" and _day(1, sample_part=installed) == "told"
    assert "The notice no longer applies to your version." in alerts[-1][1]


def test_a_newer_version_with_a_reviewed_notice_is_not_called_repaired(alerts, monkeypatch):
    monkeypatch.setitem(REVIEWED_ADVISORIES, "R", advisory_watch.scanner.ReviewedAdvisory(PART.package, "", ""))
    assert _day(0, PART) == "told" and _day(1, Vulnerability(PART.package, "11.3", "R")) == "told"
    assert "The notice no longer applies to your version." in alerts[-1][1]


def test_the_report_says_what_was_asked_about(monkeypatch):
    from kazma_core.security import dependency_scanner

    monkeypatch.setattr(dependency_scanner, "_post_batch", AsyncMock(return_value=[{}]))
    report = asyncio.run(dependency_scanner._audit_packages([("Sample.Part", "11.3")], client=AsyncMock()))
    assert report.asked == {"sample-part": "11.3"}


def test_more_notices_than_are_shown_are_told_once(alerts, monkeypatch):
    monkeypatch.setattr(advisory_watch, "_KEEP_OPEN", 2)
    many = [Vulnerability(f"part{i}", "1", "A") for i in range(4)]
    assert _day(0, *many) == "told" and _day(1, *many) == "quiet"


@pytest.mark.parametrize("kept", ["broken", {"sample-part": None}, {"sample-part": {}}])
def test_a_broken_record_of_receipts_does_not_stop_the_check(alerts, kept):
    advisory_watch._write_state(dict(confirmed=kept))
    assert _day(1, PART) == "told" and _day(2, PART) == "quiet"


@pytest.mark.parametrize("refused", [SOLVED, "security.advisories_new"])
def test_independent_receipts_and_retry(alerts, monkeypatch, refused):
    import json

    monkeypatch.setattr(ops_alerts, "_has_any_sink", lambda: True)
    assert _day(0, PART) == "told"
    other = Vulnerability("another-part", "1", "B")

    def send(key, title, detail, **kw):
        alerts.append((key, detail))
        kw["on_delivery"](key != refused)
        return True

    with monkeypatch.context() as patch:
        patch.setattr(ops_alerts, "alert", send)
        assert _day(1, other, sample_part="11.3") == "failed"
    assert {k for k, _ in alerts[1:]} == {SOLVED, "security.advisories_new"}
    advisory_watch._write_state(json.loads(json.dumps(advisory_watch._read_state())))
    assert _day(2, other, sample_part="11.3") == "told"
    assert len(alerts) == 4 and alerts[-1][0] == refused
    assert alerts[-1][1] == dict(alerts[1:3])[refused]
    assert _day(3, other, sample_part="11.3") == "quiet"


@pytest.mark.parametrize("received,sink", [(False, True), (False, False), (None, True)])
def test_no_unconfirmed_solutions(alerts, monkeypatch, received, sink):
    monkeypatch.setattr(ops_alerts, "_has_any_sink", lambda: sink)
    with monkeypatch.context() as patch:
        patch.setattr(ops_alerts, "alert", lambda *a, **kw: kw["on_delivery"](received) or True)
        _day(0, PART)
    assert _day(1, sample_part="11.3") == "quiet" and not alerts


@pytest.mark.parametrize("sink", [True, False])
def test_pending_solution_stops_on_reopening_or_no_sink(alerts, monkeypatch, sink):
    assert _day(0, PART) == "told"
    with monkeypatch.context() as patch:
        patch.setattr(ops_alerts, "_has_any_sink", lambda: sink)
        patch.setattr(ops_alerts, "alert", lambda *a, **kw: kw["on_delivery"](False) or True)
        assert _day(1, sample_part="11.2") == ("failed" if sink else "told")
    if sink:
        assert _day(2, PART) == "told" and alerts[-1][0] == "security.advisories_new"
        assert _day(3, PART) == "quiet"
    else:
        assert _day(2, sample_part="11.2") == "quiet"


def test_solved_after_a_version_that_was_still_affected(alerts):
    assert _day(0, PART) == "told"
    assert _day(1, Vulnerability(PART.package, "11.3", "A")) == "quiet"
    assert _day(2, sample_part="11.3") == "told"
    assert "The notice no longer applies to your version." in alerts[-1][1]


def test_osv_down_raises_nothing_and_is_asked_again_in_an_hour(alerts):
    def down():
        raise DependencyQueryError("OSV could not be asked: timed out")

    assert advisory_watch.advisory_sweep(now=T0, audit=down) == "osv_unavailable"
    assert alerts == []
    assert advisory_watch.advisory_sweep(now=T0 + 600, audit=lambda: _report(PYJWT)) == "not_due"
    assert advisory_watch.advisory_sweep(now=T0 + 3601, audit=lambda: _report(PYJWT)) == "told"


def test_a_reviewed_advisory_stays_quiet(alerts):
    vuln_id, review = next(iter(REVIEWED_ADVISORIES.items()))
    reviewed = Vulnerability(review.package, "1.0.0", vuln_id, "reviewed", None)
    assert advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(reviewed)) == "quiet"
    assert alerts == [] and advisory_watch.open_advisories() == []


def test_the_fix_names_the_update_only_when_the_pin_repairs_it(alerts, monkeypatch):
    monkeypatch.setattr(advisory_watch.scanner, "locked_versions", lambda: {"pyjwt": "2.10.0", "lxml": "5.3.1"})
    covered = install_requirements.UnmetRequirement("pyjwt", ">=2.12.0", "2.10.0", ("base",))
    monkeypatch.setattr(install_requirements, "unmet_requirements", lambda *_a, **_k: [covered])
    advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(PYJWT, LXML))
    detail = alerts[0][1]
    pyjwt_part, lxml_part = detail.split("\n\n")
    assert "install the next" in pyjwt_part and "kazma_cli update" not in pyjwt_part
    assert "kazma_cli update --reinstall" in lxml_part and "uv pip install" not in detail


def test_negative_control_the_boot_check_alone_says_nothing(alerts):
    """An advisory no floor covers yet: the boot check finds nothing unmet,
    alerts nothing -- the gap the daily check closes."""
    assert install_requirements.report_unmet_requirements() == []
    assert alerts == []


def test_the_check_is_a_maintenance_sweep():
    from kazma_core.memory import worker_bootstrap as wb

    assert ("dependency advisories", wb._dependency_advisories) in wb._MAINTENANCE_SWEEPS


# ── theme 12: the digest keeps them in front of the owner ────────────────


def _unmet(monkeypatch, *found: install_requirements.UnmetRequirement) -> None:
    monkeypatch.setattr(install_requirements, "unmet_requirements", lambda *_a, **_k: list(found))


def test_an_unmet_requirement_is_in_every_digest_until_cleared(alerts, monkeypatch):
    _unmet(monkeypatch, install_requirements.UnmetRequirement("fastapi", ">=0.162.0", "0.143.3", ("base",)))
    install_requirements.report_unmet_requirements()
    for _ in range(2):  # every digest, not only the first
        text = daily_digest.build_digest(24)
        attention = text.split("Needs attention:", 1)[1]
        assert "fastapi" in attention and "kazma_cli update" in attention
    _unmet(monkeypatch)  # the next boot finds none
    install_requirements.report_unmet_requirements()
    assert "fastapi" not in daily_digest.build_digest(24)


def test_open_advisories_are_in_the_digest(alerts):
    advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(PYJWT, LXML))
    attention = daily_digest.build_digest(24).split("Needs attention:", 1)[1]
    assert "2 dependency advisories still open" in attention
    assert "pyjwt 2.10.0" in attention and "lxml 5.1.0" in attention and attention.count("What to do") == 2
    # Fixed (the next check finds none): gone from the digest.
    advisory_watch.advisory_sweep(now=T0 + DAY + 1, audit=lambda: _report())
    assert "pyjwt" not in daily_digest.build_digest(24)


def test_many_advisories_are_counted_past_ten(alerts):
    many = [Vulnerability(f"pkg{i}", "1.0", f"GHSA-test-many-{i:04d}", "", "2.0") for i in range(13)]
    advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(*many))
    assert "and 8 more" in daily_digest.build_digest(24)


def test_negative_control_the_old_digest_named_none(alerts, monkeypatch):
    _unmet(monkeypatch, install_requirements.UnmetRequirement("fastapi", ">=0.162.0", "0.143.3", ("base",)))
    install_requirements.report_unmet_requirements()
    # The old digest had neither line: no package lines, and no open-problems
    # line (resilience plan G2), which lists the same unmet requirement.
    monkeypatch.setattr(daily_digest, "_package_lines", lambda: [])
    monkeypatch.setattr(daily_digest, "_open_problems_line", lambda *labels: None)
    assert "fastapi" not in daily_digest.build_digest(24)


def test_an_unreadable_check_is_said_never_taken_for_none(alerts, monkeypatch):
    import sqlite3

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(install_requirements, "last_requirements_check", locked)
    monkeypatch.setattr(advisory_watch, "open_advisories", locked)
    attention = daily_digest.build_digest(24).split("Needs attention:", 1)[1]
    assert "requirements check could not be read" in attention
    assert "advisory check could not be read" in attention


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_old_command_and_unreadable_version(monkeypatch, lang, caplog):
    from kazma_ui.advisory_words import advisory_rows

    monkeypatch.setattr(advisory_watch.metadata, "version", lambda p: "1")
    item = dict(package="leftover", version="1", fixed="2", id="A", fix='uv pip install "leftover>=2"')
    monkeypatch.setattr(advisory_watch, "_read_state", lambda: {"open": [item]})
    monkeypatch.setattr(advisory_watch, "_brought_by", lambda p: (False, ()))
    assert "uv pip install" not in str(advisory_watch.open_advisories())
    assert ("Nothing to do" if lang == "en" else "لا شيء عليك") in str(advisory_rows(lang))
    monkeypatch.setattr(advisory_watch.metadata, "version", lambda p: "")
    assert ("install the next" if lang == "en" else "ثبّت أول") in str(advisory_rows(lang))
    assert "installed version" in caplog.text


def test_failed_send_is_not_told(alerts, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(ops_alerts, "alert", lambda *a, **kw: False)
        assert advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(PYJWT)) != "told"
    assert advisory_watch.advisory_sweep(now=T0 + DAY, audit=lambda: _report(PYJWT)) == "told"
    assert len(alerts) == 1 and advisory_watch.open_advisories()[0]["first_seen"] == T0


@pytest.mark.parametrize("sink,expected", [(True, ["failed", "failed"]), (False, ["told", "quiet"])])
async def test_delivery(monkeypatch, sink, expected):
    for name, value in dict(_server_loop=asyncio.get_running_loop(), _has_any_sink=lambda: sink,
                            _deliver=AsyncMock(return_value=False), ops_alerts_enabled=lambda: True).items():
        monkeypatch.setattr(ops_alerts, name, value)
    assert [await asyncio.to_thread(advisory_watch.advisory_sweep, now=t, audit=lambda: _report(PYJWT))
            for t in (T0, T0 + DAY)] == expected


def test_five_complete_notices(alerts, monkeypatch):
    monkeypatch.setattr(advisory_watch, "_brought_by", lambda p: (False, ("parent",)))
    many = [Vulnerability(f"pkg{i}", "1", "A" * 800) for i in range(60)]
    advisory_watch.advisory_sweep(now=T0, audit=lambda: _report(*many))
    assert len(alerts[0][1]) <= 3500 and alerts[0][1].count("What to do") == 5 and "and 55 more" in alerts[0][1]
    assert len(advisory_watch.open_advisories()) == 60
    many.append(Vulnerability("pkg0", "1", "B"))
    assert advisory_watch.advisory_sweep(now=T0 + DAY, audit=lambda: _report(*many)) == "told"
    many[-1] = Vulnerability("pkg0", "1", "B", fixed_version="99")
    assert advisory_watch.advisory_sweep(now=T0 + 2 * DAY, audit=lambda: _report(*many)) == "quiet" and len(alerts) == 2
    many[55:] = [Vulnerability("pkg55", "1", "A", fixed_version="2"), Vulnerability("pkg55", "1", "C")]
    assert advisory_watch.advisory_sweep(now=T0 + 3 * DAY, audit=lambda: _report(*many)) == "told"
    assert advisory_watch.advisory_sweep(now=T0 + 4 * DAY, audit=lambda: _report(*many[:-1])) == "told"
