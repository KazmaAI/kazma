from __future__ import annotations

import asyncio
import errno
import os
import shutil
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from kazma_core import chaos, chat_files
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


#: As Windows and a web client write them: the usual masks know neither.
_PRIVATE = [PermissionError(errno.EACCES, "denied", r"C:\Users\someone\private notes\pay.xlsx"),
            OSError(errno.ENOSPC, r"\\nas01\private\notes at 10.0.0.7"),
            OSError(r"read only at C:\private\notes"), TimeoutError("https://hooks.invalid/private/k3y9?sig=private")]


@pytest.mark.parametrize("error", _PRIVATE)
async def test_dispatch_exception(file_tool, monkeypatch, error):
    from kazma_core.agent.effect_journal import tool_safe_reason

    send = AsyncMock(side_effect=error)
    monkeypatch.setattr(sm, "send_file_message", send)
    answer = await file_tool("notes.txt")
    assert "could not confirm" in answer and (not error.errno or os.strerror(error.errno) in answer)
    assert tool_safe_reason({"content": answer})  # the person reads it too
    assert not any(part in answer for part in ("private", "someone", "nas01", "10.0", "hooks", "k3y9"))
    send.assert_awaited_once()


@pytest.mark.parametrize("fails", ["copyfile", "_write_record"])
async def test_a_file_the_web_chat_cannot_copy(file_tool, monkeypatch, tmp_path, fails):
    shared = tmp_path / "shared"
    copy = shutil.copyfile

    def half(src, target, **_):
        copy(src, target)
        raise _PRIVATE[1]

    monkeypatch.setattr(sm, "get_current_platform", lambda: "web")
    monkeypatch.setattr(chat_files, "web_chat_thread", lambda: "web-1")
    monkeypatch.setattr(chat_files, "_shared_dir", lambda: shared)
    monkeypatch.setattr(*((chat_files.shutil, fails, half) if fails == "copyfile"
                          else (chat_files, fails, Mock(side_effect=_PRIVATE[1]))))
    with pytest.raises(RefusedBeforeEffect, match="could not share the file") as refused:
        await file_tool("notes.txt")
    assert type(refused.value) is RefusedBeforeEffect and "nas01" not in str(refused.value)
    assert os.strerror(errno.ENOSPC) in str(refused.value) and not list(shared.iterdir())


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
