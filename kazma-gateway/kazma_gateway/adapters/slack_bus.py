"""Slack platform adapter for the SwarmMessageBus.

Delivers structured Swarm Report cards and interactive HITL approval
requests to a Slack channel.  Uses Block Kit buttons so operators can
approve/reject directly.

An approval's outcome lives in ``kazma_core.swarm.shared_approvals``: one
row per request, decided once, whichever platform's button is pressed
first; ``handle_callback`` decides it and every card shows the outcome.
"""

from __future__ import annotations

import logging
from typing import Any

from kazma_core.observability.log_words import error_for_log
from kazma_core.swarm.bus import (
    ApprovalRequest,
    BusAdapter,
    BusMessage,
    SwarmReport,
)
from kazma_gateway.adapters.slack_send import sanitize_outbound
from kazma_gateway.adapters.whole_card import block_end, whole_card
from kazma_gateway.approval_words import worker_card_words
from kazma_core.http_tls import shared_ssl_context
from kazma_core.security.approval_args import fence_safe
from kazma_gateway.adapters.markup import drawn
from kazma_gateway.adapters.slack_send import escape_markup

logger = logging.getLogger(__name__)


def _card_body(text: str) -> str:
    """An approval card without its "APPROVAL REQUIRED" header and its
    "times out" line: what a decided card keeps under its outcome."""
    return text.split(chr(10), 1)[-1].rsplit(chr(10), 1)[0]


def _approval_sections(text: str) -> list[dict[str, Any]]:
    """An approval card's sections, the call's arguments as plain text (``slack_approval_blocks``
    does too): Slack draws ``<address|label>`` as a link inside a code block as well."""
    head, fence, rest = text.partition("```\n")
    arguments, _end, foot = rest.partition("\n```")
    parts = [({"type": "mrkdwn"}, head), ({"type": "plain_text", "emoji": False}, arguments if fence else ""),
             ({"type": "mrkdwn"}, foot.strip())]
    return [{"type": "section", "text": {**kind, "text": part[:2900]}} for kind, part in parts if part]


__all__ = [
    "SlackBusAdapter",
]


def _mention_safe(payload: dict[str, Any]) -> dict[str, Any]:
    """*payload* with every text it shows de-pinged (top-level text and
    every block's text objects)."""
    def walk(value: Any, key: str = "") -> Any:
        if isinstance(value, str):
            return sanitize_outbound(value) if key == "text" else value
        if isinstance(value, dict):
            return {k: walk(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v, key) for v in value]
        return value

    return walk(payload)

_APPROVAL_TIMEOUT = 60.0  # seconds
_SLACK_API = "https://slack.com/api"


class SlackBusAdapter(BusAdapter):
    """Deliver bus messages to a Slack channel with rich formatting.

    Args:
        bot_token:   Slack bot token (xoxb-...).
        channel_id:  Target channel ID.

    Features:
        - SwarmReport cards with Block Kit formatting
        - Interactive ``actions`` block buttons for HITL approval
        - Callback routing to decide the shared approval
    """

    def __init__(self, bot_token: str, channel_id: str) -> None:
        self._bot_token = bot_token
        self._channel_id = channel_id
        self._pending_approvals: set[str] = set()
        self._http: Any = None  # lazy httpx client

    @property
    def name(self) -> str:
        """Routing key for platform selection (ops-alert channels)."""
        return "slack"

    # ── HTTP helpers ────────────────────────────────────────────────

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._bot_token}",
            "Content-Type": "application/json",
        }

    async def _ensure_http(self) -> Any:
        if self._http is None:
            import httpx

            self._http = httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context())
        return self._http

    async def _post_message(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """POST a message via chat.postMessage. Returns parsed JSON or None.

        Every post and edit of this sender goes through here or
        :meth:`_update_message`, which neutralize broadcasts and mentions the
        way the chat adapter does (Swarm audit SW-S13: a worker's
        "<!channel>" notified the whole channel)."""
        from kazma_gateway import outbound_flags

        from kazma_core.observability.send_retry import failure_kind, send_async

        payload = outbound_flags.slack({**_mention_safe(payload), "channel": self._channel_id})
        try:
            http = await self._ensure_http()
            # A short drop is tried again (send_retry, live 11 Dec).
            resp = await send_async(lambda: http.post(f"{_SLACK_API}/chat.postMessage", json=payload,
                                                      headers=self._headers()),
                                    what="Slack message")
            data = resp.json()
            if not data.get("ok"):
                logger.warning("[SlackBus] chat.postMessage error: %s", data.get("error"))
                return None
            return data
        except Exception as exc:
            logger.warning("[SlackBus] chat.postMessage failed: %s", failure_kind(exc))
            return None

    async def _update_message(self, ts: str, payload: dict[str, Any]) -> bool:
        """Edit an existing message via chat.update. Whether Slack took it: a
        card left showing its buttons is a WARNING (SW-S15)."""
        from kazma_gateway import outbound_flags

        payload = outbound_flags.slack({**_mention_safe(payload), "channel": self._channel_id, "ts": ts},
                                       "chat.update")
        try:
            http = await self._ensure_http()
            resp = await http.post(f"{_SLACK_API}/chat.update", json=payload, headers=self._headers())
            data = resp.json()
            if not data.get("ok"):
                logger.warning("[SlackBus] chat.update error: %s", data.get("error"))
                return False
            return True
        except Exception as exc:
            logger.warning("[SlackBus] chat.update failed: %s", error_for_log(exc))
            return False

    # ── BusAdapter interface ────────────────────────────────────────

    async def send(self, message: BusMessage) -> bool:
        """Deliver a log/status line as a plain message."""
        from kazma_core.observability.alert_card import is_operator_card

        content = message.content or ""
        from kazma_core.observability.digest_chat import Digest, draw
        if isinstance(content, Digest):
            text = draw("slack", content)
        elif is_operator_card(content):
            text = drawn("slack", content[:2900], links=True)
        else:
            icon = {"info": "ℹ️", "warning": "⚠️", "error": "🔴"}.get(message.level, "•")
            text = f"{icon} *{message.worker_name}*: {content[:2500]}"
        from kazma_core.x_api.review_card import notice_markup

        blocks = notice_markup("slack", content)
        return await self._post_message({"text": text, "mrkdwn": True,
                                         **({"blocks": blocks} if blocks else {})}) is not None

    async def send_report(self, report: SwarmReport) -> None:
        """Deliver a SwarmReport as a Block Kit card."""
        status_emoji = {
            "success": "✅",
            "error": "❌",
            "timeout": "⏱️",
            "rejected": "🚫",
        }.get(report.status, "📋")
        output = fence_safe(escape_markup((report.output or "")[:2500]))
        text = (
            f"{status_emoji} *{escape_markup(report.worker_name)}* ({escape_markup(report.worker_role)})\n"
            f"Status: `{report.status}` · {report.duration_ms:.0f}ms\n"
            f"```\n{output}{block_end(len(report.output or '') - 2500)}"
        )
        await self._post_message({"text": text, "mrkdwn": True})

    async def send_alert(
        self,
        title: str,
        subsystem: str,
        status: str,
        reason: str,
        callback_id: str,
        button_text: str,
    ) -> None:
        """Deliver an alert card, with an install button only if one applies.

        A plain status alert (RAM pressure, disk pressure) has no package to
        install and gets no button -- so it must not promise one either.
        """
        callback_data = callback_id
        if callback_data and not (callback_data.startswith("sys_install:") or callback_data.startswith("install_dependency:")):
            callback_data = f"sys_install:{callback_id}"
        has_button = bool(callback_id) and status != "ACTIVE"
        title, subsystem, status = (whole_card("", part, "", 150) for part in (title, subsystem, status))
        # Every part is outside text to the card (an error's words). Slack
        # refuses the whole message over a section past 3,000 characters.
        title, subsystem, status = escape_markup(title), escape_markup(subsystem), escape_markup(status)
        installs = "sys_install:" in callback_data
        state = f"`{status}`" if installs else status
        head = f"🚨 *{title}*\n━━━━━━━━━━━━━━━━━━━━━\n*Subsystem:* {subsystem}\n*Status:* {state}\n*Reason:* "
        text = whole_card(head, escape_markup(reason), "", 2900, sanitize_outbound)

        if installs:
            # Use interactive Block Kit layout containing warning accessory image and context section
            blocks = [
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": text
                    },
                    "accessory": {
                        "type": "image",
                        "image_url": "https://api.slack.com/img/blocks/b_labs/danger.png",
                        "alt_text": "Warning Accessory"
                    }
                },
            ]
            if has_button:
                blocks.append({
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": "Click below to trigger the remote installation safely."
                        }
                    ]
                })
        else:
            text += "\n━━━━━━━━━━━━━━━━━━━━━\n"
            if has_button:
                text += "Click below to trigger the remote installation safely."
            blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]

        # Include button actions ONLY if we have a callback_id and status is not ACTIVE
        if callback_id and status != "ACTIVE":
            blocks.append({
                "type": "actions",
                "block_id": f"install_actions_{callback_id}",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": button_text},
                        "style": "primary",
                        "value": callback_data,
                        "action_id": callback_data,
                    }
                ]
            })

        await self._post_message({"text": f"ALERT: {title}", "blocks": blocks})

    async def request_approval(
        self, approval: ApprovalRequest, timeout: float | None = None
    ) -> bool:
        """Post an approval card with Block Kit buttons and await the response.

        Button values carry ``swarm_approve_{task_id}`` /
        ``swarm_reject_{task_id}``.  The Slack adapter's interactive
        payload handler calls ``handle_callback`` to resolve the event.
        """
        if timeout is None:
            timeout = _APPROVAL_TIMEOUT
        words = worker_card_words(approval, timeout)
        text = (
            f"*{escape_markup(words['heading'])}*\n"
            f"*{escape_markup(words['worker'])}:* {escape_markup(approval.worker_name)}\n"
            f"*{escape_markup(words['task'])}* {escape_markup(approval.task_description[:300])}\n"
        )
        if approval.web_link:
            # Before the arguments block: the section's cut never reaches it.
            link = approval.web_link
            target = f"<{link}|{escape_markup(words['open'])}>" if link.startswith("http") else f"`{link}`"
            text += f"*{escape_markup(words['call'])}:* {target}\n"
        call = fence_safe(approval.proposed_output or "")
        foot = f"\n_({escape_markup(words['timeout'])})_"
        if call:
            text, foot = f"{text}```\n", f"\n```\n{foot}"
        text = whole_card(text, call, foot, 2900, sanitize_outbound)

        # Block Kit: a section block + an actions block with two buttons.
        blocks = [
            *_approval_sections(text),
            {
                "type": "actions",
                "block_id": f"hitl_actions_{approval.task_id}",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": words["approve_label"]},
                        "style": "primary",
                        "value": f"swarm_approve_{approval.task_id}",
                        "action_id": f"swarm_approve_{approval.task_id}",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": words["deny_label"]},
                        "style": "danger",
                        "value": f"swarm_reject_{approval.task_id}",
                        "action_id": f"swarm_reject_{approval.task_id}",
                    },
                ],
            },
        ]

        result = await self._post_message({"text": text, "blocks": blocks})
        msg_ts = str(result.get("ts", "")) if result else ""
        if not msg_ts:
            logger.warning("[SlackBus] Failed to deliver approval prompt for task %s", approval.task_id)
            return False

        # The request's one outcome, whatever platform decides it (SW-S04,
        # SW-S05): shared_approvals waits, and this card shows the outcome.
        from kazma_core.swarm import shared_approvals

        self._pending_approvals.add(approval.task_id)

        async def _edit(row: dict) -> None:
            final = f"*{shared_approvals.outcome_text(row)}*\n{_card_body(text)}"[:2900]
            await self._update_message(msg_ts, {"text": final, "blocks": _approval_sections(final)})

        try:
            return await shared_approvals.await_card(approval.task_id, _edit)
        finally:
            self._pending_approvals.discard(approval.task_id)

    # ── Callback resolution ─────────────────────────────────────────

    def approve(self, task_id: str, *, actor: str = "") -> None:
        """A human's Approve: decides the request if it is still pending."""
        from kazma_core.swarm.shared_approvals import resolve_from_callback

        resolve_from_callback(task_id, True, actor=actor, platform="slack")

    def reject(self, task_id: str, *, actor: str = "") -> None:
        """A human's Deny: decides the request if it is still pending (final)."""
        from kazma_core.swarm.shared_approvals import resolve_from_callback

        resolve_from_callback(task_id, False, actor=actor, platform="slack")

    def handle_callback(self, action_value: str, *, actor: str = "") -> str | None:
        """Parse a Slack action value/action_id and resolve the approval.

        Returns the task_id if handled, None otherwise.

        Called from the Slack adapter's interactive payload handler::

            bus_adapter.handle_callback(action["value"])
        """
        from kazma_core.swarm.shared_approvals import decide_from_button

        return decide_from_button(action_value, actor=actor, platform="slack")

    @property
    def pending_count(self) -> int:
        """Number of pending approval requests."""
        return len(self._pending_approvals)

    async def set_reaction(self, channel: str, timestamp: str, emoji: str = "thumbsup") -> None:
        """Add a reaction to a message (Telegram/Discord parity).

        Args:
            channel: Slack channel ID.
            timestamp: Message ``ts``.
            emoji: Slack emoji name without colons (default thumbsup).
        """
        if not channel or not timestamp:
            return
        try:
            http = await self._ensure_http()
            await http.post(
                f"{_SLACK_API}/reactions.add",
                json={
                    "channel": channel,
                    "timestamp": timestamp,
                    "name": emoji.lstrip(":").rstrip(":"),
                },
                headers=self._headers(),
            )
        except Exception as exc:
            logger.debug("[SlackBus] set_reaction failed: %s", exc)

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._http is not None:
            await self._http.aclose()
            self._http = None
