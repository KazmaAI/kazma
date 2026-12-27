from __future__ import annotations

import httpx
import pytest

from kazma_core.settings_manager import SettingsManager


def test_bad_tag_is_no_answer():
    response = httpx.Response(200, json={"tag_name": "v999.0.bad"})
    info = SettingsManager.check_updates(fetch=lambda url: response)
    assert "error" in info and not info["update_available"]


DAY = 86400
PG = {"major": "18", "latestMinor": "10", "supported": True, "eolDate": "2030-11-14"}


@pytest.fixture
def machine(monkeypatch):
    from kazma_core import update_watch as watch
    from kazma_core.config_store import _InMemoryStore
    from kazma_core.observability import ops_alerts

    store = _InMemoryStore(writable=True)
    monkeypatch.setattr(watch.config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(watch, "_postgres", lambda: "18.9")
    alerts = []
    monkeypatch.setattr(ops_alerts, "alert", lambda key, title, detail, **kw: alerts.append(detail))
    return watch, store, alerts


def answer(url):
    return httpx.Response(200, json=[dict(PG, major=19), PG] if url.endswith(".json")
                          else {"tag_name": "v99.0.0"})


def test_daily_combined_and_clear(machine, monkeypatch):
    from kazma_core.memory import worker_bootstrap as wb

    watch, store, alerts = machine
    assert ("update watch", wb._update_watch) in wb._MAINTENANCE_SWEEPS
    watch.update_sweep(now=DAY, fetch=answer)
    assert len(alerts) == 1 and "kazma update" in alerts[0] and "18.10" in alerts[0]
    assert "19." not in alerts[0]
    watch.update_sweep(now=DAY + 4000, fetch=lambda url: pytest.fail(url))
    watch.update_sweep(now=10 * DAY, fetch=answer)
    assert len(alerts) == 1
    monkeypatch.setattr(watch, "_postgres", lambda: "18.10")
    watch.update_sweep(now=11 * DAY, fetch=lambda url: answer(url) if url.endswith(".json")
                       else httpx.Response(200, json={"tag_name": "v0.0.1"}))
    assert watch.last_check(store)["items"] == []


def test_off_asks_nobody(machine):
    from kazma_core.settings_validation import SettingRejected, validate_setting

    watch, store, alerts = machine
    with pytest.raises(SettingRejected):
        validate_setting(watch.MODE, "sometimes")
    store.set(watch.MODE, "off")
    watch.update_sweep(now=DAY, fetch=lambda url: pytest.fail(url))
    assert not alerts and watch.last_check(store) == {"items": [], "checked": ""}


def test_no_database_asks_only_for_kazma(machine, monkeypatch):
    watch, store, alerts = machine
    monkeypatch.setattr(watch, "_postgres", lambda: None)

    def kazma_only(url):
        assert url.startswith("https://api.github.com/")
        return answer(url)

    watch.update_sweep(now=DAY, fetch=kazma_only)
    assert len(alerts) == 1 and "PostgreSQL" not in alerts[0] and "/ كاظمه" in alerts[0]


def test_updated_kazma_leaves_the_page_and_a_wrong_clock_heals(machine, monkeypatch):
    watch, store, alerts = machine
    watch.update_sweep(now=1000 * DAY, fetch=answer)
    watch.update_sweep(now=DAY, fetch=answer)
    assert store.get(watch._STATE)["Kazma"]["next"] == 2 * DAY and len(alerts) == 1
    assert [i["name"] for i in watch.last_check(store)["items"]] == ["Kazma", "PostgreSQL"]
    monkeypatch.setattr(watch, "get_base_version", lambda: "99.0.0")
    assert [i["name"] for i in watch.last_check(store)["items"]] == ["PostgreSQL"]


@pytest.mark.parametrize("bad", [None, {}, [], [dict(PG, supported="false")], [dict(PG, major=19)],
                                 [dict(PG, latestMinor=True)], [dict(PG, eolDate="bad")]])
def test_no_answer_retries(machine, bad):
    watch, store, alerts = machine

    def down(url):
        if url.endswith(".json"):
            return httpx.Response(200, json=bad)
        raise TimeoutError

    watch.update_sweep(now=DAY, fetch=down)
    assert not alerts and not watch.last_check(store)["checked"]
    watch.update_sweep(now=DAY + 600, fetch=lambda url: pytest.fail(url))
    watch.update_sweep(now=DAY + 3601, fetch=answer)
    assert len(alerts) == 1


def test_support_ended(machine):
    watch, store, alerts = machine
    watch.update_sweep(now=DAY, fetch=lambda url: httpx.Response(
        200, json=[dict(PG, supported=False, eolDate="2025-11-01")]))
    assert "support ended" in alerts[0] and "18.10" not in alerts[0]


@pytest.mark.parametrize("base", ["1.10.0rc1", "1.10.0.dev2"])
def test_development_build(monkeypatch, base):
    from kazma_core import version

    monkeypatch.setattr(version, "get_base_version", lambda: base)
    info = SettingsManager.check_updates(fetch=lambda url: httpx.Response(200, json={"tag_name": "v1.9.9"}))
    assert info["update_available"] is False and "error" not in info


def test_page(machine):
    from pathlib import Path

    from jinja2 import Environment

    watch, store, _ = machine
    watch.update_sweep(now=DAY, fetch=answer)
    html = (Path(__file__).parents[1] / "kazma-ui/kazma_ui/templates/settings.html").read_text("utf8")
    start = html.index("{% if install_area and update_check")
    block = Environment(autoescape=True).from_string(html[start:html.index('<div x-show="updateInfo"', start)])

    def render(admin=True):
        return block.render(install_area=admin, update_check=watch.last_check(store), update_mode="off",
                            t=lambda key: key)

    assert not render(False).strip()
    assert 'value="off" selected' in render()
    assert "18.9" in render() and "18.10" in render() and "UTC" in render()
    assert "settings.update_current" not in render()
