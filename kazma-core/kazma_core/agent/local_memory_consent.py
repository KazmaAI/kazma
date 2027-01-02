"""Local previews for automatic recall and memory tools on a cloud turn."""
from __future__ import annotations

import asyncio
import logging
from contextlib import closing

from kazma_core.db.pg_helpers import store_errors
from kazma_core.diagnostic_scope import read_only_diagnostic
from kazma_core.llm_provider import LLMError
from kazma_core.memory.local_model import _local_ref
from kazma_core.memory.local_sharing import local_sharing
from kazma_core.safety.card_notes import LOCAL_WORDS, card_language
from kazma_core.spaces.scope import bound_asker, space_of_state, spaces_enforced

logger = logging.getLogger(__name__)

MEMORY_READERS = frozenset({"memory_search", "memory_read", "memory_list", "memory_list_beliefs",
                            "memory_list_entities", "read_my_chats"})


def focus_for_call(state, messages, text):
    """Choose the route's query before reading any of the turn's memories."""
    from kazma_core.agent import turn_input

    try:
        mode = turn_input.classify_turn_intent(
            text, messages=messages, task_status=str(state.get("task_status") or "idle"),
            task_goal_summary=str(state.get("task_goal_summary") or ""), use_embedding_drift=not state.get("iteration"))
    except (*store_errors(), LookupError, AttributeError):
        logger.warning("Turn focus unavailable")
        mode = "normal"
    if mode == "continue":
        prior = turn_input.prior_substantive_user_texts(messages, exclude=text, min_chars=8, limit=3)
        return mode, " | ".join(prior) or text
    if mode in ("cleanup", "store", "multi_part"):
        fallback = "kazma entities graph" if mode == "cleanup" else text[:200] if mode == "multi_part" else text
        return mode, turn_input.extract_store_focus_query(text) or fallback
    return mode, text


def _marked(space):
    from kazma_core.memory.local_sharing import marked_tables
    from kazma_core.memory.recall import _connect_existing
    from kazma_core.paths import primary_memory_db

    conn = _connect_existing(primary_memory_db())
    if conn is None:
        return False
    with closing(conn):
        tables = marked_tables()
        look = " UNION ALL ".join(f"SELECT 1 FROM {table} WHERE tenant_id=? AND {condition}"
                                  for table, condition in tables.items())
        return conn.execute(look + " LIMIT 1", (space,) * len(tables)).fetchone() is not None


def may_retry_open(client, state, patch):
    """Never hand an open local prompt to an unapproved cloud backup."""
    if patch.get("local_memory_shared"):
        return True
    try:
        answers = patch.get("local_memory_answers") or state.get("local_memory_answers") or {}
        return (bool(_local_ref(client, next_call=True)) or answers.get(bound_asker() or "") == "yes"
                or not _marked(space_of_state(state)))
    except (*store_errors(), AttributeError, LookupError):
        logger.warning("Cannot check the backup model for local memories")
        return False


def _preview(state, messages, text, mode, query, model):
    from kazma_core.agent.graph_helpers import _rag_top_k
    from kazma_core.agent.graph_supervisor import _chat_kept_out_of_memory
    from kazma_core.agent.plan_mode import is_plan_approve_reply, is_plan_mode
    from kazma_core.agent import turn_input
    from kazma_core.memory import transcript_recall
    from kazma_core.memory.changes import read_changes_note
    from kazma_core.memory.config import memory_per_turn_enabled, memory_v2_enabled
    from kazma_core.memory.profile import about_block, about_for_turn
    from kazma_core.memory.question_shape import earlier_user_texts, standalone_query, turns_in_context
    from kazma_core.memory.recall import format_recall_block, recall
    from kazma_core.skills.self_improvement import space_lessons_note

    space, thread = space_of_state(state), state.get("thread_id")
    blocks = [about_block(about_for_turn(space, bound_asker()).get("about", "")), space_lessons_note(space),
              read_changes_note(tenant_id=space, thread_id=thread or "")[0]]
    constraints = state.get("hard_constraints") or turn_input.parse_hard_constraints(state.get("active_goal") or text)
    if (not text or turn_input.should_suppress_memory_recall(intent_mode=mode, hard_constraints=constraints)
            or (is_plan_mode(thread) and not is_plan_approve_reply(text))
            or not memory_per_turn_enabled() or _chat_kept_out_of_memory(state) or not memory_v2_enabled()):
        return blocks
    session = None if mode in ("cleanup", "store", "multi_part") else thread
    if query == text:
        query = standalone_query(text, earlier_user_texts(messages)) or text
    budget = turn_input.resolve_trim_token_budget(last_model=state.get("last_model") or model)
    result = recall(query, limit=_rag_top_k(), session_id=session, tenant_id=space, local_only=True,
                    asker=bound_asker(), in_context=turns_in_context(messages, max_tokens=budget) if session else None)
    if result.failed:
        raise RuntimeError("preview failed")
    if not result.empty:
        blocks.append(format_recall_block(result))
    elif transcript_recall.transcript_fallback_enabled():
        hits = transcript_recall.search_transcripts(query, exclude_session_id=session, tenant_id=space)
        if hits:
            blocks.append(transcript_recall.format_transcript_block(hits))
    return blocks


def _differs(state, *args):
    with read_only_diagnostic("local_closed"), local_sharing("closed"):
        closed = _preview(state, *args)
    with read_only_diagnostic("local_open"), local_sharing("open"):
        return closed != _preview(state, *args)


def _card(text, key):
    from kazma_core.agent.graph_tool_worker import _whose_card

    lang = card_language(text) or "en"
    question = LOCAL_WORDS["chat.local_memory"][lang]
    options = [{"id": opt, "label": LOCAL_WORDS["chat.local_" + opt][lang]} for opt in ("yes", "no")]
    item = {"question_kind": "local_memory", "tool": "local_memory", "tool_call_id": key,
            "question": question, "options": options}
    return {"type": "hitl_approval", "kind": "semantic_clarify", "items": [item], "message": question,
            "card_lang": lang, "yolo_allowed": False, "always_ask": True, **_whose_card(["local_memory"])}


def _interactive(state, allow, who):
    return (allow and not state.get("scheduled_occurrence") and (who or not spaces_enforced())
            and not str(state.get("thread_id") or "").startswith("a2a-"))


async def _ask(text, who, answers, asked, interactive):
    from langgraph.types import interrupt

    if interactive:
        key = "local_memory:" + who
        card = await asyncio.to_thread(_card, text, key)
        asked[0] += 1
        response = interrupt(card)
        choice = response.get(key) if isinstance(response, dict) else None
        if choice in ("yes", "no"):
            return {"local_memory_answers": {**answers, who: choice},
                    "local_memory_mode": "open" if choice == "yes" else "closed"}
    return {"local_memory_notice": True}


def _share_enabled():
    from kazma_core.config_store import get_config_store
    from kazma_core.settings_validation import switch_is_on

    key = "memory.share_local_and_cloud"
    try:
        return switch_is_on(get_config_store().snapshot(key).get(key))
    except store_errors():
        logger.warning("Memory sharing setting unavailable. Using per-chat consent.")
        return False


async def _used(state, *preview, executor=None, calls=None, compare=True):
    """Permission is already settled. A failed comparison affects only what we store.
    Without *compare*, any marked memory of the space counts as read."""
    try:
        if not await asyncio.to_thread(_marked, space_of_state(state)):
            return False
        if calls is None:
            return not compare or await asyncio.to_thread(_differs, state, *preview)
        for call in calls:
            if await _tool_differs(executor, [call]):
                return True
        return False
    except (*store_errors(), LookupError, AttributeError, ImportError, ArithmeticError, LLMError):
        logger.warning("Local memory comparison unavailable. Marking the turn.")
        return True


async def prepare(state, client, model, allow, messages, text, mode, query):
    from kazma_core.agent.graph_tool_worker import _card_answer

    who = bound_asker() or ""
    answers = state.get("local_memory_answers") or {}
    patch = {"local_memory_mode": "closed", "local_memory_shared": False}
    if not state.get("iteration"):
        patch.update(local_memory_notice=False, local_memory_used=False)
    try:
        interactive = _interactive(state, allow, who)
        # A pending question already started with sharing off. Consume its answer on replay.
        resuming = interactive and _card_answer(0, field="local_memory:" + who) is not None
        if state.get("iteration"):
            shared = state.get("local_memory_shared") is True and state.get("local_memory_mode") == "open"
        else:
            shared = not resuming and await asyncio.to_thread(_share_enabled)
        patch["local_memory_shared"] = shared
        permitted = shared or (interactive and answers.get(who) == "yes")
        local = await asyncio.to_thread(_local_ref, client, model or "", next_call=True)
        # With nothing marked there is nothing to leave out: the turn reads as before, other replicas' rows too.
        if not resuming and (permitted or local or not await asyncio.to_thread(_marked, space_of_state(state))):
            patch["local_memory_mode"] = "open"
            if (permitted or local) and not state.get("iteration"):
                # A local model's own mark wins. This one is for a cloud backup that goes on with its prompt.
                patch["local_memory_used"] = await _used(
                    state, messages, text, mode, query, model, compare=not local)
        elif not state.get("iteration") and who not in answers and (
                resuming or await asyncio.to_thread(_differs, state, messages, text, mode, query, model)):
            patch.update(await _ask(text, who, answers, [0], interactive))
            if local:
                patch.update(local_memory_mode="open", local_memory_notice=False)
            elif patch["local_memory_mode"] == "open":
                patch["local_memory_used"] = True
    except (*store_errors(), AttributeError, LookupError, ImportError, LLMError):
        logger.warning("Local memory consent unavailable. Keeping local memories out.")

    async def read(fn, *args, **kwargs):
        with local_sharing(patch["local_memory_mode"]):
            return await asyncio.to_thread(fn, *args, **kwargs)

    return patch, read


async def _tool_differs(executor, calls):
    from kazma_core.agent.graph_helpers import _resolve_tool_timeout, truncate_tool_result
    from kazma_core.agent.tool_schema import filter_tool_arguments
    from kazma_core.spaces.tools import tool_refusal

    # Only the built-in reader body. No hooks, approvals, receipts, traces or procedural memory.
    registry = getattr(executor, "_local", executor)
    for call in calls[:3]:
        name = call["name"]
        if name not in getattr(executor, "allowed", MEMORY_READERS) or await asyncio.to_thread(
                registry.cannot_start, name, call.get("arguments") or {}):
            continue
        if spaces_enforced() and await asyncio.to_thread(tool_refusal, name):
            continue
        tool = registry.get_tool(name)
        if tool.func.__name__ != name or not tool.func.__module__.startswith("kazma_core.agent.tool_builtins."):
            raise ValueError("Not a built-in reader")
        args = filter_tool_arguments(call.get("arguments") or {}, tool.input_schema)
        limit = await asyncio.to_thread(_resolve_tool_timeout, name)
        results = []
        async with asyncio.timeout(limit if limit > 0 else None):
            for mode in ("closed", "open"):
                with read_only_diagnostic("local_" + mode), local_sharing(mode):
                    text = await tool.func(**args)
                    if text.startswith("Error:"):
                        raise RuntimeError("Reader unavailable")
                    results.append(truncate_tool_result(text, tool_name=name))
        if results[0] != results[1]:
            return True
    return False


async def prepare_tools(state, pending, executor, allow, asked, stack):
    from kazma_core.agent.graph_tool_worker import _card_answer, _last_user_text

    calls = [tc for tc in pending if tc["name"] in MEMORY_READERS]
    if not calls:
        return {}, {}
    who = bound_asker() or ""
    answers = state.get("local_memory_answers") or {}
    if state.get("local_memory_mode") != "closed":
        if (state.get("local_memory_mode") == "open" and not state.get("local_memory_used")
                and (state.get("local_memory_shared") or answers.get(who) == "yes")
                and (state.get("memory_route") or {}).get("local_model") == ""
                and await _used(state, executor=executor, calls=calls)):
            return {"local_memory_used": True}, {}
        return {}, {}
    patch = {}
    if answers.get(who) != "no" and not state.get("local_memory_notice"):
        try:
            interactive = who not in answers and _interactive(state, allow, who)
            waiting = _card_answer(asked[0], field="local_memory:" + who)
            if waiting is None:
                if not await _tool_differs(executor, calls):
                    return {}, {}
                # A changed result must never take the reply to a later commitment or approval card.
                interactive = interactive and _card_answer(asked[0], field=None) is None
            patch = await _ask(_last_user_text(state), who, answers, asked, interactive)
        except (*store_errors(), LookupError, AttributeError, ImportError, ArithmeticError, LLMError):
            logger.warning("Local memory tool preview unavailable. Keeping local memories out.")
            return {}, {}
        if patch.get("local_memory_mode") == "open":
            stack.enter_context(local_sharing("open"))
            patch["local_memory_used"] = True
            return patch, {}
    reason = "hasn't allowed them here" if patch.get("local_memory_notice") or state.get("local_memory_notice") else "said no"
    note = (f"\nMemories from chats with a local model are left out of this result, because the person {reason}."
            " You must not guess what they say.")
    return patch, {tc["id"]: note for tc in calls}


def omit_open_results(state, messages):
    from kazma_core.agent.plan_fence import running_turn

    if state.get("local_memory_mode") != "open" or not state.get("iteration"):
        return
    turn = running_turn(messages)
    readers, sources = set(), MEMORY_READERS | {"memory_admin", "memory_purge_empty_entities"}
    for i, msg in enumerate(turn, len(messages) - len(turn)):
        if msg.get("role") == "assistant":
            readers = {c.get("id") for c in msg.get("tool_calls") or []
                       if (c.get("function") or c).get("name") in sources}
        elif msg.get("role") == "tool" and msg.get("tool_call_id") in readers:
            line = "Result left out because it may hold something from a chat with a local model."
            messages[i] = dict(msg, content=line)
