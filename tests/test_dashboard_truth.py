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
    for ram, failed, expected in [(91, True, 2), (89, False, 1), (67, False, 0), (92, True, 2)]:
        checks = iter([False, False])
        monkeypatch.setattr(shutdown, "is_shutting_down", lambda checks=checks: next(checks, True))
        monkeypatch.setattr(psutil, "virtual_memory", lambda ram=ram: SimpleNamespace(percent=ram))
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
