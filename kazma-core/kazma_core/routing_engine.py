"""Unified routing engine for the Kazma agent framework.

Provides a unified router that chains Semantic, Dialect-aware, and Capability-based
fallback routing in a single cohesive execution path.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kazma_core.documents.arabic import fold_for_search
from kazma_core.language_lock import language_by_words
from kazma_core.memory.query_terms import closed_word, normalised_word, text_words
from kazma_core.observability.log_words import words_for_log
from kazma_core.router import DialectRouter

# The swarm package imports this module (swarm/__init__ -> engine ->
# routing_engine), so nothing under kazma_core.swarm may be imported here at
# module level: importing a submodule runs the package first, which comes back
# for UnifiedRouter before it exists. A fresh `import kazma_core.routing_engine`
# failed that way until 2026-09-26 (scripts/check_fresh_imports.py).
if TYPE_CHECKING:
    from kazma_core.swarm.task import SwarmTask, WorkerCapabilities

__all__ = ["NoCapableWorkersError", "UnifiedRouter"]

logger = logging.getLogger(__name__)


class NoCapableWorkersError(ValueError):
    """Raised when no workers match the task requirements."""


def _tokenize(text: str) -> set[str]:
    """Keep worker and tool name separators, including hyphens."""
    return set(text_words(fold_for_search(text).replace("-", " ")))


@dataclass
class _ScoredWorker:
    """Internal holder for a worker name and its routing score."""

    name: str
    score: int


#: How long a route waits for the embedder before it answers by keywords
#: (a cold local model loads for longer; the next route finds it ready).
SEMANTIC_DEADLINE_S = 5.0


class UnifiedRouter:
    """Matches task requirements to worker capabilities using multiple strategies.

    Strategies applied sequentially (with dialect boosting):
    1. Semantic routing: the workers whose profile the task is about, by
       Kazma's embedder (``swarm/semantic_router.py``, Swarm audit SW-E10),
       in a thread, within :data:`SEMANTIC_DEADLINE_S`.
    2. Keyword fallback when no profile stands out, or the embedder is
       unavailable (said in the routing diagnostics and logged once).
    3. Break equal keyword scores by the worker's declared Arabic capability.

    The candidates are kept in ``task.metadata["routing_diagnostics"]``; the
    engine stores in ``task.workers`` only the workers that run.

    Usage::

        router = UnifiedRouter()
        selected = await router.route(task, available_workers)
    """

    DEFAULT_TOP_N: int = 5

    def __init__(self, semantic_router: Any = None) -> None:
        from kazma_core.swarm.semantic_router import get_semantic_router

        self._semantic_router = semantic_router if semantic_router is not None else get_semantic_router()
        self._dialect_router = DialectRouter()

    async def _semantic(self, prompt: str, profiles: list[dict[str, Any]]) -> Any:
        """The embedder's verdict, off the loop and within the deadline; a
        reason to route by keywords otherwise. Never raises."""
        from kazma_core.swarm.semantic_router import SemanticUnavailable, note_outcome

        try:
            outcome = await asyncio.wait_for(
                asyncio.to_thread(self._semantic_router.semantic_scores, prompt, profiles),
                timeout=SEMANTIC_DEADLINE_S)
        except TimeoutError:
            outcome = SemanticUnavailable("timeout", f"no answer within {SEMANTIC_DEADLINE_S:g} s")
        except Exception as exc:  # a router that is not the product's (tests, embedders)
            outcome = SemanticUnavailable("error", f"{type(exc).__name__}: {exc}"[:300])
        note_outcome(outcome)
        return outcome

    async def route(
        self,
        task: SwarmTask,
        available_workers: list[dict[str, Any]],
    ) -> list[str]:
        """Route a task to the best-suited workers.

        Args:
            task: The swarm task to route.
            available_workers: List of worker info dicts, each containing
                at least ``"name"`` and ``"capabilities"`` (a
                :class:`WorkerCapabilities` instance).

        Returns:
            A list of selected worker names, sorted by relevance score
            (highest first).

        Raises:
            NoCapableWorkersError: If ``workers=["auto"]`` and no workers
                match the task requirements.
        """
        if not self._is_auto_routing(task):
            return list(task.workers)

        if not available_workers:
            raise NoCapableWorkersError("No capable workers available for auto-routing.")

        from kazma_core.swarm.semantic_router import SemanticScores

        top_n = self._resolve_top_n(task)

        # Build consistent profiles for semantic & dialect routing
        worker_profiles = self._build_worker_profiles(available_workers)

        dialect_detected = None
        dialect_confidence = 0.0

        # ── 1. Dialect Detection ──
        try:
            token_result = await asyncio.to_thread(self._dialect_router.tokenizer.tokenize, task.prompt)
            dialect_detected = token_result.dialect.dialect
            dialect_confidence = float(token_result.dialect.confidence)
        except Exception as exc:
            logger.debug("[UnifiedRouter] Dialect tokenization for diagnostics failed: %s", exc)

        # ── 2. Semantic routing: Kazma's embedder, off the loop (SW-E07, SW-E10) ──
        semantic = await self._semantic(task.prompt, worker_profiles)
        semantic_ok = isinstance(semantic, SemanticScores)
        semantic_scores: dict[str, float] = dict(semantic.similarities) if semantic_ok else {}
        semantic_evidence: dict[str, float] = dict(semantic.evidence) if semantic_ok else {}
        scored_names: list[str] = list(semantic.matches) if semantic_ok else []
        strategy = "semantic" if scored_names else "keyword"

        # Calculate keyword overlaps for ALL workers for routing diagnostics
        keyword_overlaps: dict[str, int] = {}
        requirements_tokens = self._extract_requirement_tokens(task)
        for worker_info in available_workers:
            name = worker_info["name"]
            capabilities = worker_info["capabilities"]
            overlap = self._score_worker(requirements_tokens, capabilities)
            keyword_overlaps[name] = int(overlap)

        # ── 3. Keyword fallback: no profile stands out, or no embedder ──
        dialect_boosts: dict[str, int] = {}
        if scored_names:
            # The embedder owns both admission and order, even for close scores.
            base_score_map = {name: (len(scored_names) - i) * 10 for i, name in enumerate(scored_names)}
        else:
            base_score_map = {name: overlap * 10 for name, overlap in keyword_overlaps.items() if overlap}
            if dialect_confidence >= 0.3 and language_by_words(" ".join(text_words(task.prompt))) == "ar":
                candidates = [p for p in worker_profiles if p["name"] in base_score_map]
                dialect_boosts = self._calculate_dialect_boosts(dialect_detected, candidates)
            scored_names = sorted(base_score_map, key=lambda name: (
                base_score_map[name], dialect_boosts.get(name, 0)), reverse=True)

        selected_names = scored_names[:top_n]

        # ── 4. Routing diagnostics: every candidate and why (SW-E10) ──
        # Written before a refusal too: why a task went to the autoscaler is
        # read here. The engine names in task.workers only what runs.
        diagnostics: dict[str, Any] = {
            "strategy_used": strategy,
            "candidates": list(selected_names),
            "semantic": ({"available": True, "model": semantic.model, "matches": list(semantic.matches),
                          "unprofiled": list(semantic.unprofiled)}
                         if semantic_ok else
                         {"available": False, "reason": semantic.reason, "detail": semantic.detail}),
            "dialect_detected": dialect_detected if (dialect_detected in ("kw", "msa") and dialect_confidence >= 0.3) else None,
            "dialect_confidence": dialect_confidence if (dialect_detected in ("kw", "msa") and dialect_confidence >= 0.3) else 0.0,
            "scores": {}
        }
        for worker_info in available_workers:
            name = worker_info["name"]
            diagnostics["scores"][name] = {
                "semantic_similarity": round(float(semantic_scores.get(name, 0.0)), 4),
                "semantic_evidence": round(float(semantic_evidence.get(name, 0.0)), 4),
                "keyword_overlap": int(keyword_overlaps.get(name, 0)),
                "dialect_boost": int(dialect_boosts.get(name, 0)),
                "final_score": int(base_score_map.get(name, 0) + dialect_boosts.get(name, 0)),
            }
        task.metadata["routing_diagnostics"] = diagnostics

        if not selected_names:
            logger.warning(
                "[RoutingEngine] No capable workers matched (%s). Task prompt: %s; available workers: %s",
                strategy, words_for_log(task.prompt), [w['name'] for w in available_workers],
            )
            raise NoCapableWorkersError(
                "No capable workers matched the task requirements. "
                "Please check worker capabilities and try again."
            )

        logger.info(
            "[UnifiedRouter] auto-routed task '%s' (%s) to %s",
            task.id,
            strategy,
            selected_names,
        )

        return selected_names

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _is_auto_routing(task: SwarmTask) -> bool:
        """Return True when the task requests automatic worker routing."""
        return list(task.workers) == ["auto"]

    @staticmethod
    def _resolve_top_n(task: SwarmTask) -> int:
        """Return the maximum number of workers to select."""
        raw = task.metadata.get("top_n")
        if raw is not None:
            try:
                return max(1, int(raw))
            except (TypeError, ValueError):
                pass
        return UnifiedRouter.DEFAULT_TOP_N

    @staticmethod
    def _build_worker_profiles(available_workers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Translate worker info dicts into profiles for Semantic/Dialect logic.

        The engine's list carries each worker's system prompt and, for an
        autoscaler instance, its template (``SwarmEngine.
        _build_available_workers_list``): what semantic routing describes a
        worker by (``semantic_router.profile_text``)."""
        profiles = []
        for w in available_workers:
            caps = w.get("capabilities")
            expertise = []
            roles = []
            system_prompt = ""

            if caps:
                expertise = getattr(caps, "expertise", [])
                role = getattr(caps, "role", "") or w.get("role", "")
                roles = [role] if role else []
                system_prompt = (w.get("system_prompt", "") or getattr(caps, "system_prompt", "")
                                 or role)
            else:
                expertise = w.get("expertise", [])
                roles = w.get("roles", []) or ([w.get("role")] if w.get("role") else [])
                system_prompt = w.get("system_prompt", "") or w.get("role", "")

            profiles.append({
                "name": w["name"],
                "template": w.get("template") or "",
                "expertise": expertise,
                "roles": roles,
                "system_prompt": system_prompt,
            })
        return profiles

    @staticmethod
    def _calculate_dialect_boosts(dialect: str | None, candidates: list[dict[str, Any]]) -> dict[str, int]:
        """An exact dialect breaks a tie first, general Arabic second."""
        if dialect not in ("kw", "msa"):
            return {}
        boosts = {}
        for profile in candidates:
            for label in (*profile["roles"], *profile["expertise"]):
                words = {normalised_word(w) if not w.isascii() else w for w in _tokenize(label)}
                arabic = bool(words & {"arabic", "عربي", "عربيه"})
                gulf = bool(words & {"kw", "kuwaiti", "gulf", "كويتي", "كويتيه", "خليجي", "خليجيه"})
                formal = bool(words & {"msa", "فصحي"}) or (arabic and bool(words & {"standard", "formal"}))
                gulf_dialect = gulf and (arabic or len(words) == 1 or words & {"dialect", "لهجه", "kw"})
                if (dialect == "msa" and formal) or (dialect == "kw" and gulf_dialect):
                    boosts[profile["name"]] = 2
                    break
                if arabic and not (formal or gulf):
                    boosts[profile["name"]] = 1
        return boosts

    def _keyword_route(self, task: SwarmTask, available_workers: list[dict[str, Any]]) -> list[str]:
        """Legacy capability-based keyword overlap routing."""
        requirements_tokens = self._extract_requirement_tokens(task)

        scored: list[_ScoredWorker] = []
        for worker_info in available_workers:
            name = worker_info["name"]
            capabilities: WorkerCapabilities = worker_info["capabilities"]
            score = self._score_worker(requirements_tokens, capabilities)
            if score > 0:
                scored.append(_ScoredWorker(name=name, score=score))

        scored.sort(key=lambda item: item.score, reverse=True)
        return [item.name for item in scored]

    @staticmethod
    def _extract_requirement_tokens(task: SwarmTask) -> set[str]:
        """Build a set of requirement tokens from the task's textual fields."""
        tokens: set[str] = set()

        if task.prompt:
            tokens |= _tokenize(task.prompt)
        if task.context:
            tokens |= _tokenize(task.context)

        requirements = task.metadata.get("requirements", [])
        if isinstance(requirements, list):
            for req in requirements:
                tokens |= _tokenize(str(req))

        return tokens

    @staticmethod
    def _score_worker(
        requirement_tokens: set[str],
        capabilities: WorkerCapabilities,
    ) -> int:
        """Score a worker's capabilities against the requirement tokens."""
        if not requirement_tokens:
            return 0

        capability_tokens: set[str] = set()

        for expertise_item in capabilities.expertise:
            capability_tokens |= _tokenize(expertise_item)

        if capabilities.role:
            capability_tokens |= _tokenize(capabilities.role)

        if capabilities.model_specialty:
            capability_tokens |= _tokenize(capabilities.model_specialty)

        for tool in capabilities.tools:
            capability_tokens |= _tokenize(tool)

        # Count a capability once even if the prompt uses several article forms.
        topics = {normalised_word(w) if not w.isascii() else w for w in capability_tokens}
        matches = {closed_word(w, topics)[1] for w in requirement_tokens}
        return len(matches - {""})
