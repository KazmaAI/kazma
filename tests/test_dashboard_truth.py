"""Dashboard counts, recovery and request ordering."""
from __future__ import annotations

import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kazma_core.runs.contract import Run, RunState


def _early_request(html: str) -> bool:
    from tests.test_scripts_have_no_english import lex, matching

    requests = {"fetch", "kazmaGetJson", "kazmaSave", "XMLHttpRequest", "EventSource", "WebSocket"}
    for block in re.split(r"{%-?\s*block\s+content\b", html)[1:]:
        content = re.split(r"{%-?\s*endblock\b", block, 1)[0]
        for script in re.split(r"<script\b[^>]*>", content, flags=re.I)[1:]:
            body = script.partition("</script>")[0]
            tokens = lex(body)
            # A standalone factory declaration (e.g. an Alpine component)
            # does nothing at parse time. An invocation after it still counts.
            if len(tokens) > 4 and tokens[0].text == "function" and tokens[2].text == "(":
                start = matching(tokens, 2) + 1
                if start < len(tokens) and tokens[start].text == "{" and matching(tokens, start) == len(tokens) - 1:
                    continue
            if any(a.text in requests and b.text == "(" for a, b in zip(tokens, tokens[1:])):
                return True
    return False


def test_content_waits_for_space_scope():
    assert _early_request("{% block content %}<script>(()=>fetch('/x'))()</script>{% endblock %}")
    factory = "function app() { fetch('/data') }"
    assert not _early_request("{% block content %}<script>" + factory + "</script>{% endblock %}")
    assert _early_request("{% block content %}<script>" + factory + " app()</script>{% endblock %}")
    root = Path(__file__).resolve().parents[1] / "kazma-ui/kazma_ui/templates"
    pages = list(root.rglob("*.html"))
    assert root / "dashboard.html" in pages
    assert not [p.relative_to(root) for p in pages if _early_request(p.read_text("utf-8"))]


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_only_acquisition_problems(monkeypatch, lang):
    from kazma_core.observability.open_problems import _acquisition
    from kazma_core.web_acquire import monitor

    problems = ["partial", "failed", "cancelled", "interrupted", "unavailable"]
    states = ["completed", "done", "resumed", *problems]
    titles = {s: monitor._LABELS[s][lang == "ar"] if s != "unavailable" else s for s in states}
    rows = [{"status": s, "severity": monitor._severity(s), "title": titles[s]} for s in states]
    monkeypatch.setattr(monitor, "recent_alerts", lambda language: rows)
    assert [p.title for p in _acquisition(lang)] == [titles[s] for s in problems]
    assert [r["status"] for r in rows] == states


def test_healthy_notices_stay_in_bell_only(monkeypatch):
    from kazma_core.observability.alerts import AlertDispatcher
    from kazma_core.observability.open_problems import _alerts

    monkeypatch.setattr(AlertDispatcher, "_recent_alerts", [])
    for status in ("ACTIVE", "OK", "DEGRADED"):
        AlertDispatcher.post_banner(subsystem="test-" + status, title=status, status=status, reason="")
    assert [p.title for p in _alerts("en")] == ["DEGRADED"]
    assert len(AlertDispatcher.get_recent_alerts()) == 3


@pytest.mark.asyncio
async def test_watchdog_recovery_and_recurrence(monkeypatch):
    import psutil

    from kazma_core import shutdown
    from kazma_core.memory import health
    from kazma_core.observability.alerts import AlertDispatcher as dispatcher
    from kazma_core.observability.alerts import _health_check_loop

    monkeypatch.setattr(dispatcher, "_initialized", True)
    monkeypatch.setattr(dispatcher, "_channels", [])
    monkeypatch.setattr(dispatcher, "_recent_alerts", [])
    monkeypatch.setattr(dispatcher, "_last_dispatch", {})
    await dispatcher.trigger_system_alert("Memory", "ACTIVE", "activated")
    for ram, failed, expected in [(91, True, 2), (89, False, 1), (None, False, 1), (67, False, 0), (92, True, 2)]:
        checks = iter([False, False])
        monkeypatch.setattr(shutdown, "is_shutting_down", lambda checks=checks: next(checks, True))
        def reading(value=ram):
            if value is None:
                raise OSError("no reading")
            return SimpleNamespace(percent=value)

        monkeypatch.setattr(psutil, "virtual_memory", reading)
        monkeypatch.setattr(health, "recall_degraded", lambda failed=failed: {
            "fail_count": int(failed), "last_failure_epoch": time.time()})
        await _health_check_loop(0)
        rows = dispatcher.get_recent_alerts()
        assert [a.status for a in rows] == ["ACTIVE"] + ["DEGRADED"] * expected
        if expected == 1:
            assert "RAM" in rows[-1].reason


@pytest.mark.parametrize("lang,word,count", [("en", "Waiting for you", "1 need attention, 0 active"),
                                            ("ar", "بانتظارك", "1 تحتاج انتباهك, 0 جارية")])
def test_waiting_needs_attention(lang, word, count):
    from kazma_core.runs.text import format_listing
    from kazma_ui.runs_api import _run_view

    for kind in ("chat_task", "chat_turn", "x_post"):
        run = Run("id", kind, "task", "title", RunState.WAITING_HUMAN, "waiting")
        view = _run_view(run, lang)
        assert view["state_label"] == word
        assert view["attention"]
        assert count in format_listing([run], {}, lang=lang)


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_research_restarts(lang, tmp_path, monkeypatch):
    from kazma_core import config_store
    from kazma_core.observability import ops_alerts, open_problems
    from kazma_core.tools import research_session as sessions
    from kazma_core.web_acquire import monitor

    monkeypatch.setattr(sessions, "_db_path", lambda: tmp_path / "research.db")
    monkeypatch.setattr(ops_alerts, "alert", lambda *a, **kw: True)
    store = config_store.ConfigStore(str(tmp_path / "monitor.db"))
    monkeypatch.setattr(config_store, "get_config_store", lambda: store)
    try:
        monitor.tick()
        meta = {"workspace": str(tmp_path), "durable_job_id": "local"}
        good, bad, other = [sessions.create_session(name, meta=meta).id for name in ("good", "bad", "other")]
        for sid in (good, bad, other):
            sessions.update_session(sid, status="interrupted" if sid != other else "error")
        monitor.tick()
        for sid in (good, bad):
            sessions._claim_session(sid, sessions._process_owner(), tmp_path)
            assert sessions.update_session(sid, status="running").status == "running"
        monitor.tick()
        assert [p.link for p in open_problems._acquisition(lang)] == ["/research?session=" + other]
        unknown = [dict(row, job_status=None) for row in monitor.recent_alerts(lang)]
        with monkeypatch.context() as no_record:  # the monitor has no word on the job: keep the problem
            no_record.setattr(monitor, "recent_alerts", lambda _lang: unknown)
            assert "/research?session=" + good in [p.link for p in open_problems._acquisition(lang)]
        sessions.update_session(bad, status="interrupted")  # cut off a second time: listed once
        monitor.tick()
        assert [p.link for p in open_problems._acquisition(lang)].count("/research?session=" + bad) == 1
        sessions._claim_session(bad, sessions._process_owner(), tmp_path)
        sessions.update_session(good, status="done")
        sessions.update_session(bad, status="running")
        sessions.update_session(bad, status="error")
        monitor.tick()
        assert sorted(p.link for p in open_problems._acquisition(lang)) == sorted(
            "/research?session=" + sid for sid in (bad, other))
        assert sum(r["status"] == "interrupted" for r in monitor.recent_alerts(lang)) == 3
    finally:
        store.close()


@pytest.mark.parametrize("lang", ["en", "ar"])
async def test_dismissed_then_waiting(lang, monkeypatch):
    from kazma_core.runs import registry, text
    from kazma_ui.runs_api import _run_view

    turn = Run("turn", "chat_turn", "a", "title", RunState.WAITING_HUMAN, "awaiting_approval")
    monkeypatch.setattr(registry, "_decided_keys", lambda: {("turn", "stalled", "")})
    runs = await registry._mark_handled([turn])
    view = _run_view(runs[0], lang)
    assert view["attention"] and not view["handled"]
    listing = text.format_listing(runs, {}, lang=lang)
    assert "(1 " in listing and view["state_label"] in listing
    assert ("dealt with" if lang == "en" else "تم التعامل معه") not in listing


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_shared_approval(lang):
    from dataclasses import replace

    from kazma_core.runs.adapters.chat_task import ADAPTER
    from kazma_core.spaces.scope import OWNER_SPACE_ID
    from kazma_core.runs.text import format_listing
    from kazma_ui import runs_api

    runs = []
    for count, chat in enumerate(("a", "b"), 1):
        task = ADAPTER._to_run(SimpleNamespace(task_id=chat, thread_id=chat, task_state="waiting",
            waiting_on={"kind": "approval"}, task_created_at=1, updated_at=2, goal="plan", steps=[],
            spend={}, stop_gen=0, tenant_id="", asker=""))
        runs.extend([task, Run(chat, "chat_turn", chat, "turn", RunState.WAITING_HUMAN, "awaiting_approval")])
        assert f"({count} " in format_listing(runs, {}, lang=lang)
        data = runs_api._runs_view(runs, lang)
        assert data["attention_count"] == count and len(data["runs"]) == count * 2
    for change, expected in [({"space": OWNER_SPACE_ID}, 1), ({"space": "other"}, 2), ({"waiting_approval": False}, 2)]:
        assert runs_api._runs_view([replace(task, **change), runs[-1]], lang)["attention_count"] == expected
