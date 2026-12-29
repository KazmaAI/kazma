"""One step on a security notice, in the installation's language."""

from __future__ import annotations

import pytest

from kazma_core import install_requirements
from kazma_core.observability.alert_card import format_operator_card
from kazma_core.security import advisory_watch
from kazma_core.security.dependency_scanner import DependencyReport, Vulnerability

PIP = "uv pip install"
NOTICE = "https://github.com/advisories/GHSA-wcm1-atch-0001"
T0 = 1_800_000_000.0


class _Dist:
    def __init__(self, name: str, requires: list[str]) -> None:
        self.metadata = {"Name": name}
        self.requires = requires


def _vuln(package="wcmatch", version="11.2", fixed="12.0", severity="", vuln_id="GHSA-wcm1-atch-0001"):
    vuln = Vulnerability(package, version, vuln_id, "", fixed)
    object.__setattr__(vuln, "severity", severity)
    return vuln


def _clear() -> None:
    clear = getattr(advisory_watch._brought_by, "cache_clear", None)
    if clear is not None:
        clear()
    hidden = getattr(advisory_watch, "_HIDDEN", None)
    if isinstance(hidden, dict):
        hidden.clear()


@pytest.fixture
def sent(monkeypatch):
    from kazma_core.config_store import get_config_store
    from kazma_core.observability import ops_alerts
    from kazma_ui.i18n import set_install_language

    found: list = []
    monkeypatch.setattr(ops_alerts, "alert", lambda key, title, detail="", **kw: found.append((key, title, detail)) or True)
    monkeypatch.setattr(install_requirements, "unmet_requirements", lambda *_a, **_k: [])
    monkeypatch.setattr(install_requirements, "declared_packages", lambda *_a, **_k: {"base": []})
    monkeypatch.setattr(advisory_watch.metadata, "distributions", lambda: [])
    _clear()
    set_install_language("en")
    store = get_config_store()
    store.delete(advisory_watch.ADVISORIES_KEY)
    store.set("system.installed_extras", [], category="system")
    yield found
    store.delete(advisory_watch.ADVISORIES_KEY)
    store.delete("system.installed_extras")
    _clear()
    set_install_language("en")


def _rows(monkeypatch, *rows: tuple[str, list[str]]) -> None:
    monkeypatch.setattr(
        advisory_watch.metadata, "distributions", lambda: [_Dist(name, reqs) for name, reqs in rows])
    _clear()


def _tell(sent, *vulns, now=T0):
    from kazma_core.config_store import get_config_store

    get_config_store().delete(advisory_watch.ADVISORIES_KEY)
    _clear()
    report = DependencyReport(total=1, vulnerabilities=list(vulns))
    advisory_watch.advisory_sweep(now=now, audit=lambda: report)
    return sent[-1]


def test_a_leftover_part_says_nothing_now(sent):
    _key, title, detail = _tell(sent, _vuln())
    card = format_operator_card("ops", "warn", title, detail)
    assert "🟡 [Ops] Security notice for a part of Kazma" in card
    assert "Part: wcmatch 11.2" in card
    assert "Danger for you: low, your Kazma doesn't use it" in card
    assert "What to do: Nothing now." in card
    assert PIP not in card and NOTICE in card


def test_an_extra_or_a_marker_is_not_leftover(sent, monkeypatch):
    planted = [
        ("extra", [("holder", ['wcmatch>=1; extra == "web"'])]),
        ("marker", [("holder", ['wcmatch>=1; python_version >= "3"'])]),
    ]
    for name, rows in planted:
        sent.clear()
        _rows(monkeypatch, *rows)
        detail = _tell(sent, _vuln())[2]
        assert "doesn't use it" not in detail and "Nothing now" not in detail, name
        assert "Wait for the next Kazma version, don't change it by hand" in detail, name
        assert PIP not in detail, name


def test_a_declared_extra_is_not_leftover(sent, monkeypatch):
    from kazma_core.config_store import get_config_store

    monkeypatch.setattr(install_requirements, "declared_packages", lambda *_a, **_k: {"web": ["wcmatch"]})
    store = get_config_store()
    store.set("system.installed_extras", ["web"], category="system")
    detail = _tell(sent, _vuln())[2]
    assert "doesn't use it" not in detail and "Nothing now" not in detail
    store.delete("system.installed_extras")
    detail = _tell(sent, _vuln(), now=T0 + 90_000)[2]
    assert "doesn't use it" not in detail


def test_a_missing_rating_is_not_called_harmless(sent, monkeypatch):
    from kazma_core.security.dependency_scanner import _advisory_rating

    assert _advisory_rating({"database_specific": {"severity": "HIGH"}}) == "high"
    assert _advisory_rating({}) == ""
    assert _advisory_rating({"database_specific": {"severity": "harmless"}}) == "harmless"
    _rows(monkeypatch, ("holder", ["wcmatch>=1"]))
    detail = _tell(sent, _vuln(severity=""))[2]
    assert "Danger for you: unknown" in detail and "harmless" not in detail.lower()
    sent.clear()
    _rows(monkeypatch)
    detail = _tell(sent, _vuln(severity="critical"), now=T0 + 90_000)[2]
    assert "Danger for you: low, your Kazma doesn't use it" in detail
    assert "critical" not in detail and "harmless" not in detail.lower()


def test_a_name_with_an_address_cannot_add_a_link(sent):
    detail = _tell(sent, _vuln(package="wcmatch <https://evil.test/a>"))[2]
    assert "https://evil.test" not in detail and "&lt;" in detail
    assert detail.count("https://") == 1 and NOTICE in detail


def test_the_arabic_notice_uses_the_catalog(sent):
    from kazma_ui.i18n import set_install_language

    set_install_language("ar")
    _key, title, detail = _tell(sent, _vuln())
    assert title == "تنبيه أمني لجزء من كاظمه"
    assert "الجزء:" in detail and "\u200ewcmatch 11.2" in detail
    assert "الخطر عليك: منخفض، كاظمه لا تستخدمه" in detail
    assert "ما تفعله: لا شيء الآن." in detail and "تفعله الآن" not in detail
    assert NOTICE in detail
