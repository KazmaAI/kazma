"""A local preview before the supervisor starts work on a cloud turn."""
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


async def prepare(state, client, model, allow, messages, text, mode, query):
    from langgraph.types import interrupt

    from kazma_core.agent.graph_tool_worker import _card_answer

    who = bound_asker() or ""
    answers = state.get("local_memory_answers") or {}
    patch = {"local_memory_mode": "closed"}
    if not state.get("iteration"):
        patch["local_memory_notice"] = False
    try:
        local = await asyncio.to_thread(_local_ref, client, model or "", next_call=True)
        interactive = (allow and not state.get("scheduled_occurrence") and (who or not spaces_enforced())
                       and not str(state.get("thread_id") or "").startswith("a2a-"))
        key = "local_memory:" + who
        # Consume the outstanding choice even if the matching fact changed while waiting.
        resuming = interactive and _card_answer(0, field=key) is not None
        # With nothing marked there is nothing to leave out: the turn reads as before, other replicas' rows too.
        if not resuming and (local or (interactive and answers.get(who) == "yes")
                             or not await asyncio.to_thread(_marked, space_of_state(state))):
            patch["local_memory_mode"] = "open"
        elif not state.get("iteration") and who not in answers and (
                resuming or await asyncio.to_thread(_differs, state, messages, text, mode, query, model)):
            if not interactive:
                patch["local_memory_notice"] = True
            else:
                response = interrupt(await asyncio.to_thread(_card, text, key))
                choice = response.get(key) if isinstance(response, dict) else None
                if choice in ("yes", "no"):
                    patch["local_memory_answers"] = {**answers, who: choice}
                    patch["local_memory_mode"] = "open" if local or choice == "yes" else "closed"
    except (*store_errors(), AttributeError, LookupError, ImportError, LLMError):
        logger.warning("Local memory consent unavailable. Keeping local memories out.")

    async def read(fn, *args, **kwargs):
        with local_sharing(patch["local_memory_mode"]):
            return await asyncio.to_thread(fn, *args, **kwargs)

    return patch, read
