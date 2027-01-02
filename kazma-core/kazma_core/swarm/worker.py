"""Worker abstractions for the SwarmManager.

One concrete implementation:

* **InProcessWorker** — calls the LLM directly via ModelRegistry for fast,
  in-process dispatch (shared model registry, token/cost tracking).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from abc import ABC, abstractmethod
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from kazma_core.cost_breaker import worker_breaker
from kazma_core.observability.log_words import error_for_log, words_for_log
from kazma_core.swarm.blackboard import SwarmDispatchContext
from kazma_core.swarm.handoff import (
    HANDOFF_TOOL_NAME,
    HandoffCall,
    HandoffRequest,
    HandoffTarget,
    current_handoff_offer,
    handoff_call,
    handoff_policy_refusal,
    handoff_tool_definition,
)
from kazma_core.swarm.middleware import ToolHistory, TruncationMiddleware
from kazma_core.swarm.task import WorkerCapabilities, WorkerResult
from kazma_core.swarm.wait_clock import bind_deadline, time_to_answer

__all__ = ["InProcessWorker", "SwarmWorker"]

logger = logging.getLogger(__name__)


def _history_failed(name: str, result: dict[str, Any]) -> bool:
    """Read the command status before truncation, without changing breaker inputs."""
    if "first_failed" in result:
        return bool(result["first_failed"])
    if result.get("is_error"):
        return True
    if name not in ("shell_exec", "python_exec"):
        return False
    from kazma_core.safety.prompt_fence import observation_text

    text = observation_text(result.get("content", ""))
    if name == "shell_exec":
        if text == "\n[exit code: 1]":  # grep found no matches
            return False
        return re.search(r"\n\[exit code: -?[1-9][0-9]*\]\Z", text, re.I) is not None
    # Docker's own sandbox line follows the line that says why it took over.
    return re.match(r"(?:\[sandbox: [^\n]*\]\n){0,2}\[exit code: -?[1-9]", text, re.I) is not None


@dataclass
class DeadlineFindings:
    """One dispatch, including replies from earlier attempts."""
    owner: asyncio.Task
    texts: dict[str, str | None] = field(default_factory=dict)  # each with its worker
    tokens: int = 0
    cost: float = 0.0
    worker: str = ""
    task_id: str = ""
    started: float = 0.0
    step: bool = False

    def results(self, shown: str = "") -> list[WorkerResult]:
        if not self.texts:
            return []
        # The step names its worker, so only that one's text, alone, needs no name.
        alone = f"[{shown}]\n" if self.step and set(self.texts.values()) == {shown} else ""
        return [WorkerResult(
            worker=self.worker, task_id=self.task_id, status="timeout",
            output="\n\n".join(text.removeprefix(alone) for text in self.texts),
            tokens_used=self.tokens, cost=self.cost, duration_seconds=time.monotonic() - self.started,
        )]


deadline_findings: ContextVar[DeadlineFindings | None] = ContextVar(
    "swarm_deadline_findings", default=None,
)

# Module-level tool-output truncator for the worker ReAct loop (Audit AC6).
_TRUNCATOR = TruncationMiddleware()


class _SpendingStopped(Exception):
    """A spending limit ended this worker; nothing is wrong with its provider."""


_task_lock = Lock()
_task_costs: dict[str, tuple[str, float]] = {}


class _Spending:
    def __init__(self, task: str, context: Any) -> None:
        self.task, self.task_id = task, ""
        self.thread = str((getattr(context, "metadata", None) or {}).get("source_thread_id") or "")

    def _task_cap(self) -> tuple[float, float]:
        from kazma_core.agent.task_ledger import get_ledger_store
        from kazma_core.agent.task_liveness import task_is_driven
        from kazma_core.agent.task_runtime_config import task_runtime_enabled
        from kazma_core.db.pg_helpers import store_errors

        try:
            ledger = get_ledger_store().active_for(self.thread, strict=True) if self.thread and task_runtime_enabled() else None
        except store_errors():
            from kazma_core.agent.turn_token_budget import _warn_once
            _warn_once("worker-task", "Worker task cost could not be checked")
            return 0, 0
        gone = ledger and ledger.task_state == "running" and not task_is_driven(self.thread)  # its turn died
        with _task_lock:
            previous, spent = _task_costs.get(self.thread, ("", 0.0))
            if not ledger or not ledger.task_id or ledger.task_state in ("done", "stopped", "failed"):
                _task_costs.pop(self.thread, None)
                return 0, 0
            if previous != ledger.task_id:
                _task_costs[self.thread] = ledger.task_id, 0.0
                spent = 0.0
            cap = 0 if gone or ledger.waits_for_information else float(ledger.budget.get("max_cost_usd") or 0)
            self.task_id = ledger.task_id if cap > 0 else ""
            return spent + float(ledger.spend.get("cost_usd") or 0), cap

    @staticmethod
    def message(task: str, cap: float) -> str:
        from kazma_core.language_lock import in_their_language
        return in_their_language(task,
            f"⚠️ Kazma's spending limit of ${cap:,.2f} stopped this worker. Send a new message or start again.",
            f"⚠️ بلغت كاظمه حد الإنفاق ({cap:,.2f}$)، فتوقف هذا العامل. أرسل رسالة جديدة أو ابدأ من جديد.")

    def _check(self) -> None:
        from kazma_core.agent.turn_token_budget import daily_limit_check, daily_refusal_text
        from kazma_core.language_lock import in_their_language

        daily = daily_limit_check()
        if daily.get("over"):
            raise _SpendingStopped(daily_refusal_text(
                self.task, float(daily.get("spent") or 0), float(daily.get("limit") or 0)))
        self.task_id = ""
        used, cap = self._task_cap()
        if self.task_id and used >= cap:
            raise _SpendingStopped(in_their_language(self.task,
                f"⚠️ This task's cost limit of ${cap:,.2f} is reached. Start a new task to continue.",
                f"⚠️ بلغت هذه المهمة حد تكلفتها ({cap:,.2f}$)، فابدأ مهمة جديدة للمتابعة."))
        if not self.task_id and (breaker := worker_breaker()).worker_should_halt():
            cap = breaker.hard_max_cost if breaker.hard_limit_reached() else breaker.max_cost
            raise _SpendingStopped(self.message(self.task, cap))

    async def ask(self) -> None:
        await asyncio.to_thread(self._check)  # settings, ledger and task reads

    def count(self, cost: float) -> None:
        if not self.task_id:
            return worker_breaker().record_cost(cost)
        with _task_lock:
            key, spent = _task_costs.get(self.thread, ("", 0.0))
            if key == self.task_id:
                _task_costs[self.thread] = key, spent + cost


#: A worker's tool rounds when its task came from a chat under
#: ``/unrestricted`` (``agent.unrestricted``): a 100-shop data collection ran
#: out of the 40 Research rounds in six minutes (live 2026-11-14). The task's
#: time limit still bounds it.
UNRESTRICTED_WORKER_ROUNDS = 400
#: Unrestricted allowance for tools without a paging or search limit.
UNRESTRICTED_TOOL_RESULT_CHARS = 16000


def worker_iteration_budget(thread_id: str | None = None) -> int:
    """Swarm worker ReAct ceiling from Settings / long-task, capped at Research (40).

    Workers must not inherit a 500-round mission wall — that would multiply
    cost across every dispatched worker. House default (often 15) applies;
    Research (40) is the hard cap -- except for a task the owner sent from a
    chat under ``/unrestricted``: :data:`UNRESTRICTED_WORKER_ROUNDS`. Reads
    settings: call it off the event loop.
    """
    from kazma_core.agent.unrestricted import is_unrestricted

    if is_unrestricted():
        return UNRESTRICTED_WORKER_ROUNDS
    try:
        from kazma_core.agent.long_task import resolve_turn_budgets

        # Research's old 40-round ceiling. A worker must not inherit a
        # Settings value above it (a 100-round chat times every worker).
        n = int(resolve_turn_budgets(thread_id)["max_iterations"])
        return max(5, min(40, n))
    except Exception:
        return 20


def _prompt_in_this_space(worker_name: str, prompt: str) -> str:
    """A worker's prompt as the space it runs in may see it (Spaces S1-15).

    Once Spaces is enforced: the prompt's own text; the lessons kept in the
    prompt itself (learned before Spaces was enforced: the owner's work) only
    in the owner's space; and the lessons this worker learned in this space
    (``self_improvement.worker_lessons``). With no space bound, no lessons.
    The caller fences every lesson. Blocking (the settings store).
    """
    from kazma_core.skills.self_improvement import worker_lessons
    from kazma_core.spaces.scope import OWNER_SPACE_ID, NoSpaceBound, require_space_id

    marker = "[SelfImprovement]"
    base, found, kept = prompt.partition(marker)
    try:
        here = require_space_id()
    except NoSpaceBound:
        return base.rstrip()
    lessons = [b.strip() for b in kept.split(marker) if b.strip()] if found and here == OWNER_SPACE_ID else []
    lessons += worker_lessons(worker_name, space=here)
    return base.rstrip() + "".join(f"\n\n{marker} {lesson}" for lesson in lessons)


def _utc_now_iso() -> str:
    """Return the current UTC time in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


def _effect_state_for(task_id: str, context: str | SwarmDispatchContext) -> dict[str, Any]:
    """The state a worker's dispatch *task_id* runs its tools' receipts
    under (``effect_journal.execute_effect``): its own thread and turn. A job
    a chat's dispatch started keys its calls by that dispatch
    (``metadata["effect_scope"]``, ``effect_journal.delegation_scope``): a run
    of it again after a restart cut it reads what the first run sent as the
    same work, and asks (the run-5 review)."""
    from kazma_core.agent.effect_journal import EFFECT_JOB_KEY, EFFECT_SCOPE_KEY
    from kazma_core.spaces.scope import require_space_id

    state: dict[str, Any] = {"thread_id": task_id, "tenant_id": require_space_id(), "created_at": task_id}
    scope = str((context.metadata or {}).get("effect_scope") or "") if isinstance(
        context, SwarmDispatchContext) else ""
    if scope:
        job = str(getattr(context, "task_id", "") or "") or task_id
        state.update({"thread_id": f"swarm-dispatch-{scope}", EFFECT_SCOPE_KEY: scope, EFFECT_JOB_KEY: job})
    return state


def _note_progress(context: str | SwarmDispatchContext, what: str) -> None:
    """Stamp the dispatching task's progress for the run supervisor.

    The engine's events (worker started / completed) are the only other
    stamps, so a single worker working through many model calls and tool
    rounds looked idle between them: the run supervisor judged a busy task
    "stalled" 600 s after its worker started (audit 2026-10-26 AUD-043).
    Each model reply and each finished tool call is meaningful progress.
    A dispatch outside the engine (no task id) stamps nothing.
    """
    task_id = context.task_id if isinstance(context, SwarmDispatchContext) else ""
    if not task_id:
        return
    from kazma_core.runs import progress

    progress.note(f"swarm_task:{task_id}", what)


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------

@dataclass
class SwarmWorker(ABC):
    """Abstract base for all swarm workers."""

    name: str
    role: str = ""
    model: str = ""
    provider: str = ""
    system_prompt: str = ""
    capabilities: WorkerCapabilities = field(default_factory=WorkerCapabilities)
    added_at: str = field(default_factory=_utc_now_iso, init=False)
    busy: bool = field(default=False, init=False)
    # Dispatches running now (Swarm audit SW-E12: busy was a bool, so a
    # short dispatch's end cleared it under a long one and the autoscaler
    # reaped the worker mid-dispatch). ``busy`` is ``in_flight > 0``.
    in_flight: int = field(default=0, init=False)
    last_task: str | None = field(default=None, init=False)
    last_heartbeat: str | None = field(default=None, init=False)
    logs: list[str] = field(default_factory=list, init=False)
    #: The space of each line of :attr:`logs` ("" for none), and of
    #: :attr:`last_task` (Spaces S1-15): a worker serves every space, and a
    #: line quoting one space's task is shown in that space only.
    log_spaces: list[str] = field(default_factory=list, init=False)
    last_task_space: str = field(default="", init=False)
    _running: bool = field(default=False, init=False, repr=False)

    @abstractmethod
    async def dispatch(
        self,
        task: str,
        context: str | SwarmDispatchContext = "",
    ) -> dict[str, Any]:
        """Send a task to this worker and return a result dict.

        Returns::

            {
                "worker": str,
                "task_id": str,
                "status": "success" | "error" | "timeout",
                "output": str,
                "error": str | None,
            }
        """
        ...

    @abstractmethod
    async def start(self) -> None:
        """Start / warm-up the worker."""
        ...

    @abstractmethod
    async def stop(self) -> None:
        """Shut down the worker gracefully."""
        ...

    async def status(self) -> dict[str, Any]:
        """Return health information."""
        return {
            "name": self.name,
            "role": self.role,
            "model": self.model,
            "provider": self.provider,
            "running": self._running,
        }

    @property
    def worker_type(self) -> str:
        """Return the UI-facing worker type label."""
        return "worker"

    def mark_dispatched(self, task: str, *, space: str = "") -> None:
        """Record dispatch metadata for status and logs; *space* is the
        task's (Spaces S1-15)."""
        self.in_flight += 1
        self.busy = True
        self.last_task = task
        self.last_task_space = str(space or "")
        self.last_heartbeat = _utc_now_iso()
        self._log(f"[{self.last_heartbeat}] Task dispatched: {task[:80]}", space)

    def mark_completed(self, status: str, *, space: str = "") -> None:
        """Record completion metadata for status and logs."""
        self.in_flight = max(0, self.in_flight - 1)
        self.busy = self.in_flight > 0
        self.last_heartbeat = _utc_now_iso()
        self._log(f"[{self.last_heartbeat}] Task completed with status={status}", space)

    def _log(self, line: str, space: str = "") -> None:
        # The two lists stay the same length: a line and its space.
        while len(self.log_spaces) < len(self.logs):
            self.log_spaces.insert(0, "")
        self.logs.append(line)
        self.log_spaces.append(str(space or ""))
        if len(self.logs) > 100:
            del self.logs[:len(self.logs) - 100]
            del self.log_spaces[:len(self.log_spaces) - 100]

    def logs_for(self, space: str) -> list[str]:
        """The log lines of *space* and those of no space (Spaces S1-15)."""
        spaces = [""] * (len(self.logs) - len(self.log_spaces)) + list(self.log_spaces)
        return [line for line, of in zip(self.logs, spaces, strict=True) if of in ("", space)]


# ---------------------------------------------------------------------------
# In-process (sub_agent)
# ---------------------------------------------------------------------------

class InProcessWorker(SwarmWorker):
    """Delegates tasks via :class:`kazma_core.agent.sub_agent.SubAgentManager`.

    Args:
        name:     Worker identifier.
        role:     Semantic role (e.g. ``backend_core``).
        manager:  A ``SubAgentManager`` instance (or ``None`` to use the
                   global singleton via ``get_sub_agent_manager``).
    """

    def __init__(
        self,
        name: str,
        role: str = "",
        model: str = "",
        provider: str = "",
        capabilities: WorkerCapabilities | None = None,
        manager: Any = None,
        system_prompt: str = "",
    ) -> None:
        super().__init__(
            name=name,
            role=role,
            model=model,
            provider=provider,
            system_prompt=system_prompt,
            capabilities=capabilities or WorkerCapabilities(role=role),
        )
        self._manager = manager

    def _get_manager(self) -> Any:
        if self._manager is not None:
            return self._manager
        # Lazy import to avoid circular deps
        from kazma_core.agent.sub_agent import get_sub_agent_manager
        mgr = get_sub_agent_manager()
        if mgr is None:
            raise RuntimeError(
                "SubAgentManager not initialised. "
                "Call set_sub_agent_manager() at app startup or pass manager= explicitly."
            )
        return mgr

    async def start(self) -> None:
        self._running = True
        logger.info("[InProcessWorker:%s] started", self.name)

    async def stop(self) -> None:
        self._running = False
        logger.info("[InProcessWorker:%s] stopped", self.name)

    @property
    def worker_type(self) -> str:
        """Return the UI-facing worker type label."""
        return "in-process"

    def _pinned_client(self, registry: Any) -> tuple[Any, str | None]:
        """The client of the provider this worker names, and its model by the
        name that row has for it (without the client's local routing tag, as
        for a bare name). No client: the registry looks for one. Blocking."""
        model, row = self.model or None, self.provider
        named = registry.split_model_ref(model)[0] if model and ":" in model else ""
        if named:
            entry = registry.get_provider(row) if row else None
            if entry is None:  # none given, or deleted since
                row, entry = named, registry.get_provider(named) or {}
            elif not entry.get("enabled", True):
                # Searching again by reference could override a disabled worker pin.
                raise RuntimeError("No provider available")
            if entry.get("enabled", True):
                model = registry.name_in_row(entry, model, reference=True)
        return (registry.get_client_by_provider(row, model=model) if row else None), model

    def _own_ref(self, registry: Any, client: Any) -> str:
        """The worker's own model as a reference, from the client it runs
        on: its provider row (the client's, else the one the registry built
        it for, else the worker's) and its model (the client's, else the
        worker's). "" when no model is known: nothing is pinned."""
        from kazma_core.model_refs import format_ref

        model = (str(getattr(getattr(client, "config", None), "model", "") or "").strip()
                 or str(self.model or "").strip())
        if not model:
            return ""
        named = getattr(client, "provider_name", "")
        provider = named if isinstance(named, str) and named else ""
        if not provider:
            lookup = getattr(registry, "provider_for_client", None)
            try:
                provider = str(lookup(client) or "") if callable(lookup) else ""
            except Exception as exc:  # noqa: BLE001 - a peek; the worker's own provider stands in
                logger.warning("[InProcessWorker:%s] could not read its client's provider (%s); "
                               "pinning its own provider name", self.name, type(exc).__name__)
        return format_ref(provider or self.provider or "", model)

    def _answering_ref(self, response: Any, fallback: str | None) -> str:
        """The model that answered *response* as a reference: the name the
        provider answered with, else the client's model, else the worker's
        own; with the worker's provider when it has one (the resolver finds
        the provider row of a bare name)."""
        from kazma_core.model_refs import format_ref

        model = str(getattr(response, "model", "") or "").strip() or str(fallback or "").strip()
        return format_ref(self.provider or "", model)

    async def _handoff(
        self,
        offer: Any,
        targets: tuple[HandoffTarget, ...],
        call: Any,
        calls_in_response: int,
        *,
        task: str,
        tokens_used: int,
        cost: float,
    ) -> dict[str, Any]:
        """Answer one ``handoff_to_worker`` call: raise the request, or return
        the tool's refusal for the model (the worker then carries on).

        A handoff is refused beside other tool calls (their results would be
        lost with the worker), for an unknown worker, without a reason, when
        the commitment layer's worker scope refuses the ``delegate`` act, and
        when the engine's cycle guard refuses the hop."""
        if calls_in_response > 1:
            return {
                "content": (
                    f"Error: call {HANDOFF_TOOL_NAME} on its own, after the other tools you "
                    "need have returned. The other calls in this response ran."
                ),
                "is_error": True,
                "outcome": "policy",
            }
        outcome = handoff_call(offer, targets, call.arguments, task=task)
        if isinstance(outcome, HandoffCall):
            refused = await asyncio.to_thread(handoff_policy_refusal, dict(call.arguments or {}))
            if refused is None:
                logger.info(
                    "[InProcessWorker:%s] hands off to '%s': %s",
                    self.name, outcome.worker, words_for_log(outcome.reason),
                )
                raise HandoffRequest(
                    target_worker=outcome.worker,
                    task=outcome.task,
                    context=outcome.context,
                    reason=outcome.reason,
                    tokens_used=tokens_used,
                    cost=cost,
                )
            outcome = f"Handoff refused: {refused.rstrip('.')}. Finish the task yourself."
        return {"content": outcome, "is_error": True, "outcome": "policy"}

    async def dispatch(
        self,
        task: str,
        context: str | SwarmDispatchContext = "",
    ) -> dict[str, Any]:
        """Dispatch a task to the LLM with tool-calling support.

        The worker runs a lightweight ReAct loop: it calls the LLM with
        available tools, executes any tool calls returned, feeds the results
        back into the conversation, and repeats until the model produces a
        final text response (or the iteration limit is reached).

        Dispatched by the engine, the model may also hand the task to another
        worker (``handoff_to_worker``, Swarm audit SW-E13): the worker then
        raises :class:`HandoffRequest` instead of returning, and the engine
        runs the target (``SwarmEngine._handle_handoff``).
        """
        import json as _json

        MAX_ITERATIONS = await asyncio.to_thread(worker_iteration_budget)  # a settings read (audit 2026-10-26 AUD-111)
        from kazma_core.agent.unrestricted import is_unrestricted

        truncator = (TruncationMiddleware(UNRESTRICTED_TOOL_RESULT_CHARS)
                     if await asyncio.to_thread(is_unrestricted) else _TRUNCATOR)
        task_id = f"swarm-{self.name}-{uuid.uuid4().hex}"
        from kazma_core.agent.effect_journal import EffectUncertain, execute_effect

        effect_state = _effect_state_for(task_id, context)
        logger.info("[InProcessWorker:%s] dispatching %s (model=%s)", self.name, task_id, self.model or "default")

        # This dispatch reads as a reader of its own: its "[ALREADY READ THIS
        # TURN]" notes are about its own reads, never the chat's or another
        # task's (FA-111), and they are dropped when it ends.
        from kazma_core.tools.file_read import enter_read_scope, leave_read_scope

        read_scope = enter_read_scope(task_id)
        # The model this worker's tools report as "the model I run on"
        # (context_info, config_read("model")): the worker's own answering
        # model, never the parent chat's pin or the install's default.
        from kazma_core.runtime.turn_model import (
            bind_answered_model,
            pin_turn_model,
            reset_answered_model,
            reset_turn_model,
        )

        answered_token = None
        pin_token = None

        # Initialize variables before try block so exception handler can access them safely
        total_tokens = 0
        total_cost = 0.0
        last_content = ""
        dispatch_started = time.monotonic()
        progress = deadline_findings.get()
        if progress is None or progress.owner is not asyncio.current_task():
            progress = DeadlineFindings(asyncio.current_task())
        spending = _Spending(task, context)

        def account(reply: Any) -> None:
            nonlocal total_tokens, total_cost
            from kazma_core.token_usage import token_counts

            counts = token_counts(getattr(reply, "usage", {}) or {})
            tokens = counts.prompt + counts.completion
            cost = getattr(reply, "cost_usd", 0.0) or 0.0
            total_tokens += tokens
            total_cost += cost
            spending.count(cost)
            if progress is not None and progress.owner is asyncio.current_task():
                progress.worker, progress.task_id = self.name, task_id
                progress.started = progress.started or dispatch_started
                progress.tokens += tokens
                progress.cost += cost
                if reply.content and reply.content.strip():
                    text = f"[{self.name}]\n{reply.content}" if progress.step else reply.content
                    progress.texts[text] = self.name

        try:
            from kazma_core.model_registry import get_model_registry
            registry = await asyncio.to_thread(get_model_registry)

            # Resolve the correct provider for this worker's model.
            # Priority: (1) worker's self.provider, (2) explicit model search
            # across all providers, (3) best-model-for-task when auto-spawned
            # with no model configured, (4) active/default provider fallback.
            provider, model = await asyncio.to_thread(self._pinned_client, registry)
            if provider is None and self.model:
                try:
                    provider = await asyncio.to_thread(registry.get_model, self.model)
                except Exception:
                    logger.debug(
                        "[InProcessWorker:%s] get_model(%s) failed, falling back to get_client",
                        self.name, self.model, exc_info=True,
                    )
                    provider = await asyncio.to_thread(registry.get_client, model=self.model)
            # (3) Auto-spawned worker with no model configured: classify the task
            # and pick the best AVAILABLE model for that task kind (user-defined
            # task default → heuristic best-match). Falls through to the active
            # profile if nothing suitable is found.
            if provider is None and not self.model and not self.provider:
                try:
                    from kazma_core.models.selection import select_provider_for_task

                    # The model defaults are settings reads (audit 2026-10-26 AUD-111).
                    chosen = await asyncio.to_thread(select_provider_for_task, registry, prompt=task)
                    if chosen is not None:
                        provider = chosen
                        logger.info(
                            "[InProcessWorker:%s] auto-selected model for task kind (prompt-classified)",
                            self.name,
                        )
                except Exception:
                    logger.debug(
                        "[InProcessWorker:%s] best-model selection failed, using active profile",
                        self.name, exc_info=True,
                    )
            if provider is None:
                # The person's own model when they have one (Spaces S2-03):
                # an identity read, off the loop.
                provider = await asyncio.to_thread(registry.get_client)

            if provider is None:
                return {"worker": self.name, "task_id": task_id, "status": "error", "output": "", "error": "No provider available"}

            # The worker's own model is this run's pin: the parent chat's pin
            # rode in with the context (detached_context), so its tools' own
            # model calls (running_client: mail analysis, research,
            # translation) went to the chat's model -- a worker on a local
            # model for a private task sent the mail to the chat's cloud
            # provider (the recheck of f13357c70). get_client, running_model
            # and running_client now agree on the worker's model.
            pin_token = pin_turn_model(self._own_ref(registry, provider))

            # NOTE: do NOT mutate provider.config.timeout here. The provider is a
            # process-wide cached singleton shared by the main agent, every other
            # worker, compaction, and cron — mutating its config permanently
            # raised every LLM call's timeout to 180s and was never restored
            # (audit finding). It was also ineffective: the httpx client bakes
            # config.timeout in at first construction (_get_client) and is then
            # cached, so by the time a worker runs the client already exists
            # with the original timeout. A per-worker longer timeout would need
            # a dedicated provider instance; until then the configured timeout
            # applies uniformly and safely.

            # ── Tool definitions ──────────────────────────────────────
            tool_defs: list[dict[str, Any]] = []
            tool_registry = None
            try:
                from kazma_core.agent.tool_registry import get_tool_registry
                tool_registry = get_tool_registry()
                all_defs = tool_registry.get_tool_definitions()
                allowed = getattr(self.capabilities, "tools", None) or []
                if allowed:
                    allowed_set = set(allowed)
                    tool_defs = [
                        td for td in all_defs
                        if td["function"]["name"] in allowed_set
                    ]
                else:
                    tool_defs = all_defs
                # A worker runs in its task's space: no host tool it may not
                # have there is offered (Spaces S1-20); its call is refused too.
                from kazma_core.spaces.scope import spaces_enforced

                if spaces_enforced():
                    from kazma_core.spaces.tools import offered_here

                    unfiltered, tool_defs = tool_defs, []  # fail closed: no list, no tools
                    tool_defs = await asyncio.to_thread(offered_here, unfiltered)
            except Exception:
                logger.debug(
                    "[InProcessWorker:%s] tool registry unavailable, proceeding without tools",
                    self.name, exc_info=True,
                )

            # ── Handoff (Swarm audit SW-E13) ──────────────────────────
            # Offered while the engine dispatches this worker and another
            # worker could take the task on; a tool whitelist must name it.
            handoff = current_handoff_offer()
            handoff_targets: tuple[HandoffTarget, ...] = ()
            whitelist = getattr(self.capabilities, "tools", None) or []
            if handoff is not None and (not whitelist or HANDOFF_TOOL_NAME in whitelist):
                handoff_targets = handoff.targets()
            if handoff_targets:
                tool_defs = [*tool_defs, handoff_tool_definition(handoff_targets)]

            # ── Build initial messages ─────────────────────────────────
            messages: list[dict[str, Any]] = []
            system_prompt = None
            context_text = ""
            if isinstance(context, SwarmDispatchContext):
                system_prompt = context.system_prompt
                context_text = context.text
            elif context:
                context_text = str(context)

            if not system_prompt and self.system_prompt:
                system_prompt = self.system_prompt

            from kazma_core.spaces.scope import spaces_enforced

            if spaces_enforced():
                # A worker serves every space: its lessons are the space's
                # it runs in, never another's (Spaces S1-15).
                system_prompt = await asyncio.to_thread(_prompt_in_this_space, self.name, system_prompt or "")

            if system_prompt:
                # The worker Soul may carry accumulated [SelfImprovement] deltas
                # derived from UNTRUSTED tool/web output. Split the trusted base
                # prompt from the deltas and fence only the untrusted deltas, so
                # a poisoned delta can't be obeyed as an instruction. (Audit AC2
                # — previously the whole prompt, deltas included, was injected
                # raw.)
                _SI_MARKER = "[SelfImprovement]"
                if _SI_MARKER in system_prompt:
                    base_soul, _, deltas = system_prompt.partition(_SI_MARKER)
                    base_soul = base_soul.rstrip()
                    if deltas.strip():
                        from kazma_core.safety.prompt_fence import format_untrusted_block

                        fenced = format_untrusted_block(
                            _SI_MARKER + deltas, source="self_improvement"
                        )
                        system_prompt = f"{base_soul}\n\n{fenced}" if base_soul.strip() else fenced
                messages.append({"role": "system", "content": system_prompt})

            # Branding + product family (short) so Arabic replies use كاظمه.
            try:
                from kazma_core.product_knowledge import identity_line

                messages.append(
                    {
                        "role": "system",
                        "content": (
                            f"{identity_line()} You are a swarm worker named "
                            f"{self.name} inside the Kazma framework. Prefer "
                            "workspace tools and accurate product terminology."
                        ),
                    }
                )
            except Exception:
                logger.debug(
                    "[InProcessWorker:%s] product identity injection skipped",
                    self.name, exc_info=True,
                )

            # ── Environment awareness (IDE/workspace/repo/tools) ──────
            # Inject a dedicated env-context system message so the worker
            # knows where the workspace is, what repo/branch it's in, and
            # which tools it has. Without this, workers get stuck on
            # discovery — they had the tools but no prompt ever told them.
            try:
                from kazma_core.ide.env_context import build_env_context

                # Honor per-task workspace_id (Phase 3) if present on the
                # dispatch context metadata.
                ws_id = None
                if isinstance(context, SwarmDispatchContext):
                    ws_id = context.metadata.get("workspace_id")
                env_block = await build_env_context(workspace_id=ws_id)
                if env_block:
                    messages.append({"role": "system", "content": env_block})
            except Exception:
                logger.debug(
                    "[InProcessWorker:%s] env context injection skipped",
                    self.name, exc_info=True,
                )

            user_content = task
            if context_text:
                user_content = f"{task}\n\n--- Context ---\n{context_text}"
            functions = [td["function"] for td in tool_defs]
            paged = {fn["name"] for fn in functions if "offset" in fn.get("parameters", {}).get("properties", {})}
            offered = {fn["name"] for fn in functions}
            if "read_url_to_file" in offered:
                messages.append({"role": "system", "content": "Use read_url to read pages. "
                                 "Use read_url_to_file only when the task asks for a saved file."})
            history = ToolHistory()
            messages.append({"role": "user", "content": user_content})

            # ── ReAct loop ────────────────────────────────────────────
            final_output = ""
            executed_tools: dict[str, tuple[str, bool]] = {}
            _circuit_breaker_tripped = False
            _consecutive_tool_failures = 0
            # Refused before anything ran: counted on their own allowance
            # (tool_loop_breaker.REFUSAL_ALLOWANCE), never as hard failures.
            _consecutive_refusals = 0
            _refused_signatures: list[str] = []

            early = False
            final_iteration = None
            for iteration in range(1, MAX_ITERATIONS + 1):
                if iteration > 1 and time_to_answer():
                    final_iteration = iteration
                    break
                # Resilient LLM call: transient retries + model failover chain
                # + per-call ledger (audit: swarm workers previously had only
                # a fixed 2s/4s retry and no failover).
                from kazma_core.agent.resilient_chat import resilient_chat

                response = await resilient_chat(
                    provider,
                    before_call=spending.ask,
                    messages=messages,
                    tools=tool_defs if tool_defs else None,
                    model=model,
                    max_attempts=3,
                    backoff_base=2.0,
                    thread_id=task_id,
                    iteration=iteration,
                    label=f"InProcessWorker:{self.name}",
                )
                _note_progress(context, "worker_model_reply")
                reset_answered_model(answered_token)
                fallback_model = getattr(provider, "model", "") or model
                answered_token = bind_answered_model(self._answering_ref(response, fallback_model))

                # Accumulate token/cost across all iterations.
                # Sum ONLY prompt_tokens + completion_tokens — NOT
                # total_tokens (which equals their sum, causing ~2x
                # over-counting if summed alongside them).
                # The one reading (token_counts): Gemini's thinking is beside
                # its completion and billed as output.
                account(response)

                # No tool calls → final response
                if not response.tool_calls:
                    final_output = response.content or last_content
                    break

                # Track any content the model produced alongside tool calls
                # so partial progress isn't lost on a later-iteration failure.
                if response.content and response.content.strip():
                    last_content = response.content

                logger.info(
                    "[InProcessWorker:%s] iteration %d — %d tool call(s): %s",
                    self.name, iteration, len(response.tool_calls),
                    [tc.name for tc in response.tool_calls],
                )

                # Append the assistant message (with tool_calls block).
                # tool_calls is guaranteed truthy here (we checked above).
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": response.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": _json.dumps(tc.arguments),
                            },
                        }
                        for tc in response.tool_calls
                    ],
                }
                messages.append(assistant_msg)

                # Execute each tool call; score breaker once per round (batch).
                from kazma_core.agent.tool_loop_breaker import tool_signature, update_breaker

                batch_results: list[dict[str, Any]] = []
                batch_meta: list[tuple[Any, dict[str, Any]]] = []

                for tc in response.tool_calls:
                    if time_to_answer():
                        break
                    effect_state["iteration"] = iteration
                    if handoff_targets and tc.name == HANDOFF_TOOL_NAME:
                        # Not a registry tool: the worker stops here and the
                        # engine dispatches the target (worker_dispatch).
                        result = await self._handoff(
                            handoff, handoff_targets, tc, len(response.tool_calls),
                            task=task, tokens_used=total_tokens, cost=total_cost,
                        )
                    elif _circuit_breaker_tripped:
                        logger.warning(
                            "[InProcessWorker:%s] Circuit breaker is active! Bypassing tool execution for '%s'.",
                            self.name, tc.name
                        )
                        result = {
                            "content": "SYSTEM OVERRIDE: Tool blocked due to consecutive hard tool failures. Synthesize final answer now.",
                            "is_error": True,
                        }
                    else:
                        from kazma_core.agent.tool_registry import typed_tool_arguments

                        tc.arguments = typed_tool_arguments(tool_registry, tc.name, tc.arguments)
                        tc_args_str = _json.dumps(tc.arguments, sort_keys=True)
                        tc_key = f"{tc.name}:{tc_args_str}"

                        # 1. Loop-Prevention Intercept
                        if tc_key in executed_tools and tc_key in history.reread:
                            history.reread.remove(tc_key)
                            cached, failed = executed_tools[tc_key]
                            result = {"content": cached, "is_error": failed}
                        elif tc_key in executed_tools:
                            prev_res, first_failed = executed_tools[tc_key]
                            logger.warning(
                                "[InProcessWorker:%s] Loop detected! Tool '%s' called with identical args.",
                                self.name, tc.name
                            )
                            result_content = (
                                f"System Note: You already executed '{tc.name}' with these identical arguments. "
                                f"First call {'failed' if first_failed else 'done'}. "
                                f"The previous result was: '{prev_res}'. "
                                f"Repeating this call is forbidden and will not change the outcome. "
                                f"Please either try a different search query variation, use an alternative tool, "
                                f"or formulate your final response using available knowledge."
                            )
                            # Loop intercept is policy/control, not tool death
                            result = {
                                "content": result_content,
                                "first_failed": first_failed,
                                "is_error": True,
                                "outcome": "policy",
                            }
                        else:
                            # 2. Fresh Tool Execution
                            if tool_registry is None:
                                result = {
                                    "content": "Tool execution unavailable: registry not loaded.",
                                    "is_error": True,
                                }
                            else:
                                try:
                                    # Per-tool active time limit (audit:
                                    # workers previously awaited tools with
                                    # no bound — a hung tool stalled the whole
                                    # swarm task until the engine reaper).
                                    import asyncio as _aio

                                    from kazma_core.agent.graph_helpers import _resolve_tool_timeout

                                    _t = await _aio.to_thread(_resolve_tool_timeout, tc.name)  # audit 2026-10-26 AUD-111
                                    if time_to_answer():
                                        break
                                    if _t and _t > 0:
                                        async with _aio.timeout(_t) as timer:
                                            with bind_deadline(timer):
                                                result = await execute_effect(
                                                    tool_registry, effect_state,
                                                    {"id": tc.id, "name": tc.name}, tc.arguments,
                                                )
                                    else:
                                        result = await execute_effect(tool_registry, effect_state,
                                                                      {"id": tc.id, "name": tc.name}, tc.arguments)
                                    executed_tools[tc_key] = (result.get("content", ""), _history_failed(tc.name, result))
                                except EffectUncertain as exc:
                                    raise exc.for_call(tc.name, tc.arguments)
                                except TimeoutError:
                                    from kazma_core.safety.side_effects import is_read_only

                                    if not is_read_only(tc.name):
                                        raise EffectUncertain(
                                            "A mutating tool timed out. Its effects are unknown; inspect the target.",
                                            kind="timeout",
                                        ).for_call(tc.name, tc.arguments) from None
                                    logger.error(
                                        "[InProcessWorker:%s] tool %s timed out",
                                        self.name, tc.name,
                                    )
                                    result = {
                                        "content": (
                                            f"Error: Tool '{tc.name}' timed out and was aborted. "
                                            "Do NOT retry the identical call — narrow the scope or "
                                            "choose a different tool."
                                        ),
                                        "is_error": True,
                                    }
                                except Exception as exc:
                                    logger.error("[InProcessWorker:%s] tool %s execution failed: %s",
                                                 self.name, tc.name, error_for_log(exc))
                                    result = {
                                        "content": f"Tool execution error: {tc.name}",
                                        "is_error": True,
                                    }

                    _note_progress(context, "worker_tool_call")
                    batch_results.append(result)
                    batch_meta.append((tc, result))

                # 3. Typed breaker — max +1 hard credit per iteration batch
                if len(batch_meta) < len(response.tool_calls):
                    # Only advertise calls that have a matching tool response.
                    final_iteration = iteration + 1
                    if batch_meta:
                        assistant_msg["tool_calls"] = assistant_msg["tool_calls"][:len(batch_meta)]
                    elif (assistant_msg["content"] or "").strip():
                        del assistant_msg["tool_calls"]
                    else:
                        messages.pop()
                if batch_results and not _circuit_breaker_tripped:
                    _keyed = [
                        {**r, "tool_call_id": r.get("tool_call_id") or str(tc.id or i)}
                        for i, (tc, r) in enumerate(batch_meta)
                    ]
                    bstate, stamped = update_breaker(
                        _consecutive_tool_failures,
                        _keyed,
                        previous_refusals=_consecutive_refusals,
                        previous_refused_signatures=_refused_signatures,
                        signatures_by_id={
                            str(r["tool_call_id"]): tool_signature(tc.name, tc.arguments or {})
                            for (tc, _), r in zip(batch_meta, _keyed, strict=True)
                        },
                    )
                    _consecutive_tool_failures = bstate.consecutive_hard_rounds
                    _consecutive_refusals = bstate.consecutive_refusal_rounds
                    _refused_signatures = bstate.refused_signatures
                    if bstate.tripped:
                        logger.warning(
                            "[InProcessWorker:%s] Circuit breaker tripped (%s): %d hard rounds, %d refused rounds.",
                            self.name,
                            bstate.tripped_by or "hard",
                            _consecutive_tool_failures,
                            _consecutive_refusals,
                        )
                        _circuit_breaker_tripped = True
                    batch_results = stamped
                    batch_meta = [
                        (tc, stamped[i]) for i, (tc, _) in enumerate(batch_meta)
                    ]

                for tc, result in batch_meta:
                    args = tc.arguments or {}
                    offset = str(args.get("start_line") or args.get("offset") or 0).strip()
                    _truncated = truncator.process(
                        tc.name, result.get("content", ""), paged=tc.name in paged, tools=offered,
                        offset=int(offset) if offset.isdecimal() and len(offset) < 19 else 0,
                    )
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": _truncated.output,
                    })
                    history.add(messages, assistant_msg, f"{tc.name}:{_json.dumps(tc.arguments, sort_keys=True)}",
                                _history_failed(tc.name, result))

            else:
                logger.info("[InProcessWorker:%s] Max iterations hit — forcing final synthesis", self.name)
                final_iteration = MAX_ITERATIONS + 1

            if final_iteration is not None:
                from kazma_core.agent.resilient_chat import resilient_chat
                from kazma_core.web_acquire.research_llm import FrozenFailover

                early = time_to_answer()
                fallback = last_content or "Max tool-use iterations reached without a final answer."
                try:
                    instruction = (
                        "Little time remains. Give a complete but short answer from the evidence so far. "
                        "Any requested tools without results did not run. Do not claim they were done. "
                        "Do not call any tools."
                        if early else
                        "Provide your complete final answer now based on all the research above. "
                        "Do not call any tools. Write the full report."
                    )
                    _final_msgs = [*messages, {"role": "user", "content": instruction}]
                    # Through resilient_chat like every turn of the loop:
                    # the per-call ledger row (the task's id as thread),
                    # transient retries and the failover chain. A bare
                    # ``provider.chat`` here wrote no ledger row, so this
                    # call's cost was missing from the ledger, and one
                    # transient error lost the answer (audit 2026-10-26
                    # AUD-119).
                    _final_resp = await resilient_chat(
                        provider,
                        before_call=spending.ask,
                        messages=_final_msgs,
                        tools=None,
                        model=model,
                        max_attempts=1 if early else 3,
                        frozen_failover=FrozenFailover((), 0) if early else None,
                        backoff_base=2.0,
                        thread_id=task_id,
                        iteration=final_iteration,
                        label=f"InProcessWorker:{self.name}:final",
                        # The whole report is the answer: hidden reasoning
                        # spent half of a 16,384-token limit and cut it off
                        # (live 2026-11-14). resilient_chat passes the switch
                        # only to a client that takes it.
                        reasoning="off",
                    )
                    final_output = _final_resp.content or fallback
                    account(_final_resp)
                    if early and not (_final_resp.content or "").strip():
                        raise ValueError("Worker returned no final answer")
                except _SpendingStopped:
                    raise
                except Exception as exc:
                    if early:
                        last_content = "\n\n".join(
                            m["content"] for m in messages
                            if m["role"] == "assistant" and (m.get("content") or "").strip()
                        )
                        raise
                    logger.warning(
                        "[InProcessWorker:%s] final answer at the limit failed (%s); "
                        "returning the last partial answer",
                        self.name, type(exc).__name__,
                    )
                    final_output = fallback

            return {
                "worker": self.name,
                "task_id": task_id,
                "status": "success",
                "output": final_output,
                "stopped_early": early,
                "error": None,
                "tokens_used": total_tokens,
                "cost": total_cost,
                "duration_seconds": time.monotonic() - dispatch_started,
            }
        except _SpendingStopped as stop:
            return {
                "worker": self.name, "task_id": task_id, "status": "partial", "retryable": False,
                "output": "\n\n".join([str(stop), *progress.texts]), "error": str(stop),
                "tokens_used": total_tokens, "cost": total_cost,
                "duration_seconds": time.monotonic() - dispatch_started,
            }
        except HandoffRequest:
            raise  # the engine hands the task on (worker_dispatch catches it)
        except EffectUncertain as exc:
            # The task ends on the person's answer: what was tried, what may
            # or may not have happened, how to check -- in the language of
            # the task (agent.unknown_outcome, 2026-12: the note alone, in
            # English). Never retried (``retry_safe`` False).
            from kazma_core.agent.unknown_outcome import unknown_outcome_answer

            logger.error("[InProcessWorker:%s] effect withheld for %s: %s", self.name, exc.tool or "a tool", error_for_log(exc))
            answer = await asyncio.to_thread(unknown_outcome_answer, exc.tool, exc.arguments, exc.kind,
                                             user_text=task, reason=exc.reason)
            return {
                "worker": self.name, "task_id": task_id, "status": "error",
                "output": "", "error": answer, "retry_safe": False,
                "tokens_used": total_tokens, "cost": total_cost,
                "duration_seconds": time.monotonic() - dispatch_started,
            }
        except Exception as exc:
            logger.error("[InProcessWorker:%s] dispatch failed: %s", self.name, error_for_log(exc))
            # Preserve partial progress: if the ReAct loop accumulated
            # any content before the exception, return it rather than
            # discarding everything.  The accumulated tokens/cost are
            # also retained for accurate accounting.
            return {
                "worker": self.name,
                "task_id": task_id,
                "status": "error",
                "output": last_content if last_content else "",
                "error": str(exc)[:500],
                "tokens_used": total_tokens,
                "cost": total_cost,
                "duration_seconds": time.monotonic() - dispatch_started,
            }
        finally:
            reset_answered_model(answered_token)
            reset_turn_model(pin_token)
            leave_read_scope(read_scope)
