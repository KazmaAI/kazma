"""Unavailable settings and notice details must stay distinguishable from answers."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core import checkpoints_shared as shared, config_store
from kazma_core.agent_skills import catalog, discovery, tools
from kazma_core.observability import ops_alerts
from kazma_core.security import advisory_watch as watch, dependency_scanner as scanner
from kazma_skills.native.email_manager import accounts, credentials
from kazma_ui import i18n
from kazma_ui.advisory_words import advisory_rows

from tests.test_dependency_scanner import FakeOSV, _advisory, _audit


@pytest.fixture
def switches(tmp_path, monkeypatch):
    for i in range(30):
        folder = tmp_path / f"demo.{i}"
        folder.mkdir()
        (folder / "SKILL.md").write_text(f"---\nname: demo.{i}\ndescription: Demo\n---\nBody {i}")
    monkeypatch.setattr(discovery, "skill_base_dirs", lambda **kw: [("project", tmp_path)])
    monkeypatch.setattr(tools, "_workspace_root", lambda: tmp_path)
    store = config_store._InMemoryStore(writable=True)
    store.set("agent_skills.enabled.demo.1", False, category="skills")
    read = Mock(return_value=Mock(wraps=store))
    monkeypatch.setattr(config_store, "get_config_store", read)
    return read


def test_one_switch_read(switches):
    found = discovery.discover_skills(include_disabled=True)
    assert len(found) == 30 and found["demo.1"].enabled is False
    assert switches.call_count == 1
    switches.return_value.snapshot.assert_called_once_with("agent_skills.enabled")
    switches.return_value.get.assert_not_called()
    switches.return_value.snapshot.side_effect = OSError
    unknown = discovery.discover_skills()
    assert len(unknown) == 30 and all(s.enabled is None for s in unknown.values())
    assert switches.call_count == 2
    switches.side_effect = AssertionError
    with pytest.raises(AssertionError):
        discovery.discover_skills()


@pytest.mark.parametrize("lang,retry,switch", [("en", "try again", "switched off"), ("ar", "حاول", "معطّلة")])
def test_activation_recovers(switches, monkeypatch, lang, retry, switch):
    monkeypatch.setattr(i18n, "current_language", lambda: lang)
    switches.side_effect = OSError
    reply = asyncio.run(tools.activate_skill("demo.1"))
    assert reply.startswith("Error:") and retry in reply.lower() and "disabled" not in reply and "Body" not in reply
    with pytest.raises(OSError):
        discovery.read_skill_switch("demo.1")
    for text in (asyncio.run(tools.list_agent_skills()), catalog.build_catalog_prompt()):
        assert "demo.1" in text and switch in text.lower()
    switches.side_effect = None
    assert "disabled" in asyncio.run(tools.activate_skill("demo.1"))
    assert "Body 2" in asyncio.run(tools.activate_skill("demo.2"))
    for text in (asyncio.run(tools.list_agent_skills()), catalog.build_catalog_prompt()):
        assert "demo.1</name>" not in text and "**demo.1**" not in text


@pytest.fixture
def notices(monkeypatch):
    state = {}
    monkeypatch.setattr(watch, "_read_state", state.copy)
    monkeypatch.setattr(watch, "_write_state", state.update)
    monkeypatch.setattr(watch.metadata, "version", lambda p: "1")
    monkeypatch.setattr(watch, "_brought_by", lambda p: (True, ()))
    monkeypatch.setattr(scanner, "locked_versions", lambda: {"part": "1"})
    monkeypatch.setattr("kazma_core.install_requirements.declared_packages", lambda: {"base": ["part"]})
    return state


def _day(day, report):
    return watch.advisory_sweep(now=1_790_000_000 + day * 86400, audit=lambda: report)


def test_unread_notice(notices, monkeypatch):
    monkeypatch.setattr(watch, "_send", send := Mock(return_value=True))
    osv = FakeOSV({("part", "1"): ["A"]}, {})
    assert _day(0, _audit(osv, [("part", "1")])) == "told"
    for lang, retry, no_fix in [("en", "next check", "No fixed version"), ("ar", "الفحص التالي", "لم يصدر")]:
        row, = advisory_rows(lang)
        assert retry in row["text"] and no_fix not in row["text"]
    osv.records["A"] = _advisory("A", "part", "2")
    assert _day(1, _audit(osv, [("part", "1")])) == "quiet"
    assert not watch.open_advisories()[0]["fix_released_at"]
    send.assert_called_once()


def test_merged_notice(notices, monkeypatch):
    monkeypatch.setattr(watch, "_send", send := Mock(return_value=True))
    osv = FakeOSV({("part", "1"): ["A", "B"]}, {"B": _advisory("B", "part", "2", aliases=("A",))})
    report = _audit(osv, [("part", "1")])
    assert _day(0, report) == "told" and "fixed in 2" in send.call_args.args[2]
    osv.records.clear()
    assert _day(1, _audit(osv, [("part", "1")])) == "quiet"
    assert _day(2, report) == "quiet"
    send.assert_called_once()


def test_a_check_that_reads_nothing_keeps_what_was_read(notices, monkeypatch):
    monkeypatch.setattr(watch, "_send", send := Mock(return_value=True))
    osv = FakeOSV({("part", "1"): ["A", "B"]}, {"B": _advisory("B", "part", None, aliases=("A",))})
    assert _day(0, _audit(osv, [("part", "1")])) == "told"
    read, records = advisory_rows("en"), dict(osv.records)
    osv.records.clear()  # and the two ids are no longer known to be one notice
    assert _day(1, _audit(osv, [("part", "1")])) == "quiet"
    assert advisory_rows("en")[0]["text"] == read[0]["text"] and "No fixed version" in read[0]["text"]
    osv.records.update(records, B=_advisory("B", "part", "2", aliases=("A",)))
    assert _day(2, _audit(osv, [("part", "1")])) == "told"  # the fix Kazma promised to tell
    assert "A fixed version is released: 2" in send.call_args.args[2] and send.call_count == 2


def test_a_fix_is_told_under_the_notices_other_id(notices, monkeypatch):
    monkeypatch.setattr(watch, "_send", send := Mock(return_value=True))
    osv = FakeOSV({("part", "1"): ["A", "B"]}, {"A": _advisory("A", "part", None, aliases=("B",))})
    assert _day(0, _audit(osv, [("part", "1")])) == "told"
    osv.affected[("part", "1")], osv.records = ["B"], {"B": _advisory("B", "part", "2")}
    assert _day(1, _audit(osv, [("part", "1")])) == "told"
    assert "A fixed version is released: 2" in send.call_args.args[2]


def test_unread_beside_an_unfixed_notice(notices, monkeypatch):
    monkeypatch.setattr(watch, "_send", send := Mock(return_value=True))
    osv = FakeOSV({("part", "1"): ["A", "B"]}, {"B": _advisory("B", "part", None)})
    assert _day(0, _audit(osv, [("part", "1")])) == "told"
    osv.affected[("part", "1")] = ["A"]
    osv.records["A"] = _advisory("A", "part", "2")
    assert _day(1, _audit(osv, [("part", "1")])) == "quiet"
    assert not watch.open_advisories()[0]["fix_released_at"]
    send.assert_called_once()


def test_all_details_in_order():
    ids = [str(i) for i in reversed(range(250))]
    osv = FakeOSV({("part", "1"): ids}, {i: _advisory(i, "part", "2") for i in ids})
    seen = []
    handle = osv.handler

    def track(request):
        if request.method == "GET":
            seen.append(request.url.path.split("/")[-1])
        return handle(request)

    osv.handler = track
    report = _audit(osv, [("part", "1")])
    assert len(seen) == 250 and seen == ids
    assert all(v.details_read for v in report.vulnerabilities)


async def test_detail_deadline(monkeypatch):
    started = []

    async def get(url):
        started.append(url)
        if len(started) > 1:
            await asyncio.sleep(0.5)
        return Mock(json=lambda: {"summary": "read"})

    monkeypatch.setattr(scanner, "_TIMEOUT_S", 0.02)
    records = await scanner._details(Mock(get=get), list("ABCDEFGHIJK"))
    assert list(records) == ["A"] and len(started) == 9


@pytest.mark.parametrize("held", [False, True])
def test_deferred_alerts(notices, monkeypatch, caplog, held):
    report = scanner.DependencyReport(1, [scanner.Vulnerability("part", "1", "A")])
    monkeypatch.setattr(ops_alerts, "ops_alerts_enabled", lambda: held)
    monkeypatch.setattr(ops_alerts, "_held_by", lambda key: "guard" if held else "")
    caplog.set_level("WARNING", logger="kazma_core")  # a held alert's own line is INFO
    results = [_day(i, report) for i in range(3)]
    assert results == ["quiet"] * 3 and not caplog.records and not notices["told"]
    monkeypatch.setattr(ops_alerts, "ops_alerts_enabled", lambda: True)
    monkeypatch.setattr(ops_alerts, "_held_by", lambda key: "")
    send = Mock(side_effect=lambda *a, **kw: kw["on_delivery"](True) or True)
    monkeypatch.setattr(ops_alerts, "alert", send)
    assert _day(3, report) == "told" and _day(4, report) == "quiet"
    send.assert_called_once()
    solved = scanner.DependencyReport(1, asked={"part": "2"})
    with monkeypatch.context() as patch:
        patch.setattr(ops_alerts, "ops_alerts_enabled", lambda: False)
        patch.setattr(ops_alerts, "alert", lambda *a, **kw: False)
        assert _day(5, solved) == "quiet" and not caplog.records
    assert _day(6, solved) == "told" and _day(7, solved) == "quiet"
    assert send.call_count == 2 and send.call_args.args[0] == "security.advisories_solved"


@pytest.mark.parametrize("proto,imap,pop,selected", [
    ("imap", "", "", ""), ("pop", "i", "", ""), ("", "i", "", "imap"),
    ("pop", "", "p", "pop"), ("", "i", "p", "imap"), ("pop", "i", "p", "pop"),
    ("imap", "", "p", "pop"),
])
def test_mail_host(monkeypatch, proto, imap, pop, selected):
    env = dict(EMAIL_PROTOCOL=proto, EMAIL_IMAP_HOST=imap, EMAIL_POP_HOST=pop,
               EMAIL_ADDRESS="me@example.test", EMAIL_PASSWORD="fake")
    monkeypatch.setattr(credentials, "account_env", lambda key, default="": env.get(key, default))
    monkeypatch.setattr(credentials, "vault_retrieve", lambda key: "")
    monkeypatch.setattr(credentials, "list_account_aliases", list)
    status = credentials.status_summary()
    assert (status["imap_configured"], status["pop_configured"]) == (selected == "imap", selected == "pop")
    assert status["generic_protocol"] == (proto or selected)
    assert accounts._main_addresses().get("me@example.test", "") == selected


@pytest.mark.parametrize("stage,error", [
    ("setup", RuntimeError), ("setup", asyncio.CancelledError), ("pragmas", OSError), ("close", asyncio.CancelledError),
])
async def test_saver_cleanup(monkeypatch, tmp_path, stage, error):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    path = str(tmp_path / "steps.db")
    conn = shared.aiosqlite.connect(path)
    original_close = conn.close

    async def cleanup():
        await original_close()
        if stage == "close":
            raise OSError("secondary")

    close = AsyncMock(wraps=cleanup)
    monkeypatch.setattr(conn, "close", close)
    monkeypatch.setattr(shared.aiosqlite, "connect", lambda key: conn)
    failure = AsyncMock(side_effect=error("interrupted"))
    if stage != "pragmas":
        monkeypatch.setattr(AsyncSqliteSaver, "setup", failure)
    else:
        monkeypatch.setattr(shared, "apply_sqlite_pragmas_async", failure)
    try:
        with pytest.raises(error, match="interrupted"):
            await shared.get_shared_sqlite_saver(path)
        assert close.await_count == 1 and conn._connection is None
        worker = getattr(conn, "_thread", conn)
        await asyncio.to_thread(worker.join, 2)
        assert not worker.is_alive()
    finally:
        await original_close()


async def test_saver_reuse(tmp_path):
    path = str(tmp_path / "shared.db")
    saver = await shared.get_shared_sqlite_saver(path)
    assert await shared.get_shared_sqlite_saver(path) is saver and saver.conn._connection is not None
    await shared.release_shared_checkpoints(path)
    assert saver.conn._connection is None
