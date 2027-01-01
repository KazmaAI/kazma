"""Calls that cannot run are refused before their approval card.

A danger tool's card asks the operator to approve a call; asking for one the
policy or the host will refuse anyway wastes the approval and then fails the
turn. Live 2026-10-18, twice on Telegram: an approved ``shell_exec`` the
host-shell policy refused (``safety/shell_preflight``), then an approved
``browser_navigate`` this host cannot launch (strict browser network mode on
Windows, ``web_acquire.browser_isolation.launch_refusal``). And 2026-11-25:
an approved ``x_post`` while publishing to X was paused
(``x_api.policy.publishing_refusal``). And 2026-12-01: a change to Kazma's
own install (``safety/install_edits``), which no card can approve unless the
owner turned the switch on.

``call_refusal`` is the one question both gates ask before a card: the
graph's (``graph_tool_worker._refuse_unrunnable_calls``) and the swarm bus's
(``LocalToolRegistry.execute``). The tools ask the same question themselves
and raise ``RefusedBeforeEffect``, so a direct call is refused the same way.

An always-ask action or a folder grant (:data:`ALWAYS_ASK_TOOLS`) is not
refused here for who asks: its card is made, and the one rule of who answers
it decides (``spaces.approvals``; for a person other than the admin who holds
Development in a shared space with a project folder, the admin answers it,
decision N21). Until S2-05 such a call was refused here. A folder grant
inside Kazma's own folders is refused here, for everyone: it would open
nothing (``workspace.path_grants.grant_refusal``, live 2026-12-06).
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any

from kazma_core.safety.hitl import ALWAYS_HITL_TOOLS, GIT_CHANGES
from kazma_core.safety.install_edits import INSTALL_DOORS
from kazma_core.safety.outside_text_fetch import FETCH_URL_FIELDS
from kazma_core.spaces.install_paid import INSTALL_PAID_TOOLS

#: The tools that start the native browser on their first call
#: (``computer_use`` drives the same page).
BROWSER_TOOLS = frozenset({
    "browser_navigate", "browser_click", "browser_extract_text",
    "browser_screenshot", "browser_fill_form", "browser_eval_js",
    "computer_use",
})

#: The tools that publish to X or delete from it, and the booking of a post
#: or a repost.
X_PUBLISH_TOOLS = frozenset({
    "x_post", "x_delete_post", "x_schedule_post", "x_schedule_repost",
})

__all__ = ["ALWAYS_ASK_TOOLS", "BROWSER_TOOLS", "INSTALL_PREFLIGHT_TOOLS", "OWN_MEMORY_ASKS", "PREFLIGHT_TOOLS",
           "X_PUBLISH_TOOLS", "call_refusal", "browser_refusal"]

logger = logging.getLogger(__name__)

#: The doors that would change Kazma's own install, asked before their card
#: (``safety/install_edits``): the owner is never asked to approve a change
#: the tool refuses. ``shell_exec`` is asked through ``safety/shell_paths``.
INSTALL_PREFLIGHT_TOOLS = frozenset(INSTALL_DOORS) - {"shell_exec"}


async def browser_refusal() -> str | None:
    """Why the browser would be refused on this host, or None (off the loop)."""
    from kazma_core.web_acquire.browser_isolation import launch_refusal

    return await asyncio.to_thread(launch_refusal)


def address_refusal(name: str, args: dict[str, Any]) -> str | None:
    """Why the address this call names is never opened, or None: the tools' own check,
    on the text alone (a name only a lookup can judge is left to the tool)."""
    from kazma_core.security import ssrf
    for field in FETCH_URL_FIELDS.get(name, ()):
        raw = str(args.get(field) or "").strip()
        a_file = name == "analyze_image" and not raw.lower().startswith(("http://", "https://"))
        if not raw or a_file or (name in BROWSER_TOOLS and raw.lower() == "about:blank"):
            continue
        try:
            ssrf.validate_url(ssrf.web_address(raw), look_up=False)
        except ValueError as exc:  # SSRFError is one
            from kazma_core.agent.tool_registry import get_tool_registry

            made = ("design_to_image makes a picture of a page you wrote"
                    if get_tool_registry().get_tool("design_to_image") else
                    "send_file gives the user a file you made")
            return f"{name} refused: {str(exc).rstrip('.')}. It opens public web pages only; {made}."
    return None


#: ``user_text`` left out: the tool registry is asking (for the swarm bus,
#: the IDE and ``kazma mcp``), not the chat graph, which always passes the
#: person's latest message (``graph_tool_worker._refuse_unrunnable_calls``;
#: ``tests/test_install_edits_refused.py`` holds that it does). A change to
#: Kazma's own install is approved only on a chat's card (``safety/install_edits``).
_ASKED_BY_THE_REGISTRY: Any = object()


class ArgumentRefusal(str):
    """A refusal over what the call asks for: the model, or a pre-tool hook, can still put it right."""


async def call_refusal(name: str, arguments: Any, *, user_text: Any = _ASKED_BY_THE_REGISTRY) -> str | None:
    """Why this call would be refused before it acts, or None. *user_text*:
    the person's latest message, passed by the chat graph (None when there is
    none): a call that would pay an API with the install's key in a turn that
    runs on the person's own key only (``spaces.install_paid``) is refused in
    their language. Left out, the tool registry is asking."""
    chat = user_text is not _ASKED_BY_THE_REGISTRY
    said = user_text if chat else None
    args = arguments if isinstance(arguments, dict) else {}
    return await _policy_refusal(name, args, said, chat=chat) or await _argument_refusal(name, args, chat=chat)


#: The mail and calendar tools that change something, checked before their card.
_MAIL_TOOLS = frozenset({"email_send", "email_delete", "email_categorize"})
_CALENDAR_TOOLS = frozenset({"create_event", "update_event", "delete_event"})


def _connection_refusal(name: str, args: dict[str, Any]) -> str | None:
    """Why the mailbox or calendar *name* would change is not connected, or None."""
    try:
        if name in _MAIL_TOOLS:
            from kazma_skills.native.email_manager.router import EmailNotConnectedError as missing
            from kazma_skills.native.email_manager.router import select_backend
        else:
            from kazma_skills.native.calendar.router import CalendarNotConnectedError as missing
            from kazma_skills.native.calendar.router import select_backend
    except ImportError:
        return None
    try:
        select_backend(str(args.get("provider") or "auto"), str(args.get("account") or "").strip() or None)
    except missing as exc:
        return exc.hint
    except (ValueError, TypeError, OSError, RuntimeError, sqlite3.Error):  # a setting that can't be read: the tool says which
        logger.debug("[preflight] %s: the connection could not be looked up", name, exc_info=True)
    return None


async def _argument_refusal(name: str, args: dict[str, Any], *, chat: bool) -> ArgumentRefusal | None:
    why = address_refusal(name, args)
    if name in FILE_PATHS:
        from kazma_core.safety.file_preflight import path_refusal
        why = await asyncio.to_thread(path_refusal, str(args.get("path") or ""))
    elif name == "generate_image":
        why = _picture_refusal(args)
    elif name == "computer_use":
        from kazma_core.tools.computer_use import computer_use_enabled
        why = why if computer_use_enabled() else "computer_use is disabled (KAZMA_COMPUTER_USE=0)."
    elif name in _MAIL_TOOLS or name in _CALENDAR_TOOLS:
        why = why or await asyncio.to_thread(_connection_refusal, name, args)
    elif chat:  # the graph's worker asks this one, the registry does not
        from kazma_core.agent.raw_document_guard import raw_document_refusal
        why = why or raw_document_refusal(name, args)
    return ArgumentRefusal(why) if why else None


async def _policy_refusal(name: str, args: dict[str, Any], said: Any, *, chat: bool) -> str | None:
    """What the policy or this host refuses, whatever a hook would change: asked first."""
    if name in INSTALL_PREFLIGHT_TOOLS:
        from kazma_core.safety.install_edits import preflight_install_refusal

        refused = await asyncio.to_thread(preflight_install_refusal, name, args, chat=chat)
        if refused:
            return refused
    if name in FILE_CHECKS or name.startswith("mcp__"):
        from kazma_core.safety.file_preflight import file_refusal

        return await asyncio.to_thread(file_refusal, name, args)
    if name in INSTALL_PAID_TOOLS:
        from kazma_core.spaces.install_paid import own_key_refusal

        return own_key_refusal(name, args, said)
    if name == "shell_exec":
        from kazma_core.safety.shell_paths import shell_target_refusal
        from kazma_core.safety.shell_preflight import shell_refusal

        command = str(args.get("command") or "")
        # The policy and the command's text, then what its values and
        # folders resolve to (Kazma's own files, the workspace boundary,
        # options that start a program): the tool refuses each of these.
        return await shell_refusal(command) or await shell_target_refusal(command, chat=chat)
    if name in BROWSER_TOOLS:
        return await browser_refusal()
    if name in OUTBOUND_CHECKED:
        return await asyncio.to_thread(_outbound_refusal, name, args)
    if name in X_PUBLISH_TOOLS:
        from kazma_core.x_api.policy import publishing_refusal

        return await asyncio.to_thread(publishing_refusal)
    if name in ("github_follow", "github_unfollow"):
        from kazma_core.safety.github_follow import preflight_refusal

        return await preflight_refusal(name, args)
    if name == "file_restore":
        # The card lists what the restore changes; a call whose list is
        # missing or out of date is refused with the right one (tools/file_restore).
        from kazma_core.tools.file_restore import restore_refusal

        return await asyncio.to_thread(restore_refusal, args)
    if name == "request_path_access":
        # A grant inside Kazma's own folders opens nothing: no card offers
        # one (live 2026-12-06, a card for kazma-data).
        from kazma_core.workspace.path_grants import grant_refusal

        return await asyncio.to_thread(
            grant_refusal, str(args.get("path") or ""), str(args.get("mode") or "read"))
    return None


def _picture_refusal(args: dict[str, Any]) -> str | None:
    """Why ``generate_image`` would draw nothing, or not with the service named."""
    from kazma_core.tools.image_backends.router import provider_refusal
    from kazma_core.tools.image_gen import DEFAULT_HEIGHT, DEFAULT_WIDTH, request_problem

    said = {key: value for key, value in args.items() if value is not None}  # null: the tool's default
    return (request_problem(said.get("prompt"), said.get("width", DEFAULT_WIDTH), said.get("height", DEFAULT_HEIGHT))
            or provider_refusal(str(said.get("provider") or "")))


#: The tools that name a recipient (``side_effects.OUTBOUND_TARGET_FIELDS``)
#: whose send is not Kazma's chat-app bot's, and why: never checked by
#: :func:`_outbound_refusal` (the stage 3 review, M7).
OUTBOUND_NOT_CHECKED = {
    "email_send": "the space's own connected mailbox sends it (S1-17a), not Kazma's bot: "
                  "whom a person mails is their mailbox's",
    "send_file": "names no recipient: it goes to this conversation",
    "send_approval_request": "names no recipient: it asks in this conversation (2026-12)",
}


def _outbound_checked() -> frozenset[str]:
    from kazma_core.safety.side_effects import OUTBOUND_TARGET_FIELDS

    return frozenset(name for name in OUTBOUND_TARGET_FIELDS if name not in OUTBOUND_NOT_CHECKED)


#: The tools whose chat-app recipient :func:`_outbound_refusal` checks.
OUTBOUND_CHECKED = _outbound_checked()


def _outbound_refusal(name: str, args: dict[str, Any]) -> str | None:
    """Why a message *name* would send to a chat-app recipient is refused, or
    None. Once Spaces is enforced, a person other than the admin sends only
    to their own address (``chat_links.is_their_address``: one of their
    links, or a group bound to the space they are a member of) or this
    conversation; work that names no person sends to no one named. The
    admin keeps today's rule. Before Spaces nothing is asked (the stage 3
    review, M7: a member approved their own send_message to anyone and
    Kazma's bot messaged them). Blocking (the identity store)."""
    from kazma_core.spaces.scope import current_scope, spaces_enforced

    if not spaces_enforced():
        return None
    from kazma_core.safety.side_effects import OUTBOUND_TARGET_FIELDS

    channel = str(args.get("channel") or args.get("backend") or "telegram").strip().lower()
    targets = []
    for field in OUTBOUND_TARGET_FIELDS.get(name, ()):
        raw = str(args.get(field) or "").strip()
        if raw:
            targets.append(raw if ":" in raw else f"{channel}:{raw}")
    if not targets:
        return None
    bound = current_scope()
    person = bound.asker if bound is not None else ""
    if not person:
        return ("Spaces is on and this work names no person: Kazma's chat apps send it to no one "
                "named. Nothing was sent.")
    from kazma_core.spaces import chat_links, identity

    try:
        if person in identity.admin_accounts(identity.read_registry()):
            return None
        from kazma_core.tools.send_message import get_current_delivery_target

        here = str(get_current_delivery_target() or "").strip()
        for target in targets:
            if target == here or chat_links.is_their_address(person, target, bound.space_id):
                continue
            from kazma_core.spaces.features import chat_apps_off

            if chat_apps_off(person):
                return ("Nothing was sent: Chat apps is off for this person, so Kazma reaches no chat of theirs. "
                        "Tell the user the admin turns it on in Settings → People.")
            return (f"Kazma's chat apps send a person's messages only to their own linked chat or "
                    f"this conversation, never to {target}. Nothing was sent.")
    except identity.IdentityUnavailable:
        return "Whose chat that is cannot be read right now. Nothing was sent; try again."
    return None


#: Always-ask tools about the asker's own memory. Their card shows what the
#: asker's memories say, so it stays the asker's: N21 never sends it to the
#: admin (memory_forget_mentions, 2026-12-02).
OWN_MEMORY_ASKS = frozenset({"memory_forget_mentions"})

#: The always-ask actions and folder grants: the cards the admin answers for
#: a person other than the admin who holds Development, in a shared space
#: with a project folder (N21, ``spaces.approvals``).
ALWAYS_ASK_TOOLS = frozenset({*ALWAYS_HITL_TOOLS, "request_path_access"}) - OWN_MEMORY_ASKS - GIT_CHANGES

FILE_CHECKS = frozenset({"file_write", "python_exec", "code_exec", "document_import", "convert_document"})
#: The tools whose ``path`` is asked of the path policy before a card.
FILE_PATHS = frozenset({"file_write", "file_append", "file_apply_patch"})


def needs_preflight(name: str) -> bool:
    return name in PREFLIGHT_TOOLS or name.startswith("mcp__")


#: Every tool ``call_refusal`` answers for.
PREFLIGHT_TOOLS = frozenset({
    "shell_exec", *BROWSER_TOOLS, *INSTALL_PAID_TOOLS, *OUTBOUND_CHECKED, *X_PUBLISH_TOOLS,
    "github_follow", "github_unfollow", *INSTALL_PREFLIGHT_TOOLS, "request_path_access",
    "file_restore", *FILE_CHECKS, *FILE_PATHS, *FETCH_URL_FIELDS, *_MAIL_TOOLS, *_CALENDAR_TOOLS,
})
