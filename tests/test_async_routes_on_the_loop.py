"""An async route that never awaits says why it runs on the event loop.

A handler that never awaits is a plain ``def``: FastAPI runs it in its
threadpool, context included (AGENTS §35). An ``async def`` that never
awaits runs its whole body on the loop that serves every chat stream, which
is right only when the loop is the point: it reads or changes state the loop
owns (the swarm engine's tasks, breakers and workers, an adapter's queue),
it starts a background task or returns a stream, or it is a probe whose
answer proves the loop is alive.

The debt ratchet counted these (115 on 2026-10-01). After the sweep that
day every one left names its reason here, and a new one fails until it is a
``def`` or has a reason. A handler that DOES await but also blocks is ``tests/test_get_routes_off_the_loop.py``'s subject.
"""

from __future__ import annotations

import ast
import re

from tests._debt_scan import is_product, tracked

_LOOP_STATE = "reads or changes the swarm engine's in-memory state, which the loop owns"

#: "path:function" -> why it runs on the loop.
ON_THE_LOOP: dict[str, str] = {
    "kazma-ui/kazma_ui/health.py:liveness": (
        "the liveness probe: an answer from the loop proves the loop is alive"
    ),
    "kazma-ui/kazma_ui/telemetry_route.py:telemetry_stream": (
        "returns the telemetry stream, whose generator runs on the loop"
    ),
    "kazma-gateway/kazma_gateway/adapters/telegram.py:webhook_health": (
        "reads the running Telegram adapter's asyncio queue, which the loop owns"
    ),
    "kazma-ui/kazma_ui/mcp_ui.py:api_server_tools": (
        "reads the connected MCP server's tool list, held by the executor on the loop"
    ),
    "kazma-ui/kazma_ui/models_route.py:ollama_pulls": (
        "reads the pull tasks' progress, which the pull coroutines update on the loop"
    ),
    "kazma-ui/kazma_ui/settings.py:api_drill_encrypted_cloud": (
        "starts the encrypted cloud copy's drill with spawn_background, which needs the loop; "
        "the body only asks a lock whether one is running, and the drill itself runs in a thread"
    ),
    "kazma-ui/kazma_ui/swarm_panel/routes_tasks.py:swarm_active_tasks": _LOOP_STATE,
    "kazma-ui/kazma_ui/swarm_panel/routes_workers.py:swarm_worker_logs": _LOOP_STATE,
    "kazma-ui/kazma_ui/swarm_panel/routes_workers.py:swarm_circuit_breakers": _LOOP_STATE,
    "kazma-ui/kazma_ui/swarm_panel/routes_workers.py:swarm_worker_circuit_breaker": _LOOP_STATE,
}


_ROUTE_METHODS = frozenset({"get", "post", "put", "delete", "patch", "api_route"})


def _own_awaits(fn: ast.AST) -> bool:
    """Whether *fn*'s own body awaits — nested defs and lambdas run elsewhere."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
            return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def _is_route(fn: ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(d, ast.Call)
        and isinstance(d.func, ast.Attribute)
        and d.func.attr in _ROUTE_METHODS
        for d in fn.decorator_list
    )


def async_routes_never_awaiting(sources: dict[str, str]) -> list[str]:
    found: list[str] = []
    for rel, text in sources.items():
        if "async def" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        found += [
            f"{rel}:{node.lineno} {node.name}" for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and _is_route(node) and not _own_awaits(node)
        ]
    return found


def _key(item: str) -> str:
    """``"path:12 name"`` (the detector's form) -> ``"path:name"``."""
    rel, rest = item.split(":", 1)
    return f"{rel}:{rest.split(' ', 1)[1]}"


def _never_awaiting() -> set[str]:
    product = {
        f: t for f, t in tracked(["*.py"]).items()
        if is_product(f)
    }
    return {_key(i) for i in async_routes_never_awaiting(product)}


def test_every_async_route_that_never_awaits_says_why() -> None:
    undeclared = sorted(_never_awaiting() - set(ON_THE_LOOP))
    assert not undeclared, (
        "These async route handlers never await, so their whole body runs on "
        "the event loop. Make each a plain def (FastAPI threadpools it), await "
        "asyncio.to_thread around its blocking work, or -- when the loop is the "
        "point -- declare it in ON_THE_LOOP with the reason:\n  " + "\n  ".join(undeclared)
    )


def test_no_declaration_is_stale() -> None:
    stale = sorted(set(ON_THE_LOOP) - _never_awaiting())
    assert not stale, f"These now await or are plain defs; remove them from ON_THE_LOOP: {stale}"


def test_every_reason_says_something() -> None:
    thin = [k for k, why in ON_THE_LOOP.items() if len(re.findall(r"\w+", why)) < 6]
    assert not thin, thin


def test_an_undeclared_one_is_found() -> None:
    """Negative control (§28): the detector sees a planted handler."""
    planted = {
        "kazma-ui/kazma_ui/planted.py": (
            "from fastapi import APIRouter\n"
            "router = APIRouter()\n"
            "@router.get('/x')\n"
            "async def reads_a_store():\n"
            "    return open('x').read()\n"
            "@router.get('/y')\n"
            "def threaded():\n"
            "    return 1\n"
        )
    }
    assert {_key(i) for i in async_routes_never_awaiting(planted)} == {
        "kazma-ui/kazma_ui/planted.py:reads_a_store"
    }


def test_only_an_await_of_its_own_counts() -> None:
    """An await in a nested function runs elsewhere, and a ``def`` is threaded."""
    planted = {
        "r.py": (
            "@router.get('/a')\nasync def a():\n    return store.read()\n"
            "@router.post('/b')\nasync def b():\n    await x()\n"
            "@router.get('/c')\ndef c():\n    return store.read()\n"
            "@router.get('/d')\nasync def d():\n    async def inner():\n        await y()\n    return 1\n"
        )
    }
    assert [e.split()[-1] for e in async_routes_never_awaiting(planted)] == ["a", "d"]
