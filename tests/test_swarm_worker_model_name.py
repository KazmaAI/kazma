"""A worker's stored reference and the name its provider accepts can differ."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from kazma_core.agent import resilient_chat
from kazma_core.llm_provider import LLMProvider
from kazma_core.model_registry import get_model_registry
from kazma_core.runtime.turn_model import current_turn_model
from kazma_core.swarm import worker
from kazma_core.swarm.reliability import OutputValidator


@pytest.fixture
def endpoint(monkeypatch):
    calls = []
    registry = get_model_registry()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            model, stream = body["model"], body.get("stream", False)
            calls.append((self.path.split("/")[1], model, stream, bool(body.get("tools"))))
            accepted = model == endpoint.wire
            choice = {"finish_reason": "stop", "delta" if stream else "message": {"content": '{"n":1}'}}
            reply = {"model": model, "choices": [choice], "usage": {"prompt_tokens": 10}}
            if not accepted:
                reply = {"error": {"code": 404, "message": "unknown model"}}
            data = json.dumps(reply)
            self.send_response(200 if accepted or stream else 404)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.end_headers()
            self.wfile.write((f"data: {data}\n\ndata: [DONE]\n\n" if stream else data).encode())

    def configure(row, model):
        # The local OpenAI-compatible transport strips its own routing tag.
        endpoint.wire = model.removeprefix("openai/")
        for name in {row, "row"}:
            registry.upsert_provider({
                "name": name, "models": [model], "enabled": True,
                "base_url": f"http://127.0.0.1:{server.server_port}/{name}/v1",
            })
        registry.config_store.set("models.details", {
            f"{row}:{model}": {"input_per_1m": 100, "output_per_1m": 200},
        })

    endpoint = SimpleNamespace(calls=calls, configure=configure, ledger=AsyncMock(), pins=[])
    monkeypatch.setattr(resilient_chat, "_record", endpoint.ledger)
    monkeypatch.setattr("kazma_core.ide.env_context._build_env_context_sync", lambda workspace_id=None: "")
    tools = SimpleNamespace(get_tool_definitions=lambda: [{"type": "function", "function": {"name": "file_read"}}])
    monkeypatch.setattr("kazma_core.agent.tool_registry.get_tool_registry", lambda: tools)
    endpoint.breaker = Mock(worker_should_halt=lambda: False)
    monkeypatch.setattr(worker, "worker_breaker", lambda: endpoint.breaker)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield endpoint
        finally:
            server.shutdown()
            thread.join(timeout=2)


async def _stream(client, messages, **kwargs):
    # Workers call chat. Exercise the same arguments through the real SSE transport too.
    async for delta in client.chat_stream(messages, **kwargs):
        if delta.response is not None:
            return delta.response
    raise AssertionError("missing streamed answer")


@pytest.mark.parametrize("rounds", [1, 0], ids=["tools", "final"])
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
@pytest.mark.parametrize(("provider", "written", "row", "model"), [
    ("row", "row:m-1", "row", "m-1"),
    ("", "row:m-1", "row", "m-1"),
    ("other", "row:m-1", "other", "row:m-1"),
    ("", "ollama:llama3:8b", "ollama", "llama3:8b"),
    ("row", "ROW:maker/m-1:free", "row", "maker/m-1:free"),
    ("row", "maker/m-1:free", "row", "maker/m-1:free"),
    ("row", "llama3:8b", "row", "llama3:8b"),
    ("row", "qwen3-8b", "row", "qwen3-8b"),
    ("row", "row:qwen3-8b", "row", "qwen3-8b"),
    ("row", "openai/gpt-oss-20b", "row", "openai/gpt-oss-20b"),
    ("row", "row:openai/gpt-oss-20b", "row", "openai/gpt-oss-20b"),
    ("", "row:row:m-1", "row", "row:m-1"),
    ("llama3", "llama3:8b", "llama3", "llama3:8b"),  # a row named like its models
    ("", "llama3:8b", "llama3", "llama3:8b"),
    ("gone", "row:m-1", "row", "m-1"),
    ("", "", "row", "m-1"),
])
def test_worker_request(endpoint, monkeypatch, provider, written, row, model, stream, rounds):
    registry = get_model_registry()
    endpoint.configure(row, model)
    if not written:
        monkeypatch.setattr(registry, "_env_locked", lambda: False)
        registry.config_store.set("models.defaults.general", "row:m-1")
    monkeypatch.setattr(worker, "worker_iteration_budget", lambda: rounds)
    if stream:
        monkeypatch.setenv("KAZMA_LLM_STREAM", "1")
        monkeypatch.setattr(LLMProvider, "chat", _stream)
    probe = worker.InProcessWorker("probe", provider=provider, model=written)
    endpoint.ledger.side_effect = lambda **kw: endpoint.pins.append(current_turn_model())

    async def run():
        try:
            return await probe.dispatch("Tell me a story"), await probe.status()
        finally:
            await registry.close()

    result, status = asyncio.run(run())
    assert endpoint.calls == [(row, endpoint.wire, stream, bool(rounds))]
    assert result["status"] == "success" and OutputValidator({"n": "int"}).validate(result["output"]) is None
    assert (status["model"], status["provider"]) == (written, provider)
    assert endpoint.ledger.await_args.kwargs["model"] == endpoint.wire
    assert result["cost"] == pytest.approx(0.001)
    tag = "" if "/" in model else "openai/"
    assert endpoint.pins == [f"{row}:{tag}{model}"]
    endpoint.breaker.record_cost.assert_called_once_with(result["cost"])


@pytest.mark.parametrize("written", ["m-1", "row:m-1"])
def test_disallowed_member_sends_nothing(endpoint, monkeypatch, written):
    from kazma_core.spaces import person_models, scope

    endpoint.configure("row", "m-1")
    monkeypatch.setattr(scope, "_enforced", True)
    member = person_models._PersonModels("member", frozenset({"row:other"}))
    monkeypatch.setattr(person_models, "_models_here", lambda person=None: member)
    probe = worker.InProcessWorker("probe", provider="row", model=written)
    with scope.bind_scope("example", "member"):
        result = asyncio.run(probe.dispatch("Tell me a story"))
    assert "not one this person may use" in result["error"]
    assert endpoint.calls == []


def test_disabled_explicit_provider_never_switches_to_the_prefix(endpoint):
    endpoint.configure("other", "row:m-1")
    get_model_registry().toggle_provider("other", False)
    probe = worker.InProcessWorker("probe", provider="other", model="row:m-1")
    result = asyncio.run(probe.dispatch("Tell me a story"))
    assert endpoint.calls == []
    assert result["status"] == "error"


def test_a_switched_off_row_named_like_the_model_does_not_stop_the_worker(endpoint):
    endpoint.configure("mistral", "mistral-large")
    endpoint.configure("ollama", "mistral:7b")
    registry = get_model_registry()
    registry.set_active_model("ollama:mistral:7b")
    registry.toggle_provider("mistral", False)
    result = asyncio.run(worker.InProcessWorker("probe", model="mistral:7b").dispatch("Tell me a story"))
    assert result["status"] == "success" and endpoint.calls[0][:2] == ("ollama", "mistral:7b")


@pytest.mark.parametrize("typed", ["llama3:8b", "llama3:70b"], ids=["hidden", "unlisted"])
def test_a_row_named_like_its_models_is_asked_by_their_names(endpoint, typed):
    endpoint.configure("llama3", "llama3:8b")
    registry = get_model_registry()
    registry.set_selected_models("llama3", ["another"])
    assert registry.get_model(f"llama3:{typed}").config.model == f"openai/{typed}"
    assert registry.name_in_row(registry.get_provider("llama3"), typed, reference=True) == typed


def test_registry_keeps_a_row_model_after_splitting_once(endpoint):
    endpoint.configure("row", "row:m-1")
    client = get_model_registry().get_model("row:row:m-1")
    assert client.config.model == "openai/row:m-1"


def test_unnamed_reply_reports_the_workers_model_once(endpoint, monkeypatch):
    from kazma_core.llm_provider import LLMResponse
    from kazma_core.runtime import turn_model

    endpoint.configure("row", "m-1")
    bind = Mock(wraps=turn_model.bind_answered_model)
    monkeypatch.setattr(turn_model, "bind_answered_model", bind)
    monkeypatch.setattr(resilient_chat, "resilient_chat", AsyncMock(return_value=LLMResponse(content="ok")))
    probe = worker.InProcessWorker("probe", provider="row", model="row:m-1")
    assert asyncio.run(probe.dispatch("Tell me a story"))["output"] == "ok"
    bind.assert_called_once_with("row:m-1")
