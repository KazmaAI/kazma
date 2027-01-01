"""Every place where a person's answer settles a swarm worker's card asks first who is answering."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

UI, APPS, CORE = "kazma-ui/kazma_ui/", "kazma-gateway/kazma_gateway/adapters/", "kazma-core/kazma_core/"
MISC, PAGE = UI + "routes_direct/misc.py:", UI + "swarm_panel/routes_approvals.py:swarm_approval_decide"
#: What settles a card, outside the two stores that keep it.
SETTLES = {"claim_gate", "claim_gate_async", "settle_gate", "settle_gate_async", "end_gate", "timeout_gate", "fail_gate",
           "supersede_gate", "decide_from_web", "decide_from_button", "resolve_from_callback",
           "shared_approvals.resolve", "bus.resolve"}
STORES = (CORE + "safety/hitl_gates.py", CORE + "swarm/shared_approvals.py")
#: Where a person's answer settles a worker's card -> where they are asked who they are: the question, and what it is
#: asked before.
ASKED = {
    MISC + "_decide_bridge_gate": [(MISC + "_decide_bridge_gate", "worker_refused", "claim_gate_async")],
    MISC + "_answer_worker": [(MISC + "approve_tool", "worker_refused", "_answer_worker")],
    MISC + "_yolo_worker": [
        (MISC + "approve_tool", "switching_refused", "_apply_scope_grants"),
        (UI + "sse_chat/__init__.py:chat_stream", "switching_refused", "intercept_capacity_fast_path")],
    PAGE: [(PAGE, "worker_refused", "decide_from_web")],
    APPS + "telegram.py:_handle_callback_query": [
        (APPS + "telegram.py:_handle_callback_query", "is_gateway_admin", "decide_from_button")],
    APPS + "whatsapp.py:_button": [(APPS + "whatsapp.py:_button", "is_gateway_admin", "decide_from_button")],
    APPS + "discord_callbacks.py:route_swarm_bus": [
        (APPS + "discord.py:_handle_interaction", "is_gateway_admin", "route_swarm_bus")],
    APPS + "slack_callbacks.py:route_swarm_bus": [
        (APPS + "slack.py:_listen_socket_mode", "is_gateway_admin", "route_swarm_bus")],
}
#: Where a card is settled and no person approves a worker's call, by the reason.
NO_ANSWER = {
    "Kazma ends a card, never with an approval": {
        CORE + "agent/task_stop.py:stop_task_and_children", CORE + "safety/bus_bridge.py:close",
        CORE + "spaces/space_move.py:_expire_waiting_cards", UI + "chat_runs_end.py:_end_one",
        UI + "departed_cards.py:_deny_gate_row", UI + "departed_cards.py:_deny_swarm_request",
        UI + "hitl_gate_bridge.py:abort_thread_hitl", UI + "hitl_gate_bridge.py:settle_thread_gates",
        UI + "hitl_gate_bridge.py:show_the_waiting_card", UI + "hitl_timeout.py:_auto_deny",
        UI + "hitl_timeout.py:_watchdog_loop", UI + "turn_runtime.py:close_turn"},
    "it writes down the answer one of the roads above took": {CORE + "swarm/safety.py:_record_gate"},
    "the chat's own card, by the id of its pause": {UI + "hitl_gate_bridge.py:gate_claimed"},
    "a workflow's pause between two steps, an admin's to answer": {
        CORE + "swarm/checkpoint_manager.py:_gate_settle_pipeline"},
    "no road leads here: the adapters above take the press": {
        f"{APPS}{app}_bus.py:{name}" for app in ("telegram", "discord", "slack")
        for name in ("approve", "reject", "handle_callback")},
}


def _names(function: ast.AST) -> dict[str, int]:
    """Each name *function* uses, but not a function inside it, with its first line."""
    found: dict[str, int] = {}
    todo = list(ast.iter_child_nodes(function))
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.Name, ast.Attribute)):
            for name in {getattr(node, "attr", ""), ast.unparse(node)}:
                found[name] = min(node.lineno, found.get(name, node.lineno))
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            todo += ast.iter_child_nodes(node)
    return found


def _unasked(sources: dict[str, str]) -> tuple[set[str], list[str]]:
    """Every function that settles a card, and those that are on no list or settle it before the question."""
    uses = {f"{file}:{node.name}": _names(node) for file, text in sources.items() for node in ast.walk(ast.parse(text))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    settling = {key for key, names in uses.items() if SETTLES & names.keys()}
    bad = settling - ASKED.keys() - set().union(*NO_ANSWER.values())
    for key in settling & ASKED.keys():
        for place, question, step in ASKED[key]:
            names = uses.get(place, {})
            if not names.get(question, 10**9) < names.get(step, 0):
                bad.add(key)
    return settling, sorted(bad)


def test_every_road_that_settles_a_workers_card_asks_who_answers() -> None:
    words = {name.rpartition(".")[2] for name in SETTLES - {"shared_approvals.resolve", "bus.resolve"}} | {
        "shared_approvals", "switching_refused", "route_swarm_bus"}
    repo, sources = Path(__file__).resolve().parents[1], {}
    for path in repo.glob("kazma-*/kazma_*/**/*.py"):
        file, text = path.relative_to(repo).as_posix(), path.read_text(encoding="utf-8", errors="replace")
        if not any("tests" in part for part in path.parts[len(repo.parts):]) and file not in STORES and any(
                word in text for word in words):
            sources[file] = text
    settling, bad = _unasked(sources)
    assert not bad, f"say who may answer there (worker_refused), then list it in ASKED: {bad}"
    assert settling == ASKED.keys() | set().union(*NO_ANSWER.values()), "a listed road is gone"


@pytest.mark.parametrize("road", [
    (UI + "new.py:quick_yes", "async def quick_yes(request, gate):\n"
     "    await asyncio.to_thread(shared_approvals.resolve, gate, True)"),
    (PAGE, "def swarm_approval_decide(request, gate):\n"
     "    decide_from_web(gate, True)\n    return worker_refused(request, gate)"),
], ids=["a new road", "the question after the answer"])
def test_control_a_road_that_asks_nobody_is_named(road) -> None:
    key, text = road
    assert _unasked({key.partition(":")[0]: text}) == ({key}, [key])
