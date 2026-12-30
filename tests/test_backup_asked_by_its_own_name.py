"""A backup model is asked for by the name its provider knows.

Settings names a backup with its provider (``openrouter:google/gemini-...``,
``failover_backup.suggest_backups``). The provider knows the model part
alone, so that is what a call carries, the ledger counts and the chat names.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from typing import Any

import pytest

from kazma_core import failover_backup
from kazma_core.agent import graph_supervisor, nonstop, resilient_chat
from kazma_core.llm_provider import LLMError
from kazma_core.observability import model_fallback

ROW, MODEL = "backup-row", "maker/backup-1:free"
#: A plain name: the client of a server on this computer holds it behind a tag of Kazma's own (``openai/backup-2``).
PLAIN = "backup-2"


class _Down:
    """The primary model: an outage, so the backups are asked."""

    async def chat(self, *args: Any, **kwargs: Any) -> Any:
        raise LLMError("primary down", transient=True)


@pytest.fixture()
def provider(monkeypatch):
    """A provider that knows ``MODEL`` alone, as a row of Settings: ``(registry, names asked for, use)``."""
    from kazma_core.model_registry import get_model_registry

    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None: ...

        def do_POST(self) -> None:
            name = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"]
            asked.append(name)
            known = name in (MODEL, PLAIN)
            choice = {"message": {"role": "assistant", "content": "from the backup"}, "finish_reason": "stop"}
            body = json.dumps({"choices": [choice], "usage": {"total_tokens": 2}} if known
                              else {"error": {"message": "model not found"}}).encode()
            self.send_response(200 if known else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    registry = get_model_registry()
    registry.upsert_provider({"name": ROW, "base_url": f"http://127.0.0.1:{server.server_port}/v1",
                              "api_key": "sk-backup-row", "models": [MODEL], "enabled": True})
    real = nonstop.get_nonstop_config

    def use(*chain: str) -> None:
        def with_failover(*args: Any, **kwargs: Any) -> Any:
            cfg = real(*args, **kwargs)
            cfg.failover.enabled, cfg.failover.chain, cfg.failover.cooldown_seconds = True, list(chain), 0.0
            return cfg

        monkeypatch.setattr(nonstop, "get_nonstop_config", with_failover)
        resilient_chat.reset_failover_cache()
        graph_supervisor.reset_failover_cache()

    monkeypatch.setenv("KAZMA_LLM_STREAM", "0")
    yield registry, asked, use
    server.shutdown()
    server.server_close()
    registry.delete_provider(ROW)
    resilient_chat.reset_failover_cache()
    graph_supervisor.reset_failover_cache()


def _work(**kwargs: Any) -> Any:
    return asyncio.run(resilient_chat.resilient_chat(
        _Down(), messages=[{"role": "user", "content": "q"}], model="primary", max_attempts=1, label="test", **kwargs))


@pytest.mark.parametrize("written", [f"{ROW}:{MODEL}", f"{ROW.upper()}:{MODEL}", MODEL])
def test_background_work_asks_the_backup_by_its_own_name(provider, monkeypatch, written) -> None:
    _registry, asked, use = provider
    rows = _rows(monkeypatch)
    use(written)
    assert _work().content == "from the backup"
    assert asked == [MODEL]
    assert (rows[-1]["provider"], rows[-1]["model"], rows[-1]["status"]) == (ROW, MODEL, "ok")


def _rows(monkeypatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    async def record(**row: Any) -> None:
        rows.append(row)

    monkeypatch.setattr(resilient_chat, "_record", record)
    return rows


@pytest.mark.parametrize("written", [f"{ROW}:{PLAIN}", PLAIN])
def test_a_local_backup_is_counted_without_the_tag_its_client_holds(provider, monkeypatch, written) -> None:
    registry, asked, use = provider
    registry.upsert_provider({"name": ROW, "models": [PLAIN]})
    assert registry.get_client(written).config.model == f"openai/{PLAIN}"
    rows = _rows(monkeypatch)
    use(written)
    assert _work().content == "from the backup"
    assert asked == [PLAIN] and (rows[-1]["provider"], rows[-1]["model"]) == (ROW, PLAIN)


@pytest.mark.parametrize("may_use_it", [True, False])
@pytest.mark.parametrize("written", [f"{ROW}:{PLAIN}", PLAIN])
def test_a_member_may_use_a_local_backup_on_their_list_only(provider, monkeypatch, written, may_use_it) -> None:
    from kazma_core.spaces import people, scope
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID
    from tests._space_matrix import Matrix

    registry, asked, use = provider
    registry.upsert_provider({"name": ROW, "models": [PLAIN, "another"]})
    monkeypatch.delenv("KAZMA_PRODUCTION", raising=False)
    monkeypatch.setattr(scope, "_enforced", True)
    use(written)
    with Matrix() as matrix:
        people.set_models(matrix.account_a, [f"{ROW}:{PLAIN if may_use_it else 'another'}"], "", by=OWNER_ACCOUNT_ID)
        with matrix.as_a():
            if may_use_it:
                assert _work().content == "from the backup"
            else:
                with pytest.raises(LLMError):
                    _work()
    assert asked == ([PLAIN] if may_use_it else [])


@pytest.mark.parametrize("address,model", [
    ("http://localhost:4000/v1", "gpt-5"),  # LiteLLM: the tag would reach it
    ("http://192.168.1.9:1234/v1", "qwen3-8b"),  # LM Studio on another computer: the same
    ("http://localhost:1234/v1", "openai/gpt-oss-20b"),
    ("http://localhost:11434/v1", "llama3:8b"),
    ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b"),
    ("https://api.anthropic.com", "claude-haiku-5-5"),
])
def test_every_kind_of_address_gets_the_name_of_its_row(provider, address, model) -> None:
    registry, _asked, _use = provider
    registry.upsert_provider({"name": ROW, "base_url": address, "models": [model]})
    for written in (f"{ROW}:{model}", model):
        assert resilient_chat.backup_name(registry.get_client(written), written) == model


def _down(client: Any) -> Any:
    async def chat(*args: Any, **kwargs: Any) -> Any:
        raise LLMError("primary down", transient=True)

    client.chat = client.chat_stream = chat
    return client


@pytest.mark.parametrize("model", [MODEL, PLAIN])
def test_background_work_does_not_ask_the_failed_model_again(provider, monkeypatch, model) -> None:
    """The primary written as its own backup, with its provider."""
    registry, asked, use = provider
    registry.upsert_provider({"name": ROW, "models": [model, "another"]})
    use(f"{ROW}:{model}")
    for name in (model, None):
        with pytest.raises(LLMError, match="primary down"):
            asyncio.run(resilient_chat.resilient_chat(
                _down(registry.get_client(f"{ROW}:{model}")), messages=[{"role": "user", "content": "q"}],
                model=name, max_attempts=1, label="test"))
    assert asked == []


def test_the_backup_settings_offers_answers(provider) -> None:
    registry, asked, use = provider
    offered = [o["model"] for o in failover_backup.suggest_backups(registry, limit=50) if o["provider"] == ROW]
    assert offered == [f"{ROW}:{MODEL}"]
    use(*offered)
    assert _work().content == "from the backup" and asked == [MODEL]


def _chat(monkeypatch, llm: Any, thread_id: str) -> dict[str, Any]:
    """One turn of a chat through a real graph."""
    from kazma_core import retry
    from kazma_core.agent.graph_builder import build_supervisor_graph
    from kazma_core.authority import create_authority
    from kazma_core.cost_breaker import create_cost_breaker
    from kazma_core.tracing import KazmaTracer
    from tests._no_models import keep_models_out

    keep_models_out(monkeypatch, llm=False)
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    monkeypatch.setattr(retry, "load_retry_config", lambda: {"max_attempts": 1, "min_wait": 0, "max_wait": 0})
    graph = build_supervisor_graph(
        llm=llm, system_prompt="base", tool_definitions=[], tool_executor=None,
        cost_breaker=create_cost_breaker(), authority=create_authority(model="test", window=128000),
        tracer=KazmaTracer(backend="console"))
    return asyncio.run(graph.ainvoke({"messages": [{"role": "user", "content": "hello"}]},
                                     {"configurable": {"thread_id": thread_id}}))


@pytest.mark.parametrize("written", [f"{ROW}:{MODEL}", MODEL])
def test_a_chat_asks_the_backup_by_its_own_name(provider, monkeypatch, written) -> None:
    """The supervisor's own chain."""
    _registry, asked, use = provider
    use(written)
    out = _chat(monkeypatch, _Down(), f"backup-{len(written)}")
    assert out["messages"][-1]["content"] == "from the backup"
    assert asked == [MODEL]


def test_a_chat_does_not_ask_the_failed_model_again(provider, monkeypatch) -> None:
    from kazma_core.runtime import live_llm

    registry, asked, use = provider
    use(f"{ROW}:{MODEL}")
    primary = _down(registry.get_client(f"{ROW}:{MODEL}"))
    monkeypatch.setattr(live_llm, "resolve_live_client", lambda llm, **kwargs: (primary, MODEL))
    out = _chat(monkeypatch, primary, "backup-is-the-primary")
    assert asked == [] and out["messages"][-1]["content"] != "from the backup"


def test_a_backup_that_stands_in_for_another_is_asked_for_its_own_model(provider) -> None:
    """The registry hands over another provider's client when the named one has no key: that client's model is asked for."""
    registry, asked, _use = provider
    frozen = SimpleNamespace(clients=(("other-row:other-model", registry.get_client(f"{ROW}:{MODEL}")),), cooldown_seconds=0.0)
    model_fallback.reset_fallback_state()
    with model_fallback.drill_notices() as notices:
        assert _work(frozen_failover=frozen).content == "from the backup"
    assert asked == [MODEL]
    assert [n["title"] for n in notices] == [f"Model failover: primary failed, {ROW}:{MODEL} answered"]  # not other-model


def test_a_client_that_does_not_say_its_model_gets_the_name_as_written() -> None:
    assert resilient_chat.backup_name(object(), "a-model") == "a-model"
    assert resilient_chat.backup_name(SimpleNamespace(config=SimpleNamespace(model="")), "a-model") == "a-model"
    assert resilient_chat.backup_name(SimpleNamespace(config=SimpleNamespace(model="m")), "row:m") == "m"
