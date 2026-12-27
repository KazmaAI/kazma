"""Worker tool windows, including rereads through the duplicate-call guard."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.safety.prompt_fence import fence_untrusted, observation_text
from kazma_core.swarm.middleware import ToolHistory, TruncationMiddleware
from kazma_core.swarm.worker import InProcessWorker
from kazma_core.tools.read_url import _slice_window


@pytest.mark.asyncio
async def test_worker_windows(monkeypatch):
    page = "".join(f"{i:04}researchبحث!" for i in range(3000))[:40000]
    assert len(page) == 40000
    url = "https://example.invalid/page"
    windows = [
        "Acquisition: local HTTP\n" + fence_untrusted(_slice_window(page, offset=i, max_chars=16000), source=f"web:{url}")
        for i in (0, 16000, 32000)
    ]
    search = "".join(f"Result {i} " + "s" * 700 for i in range(10))
    search = fence_untrusted(search, source="web_search:books")
    assert len(search) <= 8000
    outputs = [*windows, search, *([windows[0]] * 12), page[:16000]]
    calls = [ToolCall(id=str(i), name="read_url", arguments={"url": url, "offset": i * 16000})
             for i in range(3)]
    calls.append(ToolCall(id="search", name="web_search", arguments={"query": "books"}))
    calls.extend(ToolCall(id=str(i), name="read_url", arguments={"url": url + str(i)})
                 for i in range(3, 15))
    calls.append(ToolCall(id="custom", name="new_reader", arguments={"offset": 0}))
    calls.append(ToolCall(id="again", name="read_url", arguments=calls[0].arguments))
    snapshots = []
    executed = []

    async def model(*args, messages, **kwargs):
        assert any("asks for a saved file" in m["content"] for m in messages if m["role"] == "system")
        snapshots.append([m["content"] for m in messages if m["role"] == "tool"])
        n = len(snapshots) - 1
        if n in (1, 2):
            marker = f"next offset={calls[n].arguments['offset']}"
            assert marker in snapshots[-1][-1]
        return LLMResponse(content="done", tool_calls=calls[n:n + 1])

    async def execute(*args):
        executed.append(args[-1])
        return {"content": outputs[len(executed) - 1], "is_error": False}

    registry = MagicMock()
    registry.get_tool_definitions.return_value = [
        {"function": {"name": "read_url_to_file"}},
        {"function": {"name": "new_reader", "parameters": {"properties": {"offset": {}}}}},
        {"function": {"name": "read_url", "parameters": {"properties": {"offset": {}}}}}
    ]
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", MagicMock())
    monkeypatch.setattr("kazma_core.models.selection.select_provider_for_task", lambda *a: None)
    monkeypatch.setattr("kazma_core.swarm.worker.worker_iteration_budget", lambda *a: 20)
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", model)
    registry.execute = execute
    result = await InProcessWorker(name="reader", role="researcher").dispatch("Read")
    assert result["status"] == "success", result["error"]
    assert len(snapshots) == len(calls) + 1
    assert snapshots[3] == windows
    assert "".join(observation_text(w).split("\n\n", 1)[1] for w in snapshots[3]) == page
    assert snapshots[4][-1] == search
    for i, snapshot in enumerate(snapshots[1:], 1):
        assert sum(map(len, snapshot)) < 60000
        assert snapshot[-2:] == (outputs + windows[:1])[:i][-2:]
    head = snapshots[-2][0]
    assert url in head and page[:500] in head and "read_url" in head and "again" in head
    assert all(snapshot[0] == head for snapshot in snapshots if snapshot and snapshot[0] != windows[0])
    assert len(executed) == len(outputs)


def test_cuts():
    for limit in (2000, 16000):
        trim = TruncationMiddleware(limit)
        raw = "x" * 30000
        assert trim.process("other", raw).output.startswith(raw[:limit] + "\n")
        assert len(trim.process("web_search", raw).output) <= 8000
        assert trim.process("new_reader", raw[:16000], paged=True).output == raw[:16000]
        window = fence_untrusted(_slice_window(raw, offset=200, max_chars=20000), source="web:test")
        cut = trim.process("crawl_page", window, paged=True).output
        assert "next offset=16200" in cut and "20200" not in cut
        assert observation_text(cut).split("\n\n", 1)[1] == raw[:16000]
        lines = "\n".join(f"{i}|" + "a" * 995 for i in range(100, 120))
        cut = trim.process("file_read", lines, paged=True).output
        assert "offset=116" in cut and "116|" not in cut


def test_heads_alone_can_fill_history():
    history = ToolHistory()
    batch = {"role": "assistant", "tool_calls": [{"id": i} for i in range(100)]}
    messages = [batch]
    for i in range(100):
        messages.append({"role": "tool", "tool_call_id": i, "content": "z" * 16000})
        history.add(messages, batch, f"reader:{i}")
    assert sum(len(m["content"]) for m in messages[1:]) < 60000
    assert [m["tool_call_id"] for m in messages[1:]] == [c["id"] for c in batch["tool_calls"]]
    assert messages[-2]["content"] == messages[-1]["content"] == "z" * 16000


def test_other_paging_units():
    trim = TruncationMiddleware()
    text = fence_untrusted("x" * 16000, source="document")
    window = text + "\n[Document continuation: next_offset=16200, total_chars=40000]"
    assert trim.process("document_read", window, paged=True, offset=200).output == window
    chunk = "[chunk 0/5 chars 0:4000 of 24000 next: chunk_index=1]\n\n"
    chunk += fence_untrusted("a" * 4000, source="research_chunk")
    assert trim.process("read_research_chunk", chunk).output == chunk
    rows = "| heading |\n|---|\n" + ("|" + "x" * 995 + "|\n") * 20
    emails = fence_untrusted(rows, source="email_list:INBOX") + "\n\nUse email_get."
    cut = trim.process("email_list", emails, paged=True, offset=5).output
    assert "offset=21" in cut
    posts = json.dumps({"recent_posts": ["x" * 1000] * 20, "next_offset": 25})
    cut = trim.process("x_status", posts, paged=True, offset=5).output
    assert "offset=20" in cut and "next_offset" not in cut
    long_chunk = "[chunk 1/2 chars 20000:40000 of 60000 next: chunk_index=2]\n\n"
    long_chunk += fence_untrusted("a" * 20000, source="research_chunk")
    cut = trim.process("read_research_chunk", long_chunk).output
    assert "chunk_index=72" in cut and "chunk_index=2" not in cut
