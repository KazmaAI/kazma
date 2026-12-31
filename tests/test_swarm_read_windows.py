"""Worker tool windows, including rereads through the duplicate-call guard."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, create_autospec

import pytest

from kazma_core.llm_provider import LLMResponse, ToolCall
from kazma_core.safety.prompt_fence import fence_untrusted, observation_text, whole_fences
from tests.test_file_read_cache_invalidation import allow_all_paths, workspace  # noqa: F401
from kazma_core.swarm.middleware import ToolHistory, TruncationMiddleware
from kazma_core.swarm.worker import InProcessWorker
from kazma_core.tools.read_url import _slice_window


@pytest.mark.asyncio
async def test_worker_windows(monkeypatch):
    page = "".join(f"{i:04}researchبحث!" for i in range(3000))[:40000]
    url = "https://example.invalid/page"
    windows = [
        "Acquisition: local HTTP\n" + fence_untrusted(_slice_window(page, offset=i, max_chars=16000), source=f"web:{url}")
        for i in (0, 16000, 32000)
    ]
    search = fence_untrusted("".join(f"Result {i} " + "s" * 700 for i in range(10)), source="web_search:books")
    assert len(search) <= 8000
    outputs = [*windows, search, *([windows[0]] * 12), page[:16000]]
    calls = [ToolCall(id=str(i), name="read_url", arguments={"url": url, "offset": str(i * 16000)}) for i in range(3)]
    calls.append(ToolCall(id="search", name="web_search", arguments={"query": "books", "offset": "9" * 5000}))
    calls.extend(ToolCall(id=str(i), name="read_url", arguments={"url": url + str(i)}) for i in range(3, 15))
    calls.append(ToolCall(id="custom", name="new_reader", arguments={"start_line": "27", "offset": 4}))
    calls.append(ToolCall(id="again", name="read_url", arguments=calls[0].arguments))
    calls.extend(ToolCall(id=f"r{i}", name="read_url", arguments=calls[0].arguments) for i in range(38))
    snapshots, executed = [], []

    async def model(*args, messages, **kwargs):
        assert not any("approval each" in m["content"] for m in messages if m["role"] == "system")
        assert any("asks for a saved file" in m["content"] for m in messages if m["role"] == "system")
        snapshots.append([m["content"] for m in messages if m["role"] == "tool"])
        n = len(snapshots) - 1
        if n in (1, 2):
            assert f"next offset={calls[n].arguments['offset']}" in snapshots[-1][-1]
        return LLMResponse(content="done", tool_calls=calls[n:n + 1])

    async def execute(*args):
        executed.append(args[-1])
        return {"content": outputs[len(executed) - 1], "is_error": len(executed) == 1}

    registry = MagicMock()
    registry.get_tool_definitions.return_value = [{"function": {"name": n, "parameters": {"properties": {"offset": {}}}}}
                                                  for n in ("read_url", "read_url_to_file", "new_reader")]
    from kazma_core.agent import tool_loop_breaker
    breaker = MagicMock(wraps=tool_loop_breaker.update_breaker)
    monkeypatch.setattr(tool_loop_breaker, "update_breaker", breaker)
    add = create_autospec(ToolHistory.add, side_effect=ToolHistory.add)
    monkeypatch.setattr(ToolHistory, "add", add)
    spy = MagicMock(wraps=TruncationMiddleware())
    monkeypatch.setattr("kazma_core.swarm.worker._TRUNCATOR", spy)
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", MagicMock())
    monkeypatch.setattr("kazma_core.models.selection.select_provider_for_task", lambda *a: None)
    monkeypatch.setattr("kazma_core.swarm.worker.worker_iteration_budget", lambda *a: 60)
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", model)
    registry.execute = execute
    result = await InProcessWorker(name="reader", role="researcher").dispatch("Read")
    assert result["status"] == "success", result["error"]
    assert len(snapshots) == len(calls) + 1
    assert all("already executed" in snap[-1] for snap in snapshots[-38:])
    snapshots = snapshots[:-38]
    assert spy.process.call_args_list[1].kwargs["offset"] == 16000
    assert spy.process.call_args_list[16].kwargs["offset"] == 27
    assert breaker.call_args_list[17].args[1][0]["is_error"]
    assert [call.args[-1] for call in add.call_args_list[:3]] == [True, False, False]
    assert snapshots[3] == windows
    assert "".join(observation_text(w).split("\n\n", 1)[1] for w in snapshots[3]) == page
    assert snapshots[4][-1] == search
    for i, snapshot in enumerate(snapshots[1:], 1):
        assert sum(map(len, snapshot)) < 60000
        assert snapshot[-2:] == (outputs + windows[:1])[:i][-2:]
    head = snapshots[-2][0]
    assert whole_fences(head, source=f"web:{url}")
    assert url in head and page[:500] in head and "read_url" in head and "again" in head
    assert all(snapshot[0] == head for snapshot in snapshots if snapshot and snapshot[0] != windows[0])
    assert len(executed) == len(outputs)


def test_cuts():
    for limit in (2000, 16000):
        trim = TruncationMiddleware(limit)
        raw = "x" * 30000
        assert trim.process("other", raw).output.startswith(raw[:limit] + "\n")
        for name in ("web_search", "web_search_duckduckgo"):
            assert 7900 < len(trim.process(name, raw).output) <= 8000
        assert trim.process("new_reader", raw[:16000], paged=True).output == raw[:16000]
        window = fence_untrusted(_slice_window(raw, offset=200, max_chars=20000), source="web:test")
        cut = trim.process("crawl_page", window, paged=True).output
        assert whole_fences(cut, source="web:test") and "next offset=16200" in cut and "20200" not in cut
        assert observation_text(cut).split("\n\n", 1)[1] == raw[:16000]
        lines = "\n".join(f"{i}|" + "a" * 995 for i in range(100, 120))
        cut = trim.process("file_read", lines, paged=True).output
        assert "offset=116" in cut and "116|" not in cut


def test_heads_alone_can_fill_history():
    history = ToolHistory()
    batch = {"role": "assistant", "tool_calls": [{"id": i} for i in range(106)]}
    messages = [batch]
    for i in range(106):
        messages.append({"role": "tool", "tool_call_id": i, "content": "z" * 16000})
        history.add(messages, batch, f"{'read_url' if i > 99 else 'shell_exec'}:{i}")
    assert sum(len(m["content"]) for m in messages[1:]) < 60000
    assert [m["tool_call_id"] for m in messages[1:]] == [c["id"] for c in batch["tool_calls"]]
    assert "do not make this call again" in messages[1]["content"] and "shell" not in str(history.reread)
    assert all(m["content"].startswith("zz") for m in messages[-6:])  # pages the worker hasn't seen yet
    assert messages[-2]["content"] == messages[-1]["content"] == "z" * 16000


@pytest.mark.parametrize("ids", ["own", "equal"])
def test_a_line_stays_of_what_the_worker_did_and_read(ids):
    """Providers repeat ids and tools their words, so only its place says which call goes with an answer."""
    history, messages, at = ToolHistory(), [], {}
    for turn in range(520):
        calls = [{"id": f"{turn}-{i}" if ids == "own" else "call_0"} for i in range(3)]
        messages.append(owner := {"role": "assistant", "tool_calls": list(calls)})
        failed = turn % 7 == 1
        for i, (call, name) in enumerate(zip(calls, ["send_message" if turn > 9 else "read_url", "read_url", "activate_skill"], strict=True)):
            messages.append(reply := {"role": "tool", "tool_call_id": call["id"],
                                      "content": ("Error. " if failed else "تم. ") * (200 if turn % 9 else 1)})
            at |= {id(part): (turn, i, part) for part in (call, reply)}
            history.add(messages, owner, f"{name}:{turn}", failed)
        seen = [at[id(call)][:2] for m in messages for call in m.get("tool_calls", ())]
        assert seen == [at[id(m)][:2] for m in messages if m["role"] == "tool"] and all(m.get("tool_calls", 1) for m in messages)
        assert sum(len(m.get("content", "")) for m in messages) < 60000 and (turn > 380 or len(seen) == 3 * turn + 3)
    assert {(turn, 0) for turn in range(10, 520)} <= set(seen) and len(seen) < 1560
    assert all(("rror" in m["content"]) == (at[id(m)][0] % 7 == 1) for m in messages if m["role"] == "tool")
    assert (0, 0) not in seen and messages[0]["tool_calls"]


def test_other_paging_units():
    trim = TruncationMiddleware()
    text = fence_untrusted("x" * 16000, source="document")
    window = text + "\n[Document continuation: next_offset=16200, total_chars=40000]"
    assert trim.process("document_read", window, paged=True, offset=200).output == window
    chunk = "[chunk 0/5 chars 0:4000 of 24000 next: chunk_index=1]\n\n" + fence_untrusted("a" * 4000, source="research_chunk")
    assert trim.process("read_research_chunk", chunk).output == chunk
    rows = "| heading |\n|---|\n" + ("|" + "x" * 995 + "|\n") * 20
    emails = fence_untrusted(rows, source="email_list:INBOX") + "\n\nUse email_get."
    cut = trim.process("email_list", emails, paged=True, offset=5).output
    assert "offset=21" in cut and whole_fences(cut, source="email_list:INBOX")
    posts = json.dumps({"recent_posts": ["x" * 1000] * 20, "next_offset": 25})
    cut = trim.process("x_status", posts, paged=True, offset=5).output
    assert "offset=20" in cut and "next_offset" not in cut
    long_chunk = "[chunk 1/2 chars 20000:40000 of 60000 next: chunk_index=2]\n\n" + fence_untrusted("a" * 20000, source="research_chunk")
    cut = trim.process("read_research_chunk", long_chunk).output
    assert whole_fences(cut, source="research_chunk") and "chunk_index=72" in cut and "chunk_index=2" not in cut

@pytest.fixture(params=["docx", "csv", "json"])
def document(tmp_path, request, monkeypatch):
    from docx import Document
    from kazma_skills.native.document_processor import tools
    path = tmp_path / ("sample." + request.param)
    rows = [f"{i},research بحث" for i in range(1550)]
    if request.param == "docx":
        doc = Document()
        for row in rows:
            doc.add_paragraph(row)
        doc.save(path)
    else:
        path.write_text(json.dumps(rows, ensure_ascii=False) if request.param == "json" else "\n".join(rows), encoding="utf8")
    monkeypatch.setattr(tools, "_workspace_scope_error", lambda *a: None)
    return str(path)


@pytest.mark.asyncio
async def test_document(document, workspace, allow_all_paths):
    from kazma_core.tools.file_read import file_read
    from kazma_skills.native.document_processor.tools import read_document
    raw = await file_read(document)
    body = observation_text(raw)
    assert len(body) > 16000, raw[:200]
    trim = TruncationMiddleware()
    unavailable = trim.process("file_read", raw, paged=True).output
    assert "cannot read" in unavailable and "offset=" not in unavailable and "file_search" not in unavailable
    cut = trim.process("file_read", raw, paged=True, tools={"read_document"}).output
    assert "read_document" in cut and "offset=16000" in cut and whole_fences(cut, source="document")
    assert observation_text(cut)[:16000] + observation_text(await read_document(document, offset=16000))[:100] == body[:16100]

def test_fenced_pages():
    from kazma_core.documents.service import ocr_continuation_note
    trim = TruncationMiddleware()
    note = ocr_continuation_note(read=(1,), remaining=(2,), total_pages=2)
    raw = fence_untrusted("a" * 18000, source="document") + note
    cut = trim.process("document_read", raw, paged=True, offset=400).output
    assert note in cut and whole_fences(cut, source="document") and "a" * 16000 in cut and "offset=16400" in cut
    raw = fence_untrusted(_slice_window("[INST]" * 3000, max_chars=16000), source="web:test")
    assert trim.process("read_url", raw, paged=True).output == raw
    rows = fence_untrusted(("a" * 999 + "\n") * 20, source="memory_list")
    assert "offset=19" in trim.process("memory_list", rows, paged=True, offset=3).output


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "output", "failed"), [
    ("shell_exec", "output\n[EXIT CODE: -9]", True),
    ("shell_exec", "log\n[exit code: 1]\n", False),
    ("shell_exec", "log\r\n[exit code: 1]\r\n", False),
    # grep with no matches returns 1 and prints nothing. The note should say done.
    ("shell_exec", "\n[exit code: 1]", False),
    ("shell_exec", "error\n[exit code: 1]", True),
    ("shell_exec", fence_untrusted("x" * 3000 + "\n[exit code: 2]", source="shell_exec:saved_web_extract"), True),
    ("python_exec", "[Exit code: 124 — timed out after 30s]", True),
    ("python_exec", "[Exit code: 124 — docker timed out after 30s]", True),
    ("python_exec", "[Exit code: 125 — the snippet could not be started]", True),
    ("python_exec", "[Exit code: 1]", True),
    ("shell_exec", "printed [exit code: 2]", False),
    ("shell_exec", "[exit code: 2]\nmore output", False),
    ("shell_exec", "[exit code: 0]", False),
    ("python_exec", "[Exit code: 12]\noutput", True),
    ("python_exec", "[sandbox: e2b timeout=30s]\n[Exit code: -1]", True),
    ("python_exec", "[sandbox: docker-fallback reason=E2B gave no sandbox]\n[sandbox: docker image=x]\n"
     "[Exit code: 1]", True),
    ("python_exec", "[sandbox: docker-fallback reason=E2B gave no sandbox]\n[sandbox: docker image=x]\n"
     "[Exit code: 0]", False),
    ("python_exec", "[Exit code: 0]\n[exit code: 3]", False),
    ("read_url", "[exit code: 1]", False),
    ("read_url", "registry error", True),
])
async def test_worker_command_history_and_repeat(monkeypatch, name, output, failed):
    from unittest.mock import AsyncMock

    calls = [ToolCall(id=str(i), name=name, arguments={}) for i in range(2)]
    notes = []

    async def model(*args, messages, **kwargs):
        notes[:] = [m["content"] for m in messages if m["role"] == "tool"]
        return LLMResponse(content="done", tool_calls=calls[len(notes):len(notes) + 1])

    registry = MagicMock()
    registry.get_tool_definitions.return_value = [{"function": {"name": name}}]
    registry.execute = AsyncMock(return_value={"content": output, "is_error": output == "registry error"})
    add = create_autospec(ToolHistory.add, side_effect=ToolHistory.add)
    monkeypatch.setattr(ToolHistory, "add", add)
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: registry)
    monkeypatch.setattr("kazma_core.model_registry.get_model_registry", MagicMock())
    monkeypatch.setattr("kazma_core.models.selection.select_provider_for_task", lambda *a: None)
    monkeypatch.setattr("kazma_core.swarm.worker.worker_iteration_budget", lambda *a: 3)
    monkeypatch.setattr("kazma_core.agent.resilient_chat.resilient_chat", model)
    result = await InProcessWorker(name="reader", role="researcher").dispatch("Read")
    assert result["status"] == "success", result["error"]
    registry.execute.assert_awaited_once()
    assert add.call_args_list[0].args[-1] is failed
    assert "already executed" in notes[1]
    assert ("First call failed." if failed else "First call done.") in notes[1]
    assert add.call_args_list[1].args[-1] is failed
    if len(output) > 2000:
        assert "[exit code: 2]" in notes[0]


@pytest.mark.parametrize("failed", [True, False])
def test_a_shortened_answer_says_how_it_ended(failed):
    messages, history = [], ToolHistory()
    for i in range(80):
        call = {"role": "assistant", "content": "", "tool_calls": [{"id": str(i)}]}
        messages += [call, {"role": "tool", "tool_call_id": str(i), "content": "row " * 500}]
        history.add(messages, call, f"shell_exec:{i}", failed)
    head = next(m["content"] for m in messages if "shortened" in m["content"])
    assert ("it ended with an error" in head) is failed


def test_nothing_cut_when_only_the_end_line_passes_the_limit():
    text = "x" * 1990 + "\n[exit code: 1]"
    assert TruncationMiddleware(2000).process("shell_exec", text).output == text


def test_past_end():
    answer = _slice_window("abc", offset=4, max_chars=200)
    assert "smaller offset" in answer and "read_url_to_file" not in answer
