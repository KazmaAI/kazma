from __future__ import annotations

import subprocess
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from kazma_cli import update
from kazma_core import paths, update_watch as watch, version
from kazma_core.config_store import _InMemoryStore
from kazma_core.observability import ops_alerts
from kazma_core.settings_manager import SettingsManager

DAY = 86400
UI = Path(__file__).parents[1] / "kazma-ui/kazma_ui"


@pytest.fixture
def machine(monkeypatch):
    store = _InMemoryStore(writable=True)
    monkeypatch.setattr(watch.config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(version, "get_version", lambda: "1.9.0")
    alert = Mock(return_value=True)
    monkeypatch.setattr(ops_alerts, "alert", alert)
    stream = Mock(side_effect=lambda *a, **kw: response())
    monkeypatch.setattr(httpx, "stream", stream)
    return store, alert, stream


def response(tag="v1.10.0", status=200, size=0):
    return nullcontext(httpx.Response(status, json={"tag_name": tag, "body": "x" * size}))


@pytest.mark.parametrize("kind", ["git", "wheel", "installer", "container"])
def test_message(machine, monkeypatch, tmp_path, kind):
    from kazma_core.memory import worker_bootstrap as wb

    assert ("update watch", wb._update_watch) in wb._MAINTENANCE_SWEEPS
    store, alert, stream = machine
    root = None if kind == "wheel" else tmp_path
    monkeypatch.setattr(paths, "installed_project_root", lambda: root)
    monkeypatch.setattr(update, "_install_root", lambda: root if kind != "container" else None)
    monkeypatch.setattr("sys.executable", str(tmp_path / "python.exe"))
    watch.update_sweep(now=DAY)
    assert alert.call_args.kwargs == {"severity": "info", "cooldown_s": 0}
    ar, en = alert.call_args.args[2].splitlines()
    assert "كاظمه" in ar and "Kazma" in en and "→" not in ar + en
    for line in (ar, en):
        assert line.index("\u20681.9.0\u2069") < line.index("\u20681.10.0\u2069")
        if kind != "container":
            assert ("python.exe" if root else str(tmp_path / "python.exe")) + " -m kazma_cli update" in line
    if kind == "container":
        assert "image" in en and "صورة" in ar and "kazma_cli" not in en + ar
    watch.update_sweep(now=DAY + 4000)
    watch.update_sweep(now=10 * DAY)
    watch.update_sweep(now=DAY)
    assert stream.call_count == 3 and alert.call_count == 1


@pytest.mark.parametrize("installed,behind", [("1.8.0", True), ("1.9.1", True), ("1.10.0", False),
                                               ("1.11.0", False), ("1.10.0rc1", False), ("1.11.0.dev2", False)])
def test_rc_matches_updater(machine, monkeypatch, installed, behind):
    watch.update_sweep(now=DAY)
    monkeypatch.setattr(version, "get_version", lambda: installed)
    assert SettingsManager.check_updates()["update_available"] is behind
    assert bool(watch.last_check()["items"]) is behind


@pytest.mark.parametrize("bad", [response(status=403), response("v999.0.bad"), response(size=524288), TimeoutError(), RecursionError()])
def test_no_answer(machine, bad, caplog):
    store, alert, stream = machine
    store.set(watch._STATE, {"checked": "yesterday"})
    stream.side_effect = [bad, response()]
    watch.update_sweep(now=DAY)
    assert not alert.called and not watch.last_check()["checked"] and not caplog.records
    watch.update_sweep(now=DAY + 600)
    assert stream.call_count == 1
    watch.update_sweep(now=DAY + 3601)
    assert alert.call_count == 1


def test_redirect(machine):
    def redirect(method, url, **kw):
        assert kw["timeout"] == 10 and kw.get("trust_env", True)
        return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
            301, headers={"Location": "/new"}) if r.url.path != "/new" else
            httpx.Response(200, json={"tag_name": "v1.10.0"}))).stream(method, url, follow_redirects=kw["follow_redirects"])
    machine[2].side_effect = redirect
    assert SettingsManager.check_updates()["update_available"]


@pytest.mark.parametrize("during", [True, False])
def test_off(machine, during):
    from kazma_core.settings_validation import SettingRejected, validate_setting

    store, alert, stream = machine
    with pytest.raises(SettingRejected):
        validate_setting(watch.MODE, "sometimes")
    if during:
        stream.side_effect = lambda *a, **kw: (store.set(watch.MODE, "off"), response())[1]
    watch.update_sweep(now=DAY)
    assert alert.call_count == int(not during)
    store.set(watch.MODE, "off")
    watch.update_sweep(now=2 * DAY)
    assert stream.call_count == 1 and watch.last_check() == {"items": [], "checked": ""}


@pytest.mark.parametrize("ack", [True, False])
def test_overlap(machine, ack):
    store, alert, stream = machine
    def later(*a, **kw):
        stream.side_effect = lambda *a, **kw: response()
        if ack:
            store.set(watch._STATE, {"Kazma": {"told": "1.10.0"}})
        else:
            watch.update_sweep(now=DAY + 1)
        return response()
    stream.side_effect = later
    watch.update_sweep(now=DAY)
    assert alert.call_count == int(not ack)


def test_handoff(machine):
    store, alert, _ = machine
    def send(*a, **kw):
        assert not store.get(watch._STATE)["Kazma"].get("told")
        return alert.call_count == 2
    alert.side_effect = send
    for day in (1, 2, 3):
        watch.update_sweep(now=day * DAY)
    assert alert.call_count == 2


def test_page(machine, monkeypatch):
    from kazma_ui import settings
    from kazma_ui.i18n import t
    store, _, _ = machine
    watch.update_sweep(now=DAY)
    monkeypatch.setattr(settings, "_settings_areas", lambda r: ["install"])
    agent = Mock(get_llm_config=lambda: dict(base_url="", api_key="", model="", max_tokens=1, temperature=0, timeout=1))
    builder = settings.SettingsRouterBuilder(agent, store, Mock(TemplateResponse=lambda r, p, ctx: ctx))
    builder._build_general_routes()
    ctx = next(r.endpoint for r in builder.general_router.routes if r.path == "/settings")(None)
    assert t("settings.update_off", "ar") == "متوقف"
    assert ctx["update_mode"] == "all" and ctx["update_check"]["items"][0]["latest"] == "1.10.0"
    html = (UI / "templates/settings.html").read_text("utf8")
    assert "savedUpdateMode !== 'off'" in html and "update_check.checked" in html and "item.latest" in html


def test_switch():
    subprocess.run(["node", "-e", """
    global.window=global; require('./static/js/settings_ops.js');
    const app=KazmaSettingsMixins.ops(), msgs=[];
    global.showToast=(msg,type)=>msgs.push(type);
    (async()=>{app.updateMode='off'; global.kazmaSave=async()=>{throw Error('no')};
    await app.saveUpdateMode(); require('assert').equal(app.updateMode,'all');
    app.updateMode='off'; global.kazmaSave=async()=>{}; await app.saveUpdateMode();
    require('assert').deepEqual([app.savedUpdateMode,...msgs],['off','error','success']);})();
    """], cwd=UI, check=True, timeout=10)
