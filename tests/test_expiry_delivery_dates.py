from __future__ import annotations

import asyncio
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import chaos
from kazma_core.agent.tool_builtins.filesystem import register_filesystem_tools
from kazma_core.agent.tool_refusal import RefusedBeforeEffect
from kazma_core.agent.tool_registry import LocalToolRegistry
from kazma_core.safety import file_task
from kazma_core.tools import send_message as sm
from kazma_skills.native.arabic_bilingual_nlp.tools import _hijri_month_name, hijri_convert


async def test_expired_target_and_stop(monkeypatch):
    monkeypatch.setenv("KAZMA_CHAOS_ENABLED", "1")
    injector = chaos.FailureInjector()
    target = chaos.InjectionTarget.CACHE
    expired = chaos.FailureInjection(chaos.FailureType.ERROR, target, duration_seconds=-1)
    await injector.add_injection(expired)
    await injector.add_injection(chaos.FailureInjection(chaos.FailureType.ERROR, chaos.InjectionTarget.DATABASE))
    assert await asyncio.wait_for(injector.should_inject(target), 1) is None
    assert not injector.has_injections(target)
    assert expired.injection_id not in await injector.get_stats()
    assert await asyncio.wait_for(injector.stop_all(), 1) == 1


@pytest.fixture
def file_tool(monkeypatch, tmp_path):
    registry = LocalToolRegistry()
    register_filesystem_tools(registry)
    path = tmp_path / "notes.txt"
    path.write_bytes(b"notes")
    monkeypatch.setattr(file_task, "input_path", lambda *a, **kw: path)
    monkeypatch.setattr(sm, "get_current_platform", lambda: "telegram")
    monkeypatch.setattr(sm, "get_current_delivery_target", lambda: "telegram:77")
    return registry._tools["send_file"].func


async def test_file_refusal(file_tool, monkeypatch):
    send = AsyncMock(return_value=sm.SendResult.refused("over limit"))
    monkeypatch.setattr(sm, "send_file_message", send)
    with pytest.raises(RefusedBeforeEffect, match="notes.txt was not sent: Error: over limit"):
        await file_tool("notes.txt")
    send.assert_awaited_once()


async def test_attachment_read_failure(file_tool, monkeypatch):
    def unreadable(path):
        raise PermissionError("denied")

    backend = AsyncMock()
    monkeypatch.setitem(sm._message_backends, "telegram", backend)
    monkeypatch.setattr(sm, "_file_attachment", unreadable)
    with pytest.raises(RefusedBeforeEffect, match="not sent"):
        await file_tool("notes.txt")
    backend.assert_not_awaited()


@pytest.mark.parametrize("partial", [False, True])
async def test_unconfirmed_file(file_tool, monkeypatch, partial):
    receipt = sm.SendResult.uncertain("notes", partial=partial)
    send = AsyncMock(return_value=receipt)
    monkeypatch.setattr(sm, "send_file_message", send)
    assert await file_tool("notes.txt") == receipt
    send.assert_awaited_once()


async def test_dispatch_exception(file_tool, monkeypatch):
    from kazma_core.agent.effect_journal import tool_safe_reason

    send = AsyncMock(side_effect=TimeoutError("lost receipt from https://bot.invalid/send?token=hidden"))
    monkeypatch.setattr(sm, "send_file_message", send)
    answer = await file_tool("notes.txt")
    assert "could not confirm" in answer and "lost receipt" in answer and "hidden" not in answer
    assert tool_safe_reason({"content": answer})  # the person reads it too
    send.assert_awaited_once()


async def test_a_file_the_web_chat_cannot_copy(file_tool, monkeypatch):
    monkeypatch.setattr(sm, "get_current_platform", lambda: "web")
    monkeypatch.setattr("kazma_core.chat_files.web_chat_thread", lambda: "web-1")
    monkeypatch.setattr("kazma_core.chat_files.share_file", Mock(side_effect=OSError("no space at G:/private/notes")))
    with pytest.raises(RefusedBeforeEffect, match="could not share the file: no space") as refused:
        await file_tool("notes.txt")
    assert "private" not in str(refused.value)


@pytest.mark.parametrize("value, reason", [
    ("01-13-1447", "month"), ("01-00-1447", "month"), ("31-01-1447", "day"),
    ("00-01-1447", "day"), ("01-01-0000", "year"),
])
async def test_invalid_hijri(value, reason):
    answer = await hijri_convert(value, False)
    assert answer.startswith("Error:") and reason in answer, answer


async def test_day_30_of_a_month_the_table_ends_at_29():
    assert (await hijri_convert("30-02-1447", False))[:10] == (await hijri_convert("01-03-1447", False))[:10]


async def test_hijri_epoch_and_cycle():
    epoch = date(622, 7, 19)
    assert (await hijri_convert("0622-07-19")).startswith("1 محرم 1 هـ")
    assert (await hijri_convert("01-01-0001", False)).startswith("0622-07-19 ")
    months = {_hijri_month_name(i): i for i in range(1, 13)}
    for offset in range(10631):
        iso = (epoch + timedelta(days=offset)).isoformat()
        day, rest = (await hijri_convert(iso)).split(" ", 1)
        name, year = rest.split(" هـ")[0].rsplit(" ", 1)
        value = f"{int(day):02}-{months[name]:02}-{int(year):04}"
        assert (await hijri_convert(value, False)).startswith(iso + " "), value
