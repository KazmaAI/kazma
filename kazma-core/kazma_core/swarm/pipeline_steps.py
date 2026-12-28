"""Resolve whole-pipeline aliases and check every numbered worker before execution."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

PIPELINE_WORDS = {
    "swarm.pipeline_empty": {"en": "Pipeline requires at least one worker.",
                             "ar": "تتطلب السلسلة عاملًا واحدًا على الأقل."},
    "swarm.pipeline_choose": {"en": "Step {n} has no worker yet. Choose a worker.",
                              "ar": "المرحلة {n} بلا عامل حتى الآن. اختر عاملًا."},
    "swarm.pipeline_unknown": {"en": "Step {n} is assigned to unregistered worker '{name}'.",
                               "ar": "العامل «{name}» في المرحلة {n} غير مسجّل."},
    "swarm.pipeline_off": {"en": "Step {n}. {reason}", "ar": "المرحلة {n}. {reason}"},
}


def pipeline_steps(
    engine: Any, names: list[str], *, lang: str, on_demand: bool = False,
) -> tuple[list[str], list[str]]:
    """Return all workers in order or no workers and every refusal. Never compact steps."""
    from kazma_core.swarm.registry import worker_refusal

    if len(names) == 1 and isinstance(names[0], str):
        alias = names[0].lower()
        if alias == "auto":
            return ["auto"], []
        if alias in ("all", "*"):
            names = list(engine.worker_names) if engine is not None else []
    if not names:
        return [], [PIPELINE_WORDS["swarm.pipeline_empty"][lang]]
    templates = set()
    if on_demand and any(engine.get_worker(name) is None for name in names):
        if (scaler := engine.get_autoscaler()) is not None:
            templates = {template.name for template in scaler.list_templates()}
    errors = []
    for n, name in enumerate(names, 1):
        if not isinstance(name, str) or not name.strip() or name.lower() == "auto":
            errors.append(PIPELINE_WORDS["swarm.pipeline_choose"][lang].format(n=n))
        elif reason := worker_refusal(name, engine=engine, lang=lang):
            errors.append(PIPELINE_WORDS["swarm.pipeline_off"][lang].format(n=n, reason=reason))
        elif engine is None or (engine.get_worker(name) is None and name not in templates):
            errors.append(PIPELINE_WORDS["swarm.pipeline_unknown"][lang].format(n=n, name=name))
    return ([], errors) if errors else (list(names), [])
