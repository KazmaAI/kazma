"""Agent-facing tools for Agent Skills (search / list / activate / install / uninstall)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from kazma_core.http_tls import shared_ssl_context
from kazma_core.agent.tool_refusal import RefusedBeforeEffect

__all__ = [
    "activate_skill",
    "install_agent_skill",
    "list_agent_skills",
    "search_agent_skills",
    "uninstall_agent_skill",
]

logger = logging.getLogger(__name__)

#: GitHub's search answer. More than this is an error, not a partial list.
_MAX_MARKET_BYTES = 2 * 1024 * 1024


def _workspace_root() -> Any:
    try:
        from kazma_core.tools.file_write import _get_workspace

        return _get_workspace()
    except Exception:
        return None


async def list_agent_skills() -> str:
    """List installed Agent Skills (agentskills.io / SKILL.md format)."""
    from kazma_core.agent_skills.catalog import NOT_LOADED, list_skill_summaries

    # Resolves the workspace, reads every SKILL.md and verifies its
    # signature: off the loop.
    summaries = await asyncio.to_thread(lambda: list_skill_summaries(workspace_root=_workspace_root()))
    if not summaries:
        return (
            "No Agent Skills installed.\n\n"
            "Install one with `install_agent_skill` — e.g.\n"
            "  install_agent_skill(source='shadcn/improve')\n"
            "  install_agent_skill(source='https://github.com/shadcn/improve')\n\n"
            "Browse the public hub: https://agentskills.io/"
        )
    lines = [f"**{len(summaries)} Agent Skill(s) installed:**\n"]
    for s in summaries:
        ver = f" v{s['version']}" if s.get("version") else ""
        auth = f" by {s['author']}" if s.get("author") else ""
        state = s.get("integrity", "unsigned")
        lines.append(f"- **{s['name']}**{ver}{auth} [{s['scope']}, {state}]")
        if s["enabled"] is None:
            from kazma_ui.i18n import current_language, t

            lines.append("  " + t("skills.switch_unread", current_language()))
        lines.append(f"  {s['description'][:200]}")
        lines.append(f"  `{s['location']}`")
        if state in NOT_LOADED:
            lines.append(f"  Refused at activation: {s.get('integrity_reason', '')}")
    lines.append("\nActivate with `activate_skill(name=\"…\")`.")
    return "\n".join(lines)


async def activate_skill(name: str) -> str:
    """Load full instructions for an Agent Skill into context.

    Call this when a user task matches a skill's description.
    """
    # Discovery, the workspace lookup and the integrity check read files and
    # settings: off the loop.
    return await asyncio.to_thread(_activate_skill_sync, name)


def _activate_skill_sync(name: str) -> str:
    from kazma_core.agent_skills.catalog import format_skill_activation
    from kazma_core.agent_skills.discovery import get_skill

    skill_name = (name or "").strip()
    if not skill_name:
        return "Error: skill name is required. Use list_agent_skills to see names."

    skill = get_skill(skill_name, workspace_root=_workspace_root())
    if skill is None:
        # Fuzzy help
        from kazma_core.agent_skills.discovery import discover_skills

        available = sorted(discover_skills(workspace_root=_workspace_root()).keys())
        hint = (
            f" Installed: {', '.join(available)}"
            if available
            else " None installed — use install_agent_skill first."
        )
        return f"Error: skill {skill_name!r} not found.{hint}"

    if skill.enabled is None:
        from kazma_ui.i18n import current_language, t

        return "Error: " + t("skills.activation_unread", current_language(), name=skill_name)
    if not skill.enabled:
        return (
            f"Error: skill {skill_name!r} is disabled. "
            "Re-enable it in Settings → Skills."
        )

    logger.info("[agent_skills] activated skill=%s path=%s", skill.name, skill.location)
    return format_skill_activation(skill)


async def install_agent_skill(source: str, scope: str = "user") -> str:
    """Install an Agent Skill from GitHub or a local path.

    Preferred over npx/npm — works without Node.js and needs a single
    HITL approval. Accepts:
      - owner/repo  (e.g. shadcn/improve)
      - https://github.com/owner/repo
      - local path containing SKILL.md
      - `npx skills add owner/repo` (parsed automatically)
    """
    from kazma_core.agent_skills.installer import install_from_any

    src = (source or "").strip()
    if not src:
        raise RefusedBeforeEffect("Error: source is required. Examples:\n"
            "  install_agent_skill(source='shadcn/improve')\n"
            "  install_agent_skill(source='https://github.com/shadcn/improve')\n"
            "Browse: https://agentskills.io/")

    scope_norm = (scope or "user").strip().lower()
    if scope_norm not in ("user", "project"):
        scope_norm = "user"

    logger.info("[agent_skills] install source=%s scope=%s", src, scope_norm)
    result = await install_from_any(src, scope=scope_norm)
    return result.to_user_message()


async def uninstall_agent_skill(name: str) -> str:
    """Uninstall a user-level Agent Skill by name."""
    from kazma_core.agent_skills.installer import uninstall_skill

    skill_name = (name or "").strip()
    if not skill_name:
        raise RefusedBeforeEffect("Error: skill name is required.")
    result = await asyncio.to_thread(uninstall_skill, skill_name)
    return f"✅ {result.message}" if result.success else f"❌ {'; '.join(result.errors) or result.message}"


async def marketplace_items(q: str, lim: int) -> list[dict[str, Any]]:
    """Fetch the same repository index for the Skills page and tool."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "kazma",
               "Accept-Encoding": "gzip, deflate"}  # what read_response_capped unpacks
    # The environment's token is the owner's sign-in: the owner's space's only
    # (Spaces S1-17 part c); elsewhere the search goes out unauthenticated.
    from kazma_core.spaces.connected_accounts import owners_environment
    from kazma_core.spaces.scope import NoSpaceBound
    from kazma_core.web_acquire.http import read_response_capped

    try:
        token = owners_environment("GITHUB_TOKEN").strip()
    except NoSpaceBound:
        token = ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context()) as client:
            async with client.stream(
                "GET",
                "https://api.github.com/search/repositories",
                params={
                    "q": f"topic:agent-skills {q}",
                    "sort": "stars",
                    "order": "desc",
                    "per_page": lim,
                },
                headers=headers,
            ) as resp:
                answer, _text, truncated = await read_response_capped(resp, _MAX_MARKET_BYTES)
        answer.raise_for_status()
        if truncated:
            raise ValueError("The marketplace answered with more than 2 MB")
        data = answer.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            logger.warning("GitHub rejected GITHUB_TOKEN (401)")
        raise
    items = data["items"]
    if not isinstance(items, list) or any(
        not isinstance(row, dict) or not row.get("full_name")
        or not isinstance(row.get("description") or "", str) for row in items
    ) or (not items and data.get("incomplete_results")):  # GitHub ran out of time: not "nothing found"
        raise ValueError("Invalid marketplace results")
    return items


async def search_agent_skills(query: str, limit: int = 8) -> str:
    """Search the open Agent Skills marketplace and return installable repos.

    Uses GitHub's ``topic:agent-skills`` repository search (the de-facto
    marketplace index — anthropics/skills, addyosmani/agent-skills, curated
    lists). Uses GITHUB_TOKEN when available for higher rate limits.
    """
    q = (query or "").strip()
    if not q:
        return "Error: query required — e.g. search_agent_skills(query='release notes')"
    lim = max(1, min(int(limit or 8), 20))
    try:
        items = await marketplace_items(q, lim)
    except Exception as exc:
        # GitHub's own words could name the request; its number is enough.
        said = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        logger.warning("Marketplace search failed (%s)", said)
        return f"Error: marketplace search failed ({said}). Try again shortly."

    if not items:
        return (
            f"No matching skill repos found for {q!r}. "
            "Try broader terms (e.g. 'design', 'testing', 'react')."
        )
    from kazma_core.ide.env_context import _sanitize_env_field
    from kazma_core.safety.prompt_fence import format_untrusted_block

    rows: list[str] = []
    for it in items[:lim]:
        # Names and descriptions are whatever a repository wrote.
        name = _sanitize_env_field(str(it.get("full_name") or "?"), max_len=200)
        desc = _sanitize_env_field(str(it.get("description") or ""), max_len=180)
        rows.append(f"- **{name}** ★{it.get('stargazers_count', 0)}")
        if desc:
            rows.append(f"  {desc}")
        rows.append(f"  Install: install_agent_skill(source='{name}')")
    listed = format_untrusted_block("\n".join(rows), source="agent_skill:marketplace")
    return (
        f"**{len(items)} matching skill repo(s) for {q!r}:**\n\n"
        f"{listed}\n\n"
        "Tip: install requires one HITL approval. Review the repo's "
        "SKILL.md files before approving."
    )
