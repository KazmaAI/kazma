"""Ended YOLO windows are removed on the maintenance cadence, whatever chat they belong to.

``yolo_status`` removed an ended window only when its own chat asked again, so
the windows of chats nobody reopened stayed in the settings for good: 90 on the
live install on 2026-09-28, one of them a pre-TTL ``true`` in the ``general``
category that still counted as active. ``purge_expired_yolo`` runs every 15
minutes (``worker_bootstrap._MAINTENANCE_SWEEPS``). Runs on the real settings
store (the test data folder), so the categories are the ones the writers use.
"""

from __future__ import annotations

import time
import uuid

import pytest

from kazma_core.config_store import get_config_store
from kazma_core.memory import worker_bootstrap as wb
from kazma_core.safety.hitl import yolo_holds
from kazma_core.safety.yolo import enable_yolo, is_yolo_active, purge_expired_yolo


@pytest.fixture
def threads():
    """Unique chat ids, their rows removed afterwards whatever happened."""
    made: list[str] = []

    def new() -> str:
        made.append(f"sweep-{uuid.uuid4().hex[:8]}")
        return made[-1]

    yield new
    cs = get_config_store()
    for tid in made:
        cs.delete(f"yolo.{tid}")


def _held(tid: str) -> bool:
    return get_config_store().get(f"yolo.{tid}") is not None


def test_ended_windows_go_and_live_ones_stay(threads):
    cs = get_config_store()
    ended, live, no_end, legacy, disabled = (threads() for _ in range(5))
    enable_yolo(ended, actor="test", force=True, ttl_seconds=60)
    enable_yolo(live, actor="test", force=True, ttl_seconds=3600)
    enable_yolo(no_end, actor="test", force=True, ttl_seconds=0)  # TTL off: no end, on purpose
    cs.set(f"yolo.{legacy}", True)  # the pre-TTL writer: default category "general"
    cs.set(f"yolo.{disabled}", {"enabled": False}, category="safety")

    # Nobody asks about these chats again: without the sweep they all stay.
    later = time.time() + 120
    assert all(_held(t) for t in (ended, live, no_end, legacy, disabled))

    assert purge_expired_yolo(now=later) == 3
    assert not _held(ended) and not _held(legacy) and not _held(disabled)
    assert _held(live) and _held(no_end)
    assert is_yolo_active(live) and is_yolo_active(no_end)


def test_a_window_is_not_removed_before_it_ends(threads):
    """Negative control: the sweep must never cut a running window short."""
    tid = threads()
    enable_yolo(tid, actor="test", force=True, ttl_seconds=600)
    assert purge_expired_yolo(now=time.time() + 60) == 0
    assert is_yolo_active(tid)


@pytest.mark.parametrize("switch", [{"KAZMA_ALLOW_YOLO": "0"}, {"KAZMA_ALLOW_YOLO": "off"}, {"KAZMA_PRODUCTION": "1"}],
                         ids=["zero", "off", "production"])
@pytest.mark.parametrize("seconds", [3600, 0], ids=["an hour", "no end"])
def test_an_open_window_ends_where_yolo_is_switched_off(threads, monkeypatch, caplog, switch, seconds):
    """Whoever switches YOLO off means now, whatever end the window had."""
    for name in ("KAZMA_ALLOW_YOLO", "KAZMA_PRODUCTION"):
        monkeypatch.delenv(name, raising=False)
    asked, forgotten = threads(), threads()
    for tid in (asked, forgotten):
        enable_yolo(tid, actor="test", ttl_seconds=seconds)
        assert is_yolo_active(tid) and yolo_holds(tid)
    for name, value in switch.items():
        monkeypatch.setenv(name, value)
    caplog.clear()
    with caplog.at_level("WARNING", logger="kazma_core.safety.yolo"):
        assert not yolo_holds(asked) and not is_yolo_active(asked)
        assert not _held(asked) and _held(forgotten)
        # A chat nobody opens again: the sweep ends its window.
        assert purge_expired_yolo() >= 1 and not _held(forgotten)
    # Each end is said once, in the words the daily digest reads.
    said = [r.getMessage() for r in caplog.records]
    for tid in (asked, forgotten):
        assert said.count(f"[SECURITY] YOLO DISABLED thread={tid} actor=policy") == 1
    # Allowed again: the ended windows stay ended.
    for name in switch:
        monkeypatch.delenv(name)
    assert not is_yolo_active(asked) and not is_yolo_active(forgotten)


def test_only_a_window_the_switch_ended_is_said(threads, monkeypatch, caplog):
    """A window that was over before is removed without the line, and with
    Spaces the line names the chat, not the person the window was for."""
    cs = get_config_store()
    over, disabled, chat = threads(), threads(), threads()
    enable_yolo(over, actor="test", ttl_seconds=60)
    cs.set(f"yolo.{over}", {**cs.get(f"yolo.{over}"), "expires_at": time.time() - 5}, category="safety")
    cs.set(f"yolo.{disabled}", {"enabled": False}, category="safety")
    enable_yolo(chat, actor="test", ttl_seconds=0)
    member = f"{chat}~sara"
    cs.set(f"yolo.{member}", cs.get(f"yolo.{chat}"), category="safety")
    cs.delete(f"yolo.{chat}")
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "0")
    caplog.clear()
    with caplog.at_level("WARNING", logger="kazma_core.safety.yolo"):
        assert not is_yolo_active(over) and not is_yolo_active(disabled)
        purge_expired_yolo()
    assert not any(_held(tid) for tid in (over, disabled, member))
    said = [m for m in (r.getMessage() for r in caplog.records) if "YOLO DISABLED" in m]
    assert not [m for m in said if over in m or disabled in m]
    assert [m for m in said if chat in m] == [f"[SECURITY] YOLO DISABLED thread={chat} actor=policy"]


def test_production_with_yolo_allowed_keeps_the_window(threads, monkeypatch):
    monkeypatch.setenv("KAZMA_PRODUCTION", "1")
    monkeypatch.setenv("KAZMA_ALLOW_YOLO", "1")
    tid = threads()
    enable_yolo(tid, actor="test", ttl_seconds=3600)
    purge_expired_yolo()
    assert yolo_holds(tid)


def test_the_sweep_runs_on_the_maintenance_cadence():
    assert ("ended YOLO windows", wb._purge_ended_yolo) in wb._MAINTENANCE_SWEEPS
    labels = [label for label, _ in wb._MAINTENANCE_SWEEPS]
    assert labels[-1] == "knowledge vector repair", "the knowledge repair stays last"
