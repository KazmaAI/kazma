from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.parametrize("word", ["help", "status", "HELP", "STATUS"])
async def test_research_control_never_starts_a_search(monkeypatch, word):
    from kazma_gateway.agent_handler import commands
    from kazma_core.tools import research_session

    start = AsyncMock(side_effect=AssertionError("control started research"))
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(commands, "_send_model_reply", send)
    monkeypatch.setattr(research_session, "start_deep_research", start)
    monkeypatch.setattr(research_session, "list_sessions", lambda **kw: [])
    assert await commands._try_research_command(SimpleNamespace(text="/research " + word), None, None, "id")
    start.assert_not_awaited()
    send.assert_awaited_once()
    assert ("deep <" if word.lower() == "help" else "research") in send.call_args.args[4].lower()
