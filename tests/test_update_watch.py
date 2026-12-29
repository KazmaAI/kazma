from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import venv
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from jinja2 import Environment

from kazma_cli.release_signature import release_version
from kazma_core import update_watch as watch, version
from kazma_core.config_store import _InMemoryStore
from kazma_core.observability import ops_alerts
from kazma_core.observability.alert_catalog import entry_for
from kazma_core.settings_manager import SettingsManager
from kazma_gateway.adapters.markup import drawn

DAY = 86400
UI = Path(__file__).parents[1] / "kazma-ui/kazma_ui"


@pytest.fixture
def machine(monkeypatch):
    monkeypatch.setattr("kazma_core.db.backend.is_postgres", lambda: False)
    store = _InMemoryStore(writable=True)
    monkeypatch.setattr(watch.config_store, "get_config_store", lambda: store)
    monkeypatch.setattr(version, "get_version", lambda: "1.9.0")
    alert = Mock(return_value=True)
    monkeypatch.setattr(ops_alerts, "alert", alert)
    stream = Mock(return_value=response())
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(stream), **kw))
    return store, alert, stream


def response(tag="v1.10.0", status=200, size=0):
    return httpx.Response(status, json={"tag_name": tag, "body": "x" * size})


@pytest.mark.parametrize("layout", ["docker", "podman", "pod", "inside", "root", "spaced", "outside", "wheel"])
def test_message(machine, monkeypatch, tmp_path, layout):
    from kazma_core.memory import worker_bootstrap as wb
    assert ("update watch", wb._update_watch) in wb._MAINTENANCE_SWEEPS
    store, alert, stream = machine
    windows, home = os.name == "nt", tmp_path / "Space (x86)"
    exe = home / ".venv" / ("Scripts/python.exe" if windows else "bin/python")
    roots = {"inside": home, "root": exe.parent, "spaced": tmp_path, "outside": tmp_path / "other"}
    monkeypatch.setattr(watch.paths, "installed_project_root", lambda: roots.get(layout))
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(watch, "Path", lambda p: Mock(is_file=lambda: p == {"docker": "/.dockerenv", "podman": "/run/.containerenv"}.get(layout)))
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1" if layout == "pod" else "")
    watch.update_sweep(now=DAY)
    assert alert.call_args.kwargs == {"severity": "info", "cooldown_s": 0, "max_detail": 1500} and len(alert.call_args.args[2]) < 600
    ar, ar_how, en, en_how, page, *how = alert.call_args.args[2].splitlines()
    assert "كاظمه" in ar and "Kazma" in en and page == "https://github.com/KazmaAI/kazma/releases/tag/v1.10.0"
    assert all(line.index("\u20681.10.0\u2069") < line.index("\u20681.9.0\u2069") for line in (ar, en))
    assert ("image" in en_how) == ("صورة" in ar_how) == (layout in ("docker", "podman", "pod")) == ("below" not in en_how) == (not how)
    if how:
        folder, command = how
        assert Path(folder) == (home if layout == "inside" else exe.parent) and command.endswith(" update")
        assert re.sub(r"\\([^0-9A-Za-z\s])", r"\1", drawn("discord", "\n".join(how), links=True)) == "\n".join(how)
        venv.create(home / ".venv", symlinks=not windows)
        for shell in ("cmd /c", "powershell -NoProfile -Command") if windows else ("/bin/sh -c",):
            typed = [*shell.split(), command.replace("-m kazma_cli update", "--version")]
            assert "Python 3" in subprocess.run(typed, cwd=folder, env={**os.environ, "PATH": ""}, capture_output=True, text=True, timeout=50).stdout
    for now in (DAY + 4000, 10 * DAY, DAY):
        watch.update_sweep(now=now)
    assert stream.call_count == 3 and alert.call_count == 1


@pytest.mark.parametrize("installed,behind", [("1.9.0rc1", True), ("1.9.0.dev3", True), ("1.9.0.post1", True), ("1.9", True), ("1.8.0", True), ("1.9.1", True), ("1.10.0", False),
                                               ("1.11.0", False), ("1.10.0rc1", False), ("1.11.0.dev2", False)])
def test_rc_matches_updater(machine, monkeypatch, installed, behind):
    machine[0].set(watch._STATE, {"Kazma": {"latest": "1.10.0"}})
    monkeypatch.setattr(version, "get_version", lambda: installed)
    assert bool(watch.last_check()["items"]) is behind
    watch.update_sweep(now=2 * DAY)
    assert machine[1].called is behind


@pytest.mark.parametrize("bad", [response(status=403), response("v999.0.bad"), response(size=524288), TimeoutError(), RecursionError()])
def test_no_answer(machine, bad, caplog):
    store, alert, stream = machine
    store.set(watch._STATE, {"Kazma": {"latest": "1.9.1"}})
    stream.side_effect = [bad, response()]
    watch.update_sweep(now=DAY)
    assert not alert.called and watch.last_check()["failed"] and not caplog.records
    assert watch.last_check()["items"][0]["latest"] == "1.9.1" and "UTC" in watch.last_check()["checked"]
    # A number, as every saved time: two runs are compared without their times (test_pg_sweeps_armed).
    assert isinstance(watch.config_store.get_config_store().get(watch._STATE)["checked"], int)
    watch.update_sweep(now=DAY + 600)
    assert stream.call_count == 1
    watch.update_sweep(now=DAY + 3601)
    assert alert.call_count == 1


@pytest.mark.parametrize("tag", ["v1.10.0", "v0.0.1", "1.10.0", "v1.10", "v1.10.0.1", "v01.1.0", "v1.10.0rc1", "v1.10.0\n", "v1.10.0.", "v1..0", "v\u0661.0.0"])
def test_the_updaters_versions(machine, tag):
    machine[2].return_value = response(tag)
    try:
        good = tag.startswith("v") and bool(release_version(tag))
    except ValueError:
        good = False
    assert ("error" not in SettingsManager.check_updates()) is good


def test_redirect(machine):
    machine[2].side_effect = [httpx.Response(301, headers={"Location": "/new"}), response()]
    assert SettingsManager.check_updates()["update_available"]


def test_deadline(machine):
    async def slow(request):
        loop = asyncio.get_running_loop()
        loop.time = lambda late=loop.time() + 11: late
        await asyncio.sleep(1)
        return response()
    machine[2].side_effect = slow
    assert "TimeoutError" in SettingsManager.check_updates()["error"]


@pytest.mark.parametrize("during", [True, False])
def test_off(machine, during):
    from kazma_core.settings_validation import SettingRejected, validate_setting
    store, alert, stream = machine
    with pytest.raises(SettingRejected):
        validate_setting(watch.MODE, "sometimes")
    stream.side_effect = lambda *a, **kw: (during and store.set(watch.MODE, "off"), response())[1]
    watch.update_sweep(now=DAY)
    assert alert.call_count == int(not during)
    store.set(watch.MODE, "off")
    watch.update_sweep(now=2 * DAY)
    assert stream.call_count == 1 and not watch.last_check()["items"] and not watch.last_check()["checked"]


@pytest.mark.parametrize("ack", [True, False])
def test_overlap(machine, ack):
    store, alert, stream = machine
    def later(*a, **kw):
        stream.side_effect = None
        store.set(watch._STATE, {"Kazma": {"told": "1.10.0"}}) if ack else watch.update_sweep(now=DAY + 1)
        return response()
    stream.side_effect = later
    watch.update_sweep(now=DAY)
    assert alert.call_count == int(not ack)
    assert store.get(watch._STATE)["Kazma"]["next"] == 2 * DAY + int(not ack)


def test_handoff(machine):
    store, alert, _ = machine
    alert.side_effect = lambda *a, **kw: alert.call_count == 2 and not store.get(watch._STATE)["Kazma"].get("told")
    for day in (1, 2, 3):
        watch.update_sweep(now=day * DAY)
    assert alert.call_count == 2


def test_page(machine, monkeypatch):
    from kazma_ui import settings
    watch.update_sweep(now=DAY)
    from kazma_core.security.platform_rbac import role_allows
    monkeypatch.setattr("kazma_core.spaces.scope._enforced", True)
    monkeypatch.setattr("kazma_ui.auth.admin_decision", lambda role: "ok" if role == "admin" else "forbidden")
    agent = Mock(get_llm_config=lambda: dict(base_url="", api_key="", model="", max_tokens=1, temperature=0, timeout=1))
    builder = settings.SettingsRouterBuilder(agent, machine[0], Mock(TemplateResponse=lambda r, p, ctx: ctx))
    builder._build_general_routes()
    page = next(r.endpoint for r in builder.general_router.routes if r.path == "/settings")
    for role in ("admin", "operator", "viewer"):
        assert ("update_check" in page(role)) == role_allows(role, "/api/settings/single", "PUT") == (role == "admin")
    ctx = page("admin")
    assert ctx["update_mode"] == "all" and ctx["update_check"]["items"][0]["latest"] == "1.10.0"
    for sheet, rule in (("kazma.css", "\n.notif-item-reason {"), ("kazma.v5.css", "\n.problems-detail,")):
        assert "white-space: pre-line" in (UI / "static/css" / sheet).read_text("utf8").split(rule)[1].split("}")[0]
    html = (UI / "templates/settings.html").read_text("utf8")
    part = html[html.index("{% for item in update_check['items'] %}"):html.index('<div x-show="updateInfo" class="card-nested"')]
    part = part[:part.rindex("</div>\n            {% endif %}")]
    for name in ("Kazma", "PostgreSQL"):
        seen = Environment(autoescape=True).from_string(part).render(t=lambda key, **kw: key, update_check=dict(
            items=[dict(name=name, current="1", latest="2")], checked="now", pg_checked="", failed=False))
        assert ("settings.running_latest" in seen) == (name == "PostgreSQL")
    assert "savedUpdateMode !== 'off'" in html and "update_check.checked" in html and "item.latest" in html


def test_switch():
    subprocess.run(["node", "-e", """
    global.window=global; global.showToast=(msg,type)=>msgs.push(type); require('./static/js/settings_ops.js'); const app=KazmaSettingsMixins.ops(), msgs=[];
    (async()=>{app.updateMode='off'; global.kazmaSave=async()=>{throw Error('no')};
    await app.saveUpdateMode(); require('assert').equal(app.updateMode,'all');
    app.updateMode='off'; global.kazmaSave=async()=>{}; await app.saveUpdateMode(); require('assert').deepEqual([app.savedUpdateMode,...msgs],['off','error','success']);})();
    """], cwd=UI, check=True, timeout=10)


@pytest.mark.parametrize("checked", ["bad", [1], float("nan"), float("inf"), 10**50])
def test_bad_date(machine, checked):
    machine[0].set(watch._STATE, {"checked": checked})
    assert watch.last_check()["checked"] == ""


@pytest.fixture
def pg(machine, monkeypatch, tmp_path):
    from unittest.mock import MagicMock
    from kazma_core.db import backend, postgres_pool
    from kazma_core import guard_dependencies, postgres_service as service

    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = {"server_version_num": "180009"}
    monkeypatch.setattr(backend, "is_postgres", lambda: True)
    monkeypatch.setattr(postgres_pool, "get_postgres_pool", lambda: pool)
    monkeypatch.setattr(backend, "get_database_url", lambda: "postgresql://localhost:5432/example")
    monkeypatch.setattr(service, "_record_path", lambda: tmp_path / "setup.json")
    monkeypatch.setenv(guard_dependencies.RECORD_FILE_ENV, str(tmp_path / "guard.json"))
    service.write_record(service.PostgresRecord("windows", "winget", "pg", 5432, "", 18))
    return conn


# Made-up versions.json sample based on the earlier offline reader.
PG = dict(major="18", latestMinor="18.10", supported=True)


@pytest.mark.parametrize("part", [
    {"latest": "bad"}, {"latest": "9" * 5000}, {"latest": []}, {"latest": "1.9", "next": "soon"}, {},
], ids=["bad", "oversized", "wrong-type", "broken-deadline", "missing"])
def test_a_damaged_result_cannot_say_kazma_is_current(machine, pg, part):
    store, _, _ = machine
    state = {"checked": DAY, "failed": False, "Kazma": part,
             "PostgreSQL": {"latest": "18.10", "checked": DAY}}
    store.set(watch._STATE, state)
    shown = watch.last_check()
    assert not shown["checked"]
    assert shown["pg_checked"] and [item["name"] for item in shown["items"]] == ["PostgreSQL"]
    store.set(watch._STATE, {**state, "Kazma": {"latest": "1.9.0"}})
    assert watch.last_check()["checked"] == shown["pg_checked"]


@pytest.mark.parametrize("name", ["Kazma", "PostgreSQL"])
@pytest.mark.parametrize("deadline", [float("nan"), float("inf"), -float("inf")])
def test_a_bad_deadline_gets_one_fresh_check(machine, pg, name, deadline):
    store, alert, stream = machine
    state = {"Kazma": {"next": 2 * DAY, "latest": "1.9.0"}, "PostgreSQL": {"next": 2 * DAY, "latest": "18.9"}}
    state[name]["next"] = deadline
    store.set(watch._STATE, state)
    stream.return_value = response() if name == "Kazma" else httpx.Response(200, json=[PG])
    watch.update_sweep(now=DAY)
    watch.update_sweep(now=DAY + 1)
    assert stream.call_count == 1
    assert store.get(watch._STATE)[name]["next"] == 2 * DAY
    assert watch.last_check()["items"][0]["name"] == name
    alert.assert_called_once()


@pytest.mark.parametrize("name", ["Kazma", "PostgreSQL"])
def test_refresh_after_a_bad_deadline_keeps_notices_already_sent(machine, pg, name):
    store, alert, stream = machine
    stream.side_effect = [response(), httpx.Response(200, json=[PG])]
    watch.update_sweep(now=DAY)
    alert.assert_called_once()
    state = store.get(watch._STATE)
    state[name]["next"] = float("nan")
    store.set(watch._STATE, state)
    stream.side_effect = [response() if name == "Kazma" else httpx.Response(200, json=[PG])]
    watch.update_sweep(now=DAY + 1)
    assert stream.call_count == 3
    assert store.get(watch._STATE)[name]["next"] == 2 * DAY + 1
    alert.assert_called_once()


def test_pg_together(machine, pg):
    store, alert, stream = machine
    stream.side_effect = [response(), httpx.Response(200, json=[dict(PG, major="19"), PG])]
    watch.update_sweep(now=DAY)
    pg.execute.assert_called_once_with("SHOW server_version_num")
    assert str(stream.call_args.args[0].url) == "https://www.postgresql.org/versions.json"
    alert.assert_called_once()
    message = alert.call_args.args[2]
    assert "Kazma" in message and "kazma setup postgres" in message
    assert message.splitlines()[-1].endswith("kazma_cli update")  # "run the last line"
    assert entry_for("install.updates").title == alert.call_args.args[1] == "An update is available"
    for v in ("18.9", "18.10"):
        assert message.count(f"\u2068{v}\u2069") == 2
    assert len(watch.last_check()["items"]) == 2
    pg.execute.return_value.fetchone.return_value = {"server_version_num": "180010"}
    assert len(watch.last_check()["items"]) == 1


def test_end_of_support(machine, pg):
    store, alert, stream = machine
    old = httpx.Response(200, json=[dict(PG, latestMinor=9, supported=False)])
    stream.side_effect = [response("v1.9.0"), old, response("v1.9.0"), old]
    for day in (1, 2):
        watch.update_sweep(now=day * DAY)
    alert.assert_called_once()
    text = alert.call_args.args[2]
    assert "انتهى دعم" in text and "has ended" in text and text.count("\u206818\u2069") == 2
    assert watch.last_check()["items"] == [dict(name="PostgreSQL", ended="18")]


@pytest.mark.parametrize("bad", [
    httpx.Response(301, headers={"Location": "https://elsewhere.invalid"}),
    httpx.Response(503, json=[PG]), httpx.Response(200, content=b" " * 524288 + httpx.Response(200, json=[PG]).content),
    httpx.Response(200, json=[dict(PG, supported="false")]),
    httpx.Response(200, json=[dict(PG, major=19)]),
    httpx.Response(200, json=[dict(PG, latestMinor=True)]),
    httpx.Response(200, json=[dict(PG, latestMinor=10000)]),
    httpx.Response(200, json=[dict(PG, latestMinor="19.12")]),
    TimeoutError(), RecursionError(), RuntimeError(),
])
def test_pg_no_answer(machine, pg, bad, caplog):
    store, alert, stream = machine
    stream.side_effect = [response(), bad, httpx.Response(200, json=[PG])]
    watch.update_sweep(now=DAY)
    watch.update_sweep(now=DAY + 3599)
    assert stream.call_count == 2 and not caplog.records
    assert "PostgreSQL" not in alert.call_args.args[2]
    date = watch.last_check()["checked"]
    assert date and not watch.last_check()["pg_checked"]
    watch.update_sweep(now=DAY + 3600)
    assert watch.last_check()["checked"] == date and watch.last_check()["pg_checked"]
    assert alert.call_count == 2


def test_away(machine, pg, caplog):
    pg.execute.side_effect = RuntimeError()
    watch.update_sweep(now=DAY)
    watch.update_sweep(now=DAY + 60)
    assert pg.execute.call_count == machine[2].call_count == 1
    assert "PostgreSQL" not in machine[1].call_args.args[2] and not caplog.records


@pytest.mark.postgres
def test_a_real_server_names_its_version():
    from kazma_core.db.backend import is_postgres
    if not is_postgres():
        pytest.skip("Requires the isolated CI Postgres service, never an operator database.")
    assert re.fullmatch(r"1[0-9][.][0-9]+", watch._postgres())


def test_known_outage(machine, pg, monkeypatch):
    machine[0].set(watch._STATE, {"PostgreSQL": {"latest": "18.10"}})
    monkeypatch.setattr("kazma_core.db.availability.is_away", lambda: True)
    assert not watch.last_check()["items"] and not pg.execute.called


@pytest.mark.parametrize("state", [
    {"PostgreSQL": None}, {"Kazma": "1.10.0"}, "text", {"Kazma": {"latest": "bad"}},
    {"PostgreSQL": {"next": "soon"}}, {"Kazma": {"next": None}},
])
def test_damaged_state(machine, pg, state):
    machine[0].set(watch._STATE, state)
    assert watch.last_check()["items"] == []
    machine[2].side_effect = [response(), ImportError("socksio")]
    watch.update_sweep(now=DAY)
    assert machine[1].call_count == 1 and machine[0].get(watch._STATE)["PostgreSQL"]["next"] == DAY + 3600


@pytest.mark.parametrize("setup,guard,how", [
    (dict(port=5433, major=18), 5432, "in a container"), (dict(port=5432, major=17), 0, "Ask whoever"),
    ("text", 5433, "Ask whoever"), (None, 5432, "in a container")])
def test_pg_records(machine, pg, tmp_path, setup, guard, how):
    (tmp_path / "setup.json").write_text(json.dumps({"postgres": setup}))
    (tmp_path / "guard.json").write_text(json.dumps({"containers": [{"for": ["database"], "ports": [guard]}]}))
    assert how in watch._pg_message("18.9", "18.10")


@pytest.mark.parametrize("host,how", [("db", "in a container"), ("db.invalid", "Ask whoever")])
def test_pg_action(machine, pg, monkeypatch, host, how):
    monkeypatch.setattr("kazma_core.db.backend.get_database_url", lambda: f"postgresql://{host}:5432/kazma")
    store, alert, stream = machine
    stream.side_effect = [response(status=403), httpx.Response(200, json=[PG]),
                          response(), response(), httpx.Response(500)]
    watch.update_sweep(now=DAY)
    assert how in alert.call_args.args[2] and watch.last_check()["failed"]
    date = watch.last_check()["pg_checked"]
    watch.update_sweep(now=DAY + 3600)
    watch.update_sweep(now=2 * DAY + 3600)
    assert date == watch.last_check()["pg_checked"] and len(watch.last_check()["items"]) == 2


def test_ahead(machine, pg):
    machine[2].side_effect = [response("v1.9.0"), httpx.Response(200, json=[dict(PG, latestMinor=8)])]
    watch.update_sweep(now=DAY)
    assert not machine[1].called and not watch.last_check()["items"]


def test_pg_deadline(machine, pg):
    async def slow(request):
        assert request.extensions["timeout"]["read"] == 10
        loop = asyncio.get_running_loop()
        loop.time = lambda late=loop.time() + 11: late
        await asyncio.sleep(1)
        return httpx.Response(200, json=[PG])

    machine[2].side_effect = slow
    assert watch._database() is None
    machine[2].assert_called_once()
