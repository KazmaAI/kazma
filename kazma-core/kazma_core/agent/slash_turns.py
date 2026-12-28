"""Work slashes become graph turns — control slashes stay instant.

A *control* slash (help / list / status) is answered without the LLM.
A *work* slash (research a topic, dispatch a swarm, …) is rewritten into
plain user text so the supervisor + HITL + memory run. Fast because the
rewrite is precise, not because we skip the brain.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = ["bare_swarm_task", "is_control_slash", "rewrite_work_slash"]

_SWARM_CONTROL: Final[frozenset[str]] = frozenset({
    "", "help", "status", "list", "ls", "config",
})
_RESEARCH_CONTROL: Final[frozenset[str]] = frozenset({
    "", "help", "status",
})
_IDE_WORK: Final[frozenset[str]] = frozenset({"swarm"})
# ``/kb`` is never rewritten: the gateway's ``_try_kb_command`` handles every
# subcommand deterministically, admin-gated where it changes the library
# (Knowledge audit KB-S07: the rewrite sent add/crawl/refresh/delete to the
# model, and no handler ran).
_SKILL_WORK: Final[frozenset[str]] = frozenset({
    "install", "uninstall", "activate",
})

_BARE_SWARM_PREFIX = re.compile(
    r"(?:(?:use|ask|tell)\s+(?:the\s+)?swarm\s+to\s+|"
    r"(?P<let>let\s+(?:the\s+)?swarm\s+)(?P<to>to\s+)?|"
    r"swarm\s*:\s*)",
    re.IGNORECASE,
)


# Without "to", the words after "let the swarm" may describe the swarm.
# Accept only explicit actions in this form. Other tasks can use "swarm:".
_LET_ACTIONS = frozenset("""
    analyse analyze audit build check compare create explain find fix list paint read research
    review run search show summarise summarize test translate verify write
    افحص افحصي راجع راجعي اكتب اكتبي ترجم ترجمي اقرأ اقرئي قارن قارني ابحث ابحثي اعرض اعرضي
    حلل حللي لخص لخصي اختبر اختبري نفذ نفذي
""".split())


def bare_swarm_task(text: str) -> str:
    """A direct request at the start of the message, with a task in the person's words.

    Leave questions and ambiguous prose to the ordinary conversation.
    """
    raw = (text or "").strip()
    prefix = _BARE_SWARM_PREFIX.match(raw)
    if not prefix:
        return ""
    task = raw[prefix.end():]
    if not task or not task[0].isalnum() or "?" in task or "؟" in task:
        return ""
    # A comma can introduce a speaker after the quoted request.
    if "," in task or "،" in task:
        return ""
    if prefix["let"] and not prefix["to"] and task.split(None, 1)[0].casefold() not in _LET_ACTIONS:
        return ""
    return task if not re.fullmatch(r"to[^\w]*", task, re.IGNORECASE) else ""


def _first_token(text: str) -> tuple[str, str, str]:
    raw = (text or "").strip()
    parts = raw.split(None, 2)
    cmd = parts[0].lower() if parts else ""
    sub = parts[1].lower() if len(parts) > 1 else ""
    rest = parts[2].strip() if len(parts) > 2 else ""
    return cmd, sub, rest


def is_control_slash(text: str) -> bool:
    """True when an existing intercept should stay (help/list/status)."""
    cmd, sub, _rest = _first_token(text)
    if cmd == "/swarm":
        return sub in _SWARM_CONTROL
    if cmd == "/research":
        return not _research_topic(text)
    if cmd in ("/documents", "/docs"):
        return True  # current surface is read-only inventory
    if cmd == "/kb":
        return True  # handled by the gateway intercept, never a model turn
    if cmd == "/skill":
        return sub not in _SKILL_WORK
    if cmd == "/ide":
        return sub not in _IDE_WORK
    return False


def _research_topic(text: str) -> str:
    raw = (text or "").strip()
    parts = raw.split(maxsplit=2)
    if len(parts) < 2:
        return ""
    if parts[1].lower() in ("deep", "full", "paper", "comprehensive"):
        return parts[2].strip() if len(parts) > 2 else ""
    if parts[1].lower() in _RESEARCH_CONTROL:
        return ""
    return raw[len("/research") :].strip()


def rewrite_work_slash(text: str) -> str | None:
    """Rewrite a work slash or direct swarm request into a graph user turn.

    Returns the new user text, or None if the caller should leave the
    message alone (control slash, or not a slash/work pattern).
    """
    raw = (text or "").strip()
    if not raw:
        return None
    cmd, sub, rest = _first_token(raw)

    if cmd == "/research":
        topic = _research_topic(raw)
        if not topic:
            return None
        return (
            f"Do a thorough deep research report on: {topic}. "
            "Use the research pipeline / run_research_pipeline (or start_deep_research). "
            "Do not claim thorough research from snippets alone."
        )

    if cmd == "/swarm":
        if sub in _SWARM_CONTROL:
            return None
        if sub in ("pipeline", "consult", "fanout", "broadcast"):
            task = rest or ""
            if not task:
                return None
            return (
                f"Dispatch a swarm {sub} on this task: {task}. "
                "Use the swarm dispatch tools. Do not invent workers that are not registered."
            )
        # /swarm <worker> <task>  or  /swarm <natural language>
        body = raw[len("/swarm") :].strip()
        if not body:
            return None
        return (
            f"Dispatch the swarm on this task: {body}. "
            "Use swarm dispatch tools (named worker if the first token is a registered worker). "
            "Do not skip HITL."
        )

    if cmd == "/ide" and sub == "swarm":
        task = rest
        if not task:
            return None
        return (
            f"Dispatch a coding swarm task: {task}. "
            "Use the workspace-aware swarm send path / swarm dispatch tools."
        )

    if cmd == "/skill" and sub in _SKILL_WORK:
        body = raw[len("/skill") :].strip()
        return (
            f"Agent-skill request: {body}. "
            "Use the skill install/activate tools. Install requires HITL."
        )

    if task := bare_swarm_task(raw):
        return (
            f"Dispatch the swarm on this task: {task}. "
            "Use swarm dispatch tools. Do not invent a dispatch without a clear task."
        )

    return None
