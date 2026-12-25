"""What the tests of a sent mail share: the mail, how it is read back once it
left, and ``email_send`` called the way a chat turn calls it."""

from __future__ import annotations

import email
import email.policy
import os
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import getaddresses
from typing import Any

import pytest

from kazma_core.agent.effect_journal import EffectUncertain, execute_effect
from kazma_skills.native.email_manager import tools

ME = "me@example.com"
#: Longer than one header line, so it leaves folded and must be read back whole.
SUBJECT = "موعد الاجتماع القادم مع فريق المشروع في مدينة الكويت يوم الأحد الساعة العاشرة صباحًا"
BODY = "مرحبًا منى،\n\nالاجتماع الساعة 10:30 في القاعة (B-2).\nشكرًا"
MAIL = {"to": "mona@example.com", "subject": SUBJECT, "body": BODY}


@dataclass
class Left:
    """One mail that left: who gets it (address to name), and what it says."""

    people: dict[str, str]
    subject: str
    body: str


#: A mail to three people, one named in Arabic, and how it must leave.
NAMED = {**MAIL, "to": "منى العلي <mona@example.com>, omar@example.com", "cc": "boss@example.com"}
WHOLE = Left({"mona@example.com": "منى العلي", "omar@example.com": "", "boss@example.com": ""}, SUBJECT, BODY)


def read_mail(raw: bytes) -> Left:
    mail = email.message_from_bytes(raw, policy=email.policy.default)
    assert getaddresses([str(mail["From"])])[0][1] == ME
    people = getaddresses([str(mail["To"]), str(mail["Cc"] or "")])
    return Left({address: name for name, address in people if address}, str(mail["Subject"]),
                mail.get_content().strip().replace("\r\n", "\n"))


def nothing_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    """No mailbox in the environment or the vault: a test connects its own."""
    monkeypatch.setenv("KAZMA_COMMITMENT_ENABLED", "0")
    for key in [k for k in os.environ if k.startswith("EMAIL_")]:
        monkeypatch.delenv(key)
    for module in ("credentials", "router"):
        monkeypatch.setattr(f"kazma_skills.native.email_manager.{module}.vault_retrieve", lambda name: "")


async def send_from_chat(arguments: dict[str, Any], call_id: str = "call-1") -> dict[str, Any]:
    """The call as a chat turn makes it: the registry inside the effect journal."""
    from kazma_core.agent.tool_registry import LocalToolRegistry, _graph_hitl_gate_ctx, call_authority

    registry = LocalToolRegistry(include_builtins=False)
    registry.register(description="Send mail", category="email")(tools.email_send)
    # A chat of this test's own: the journal is the run's, and knows a call by its chat.
    state = {"thread_id": os.environ["PYTEST_CURRENT_TEST"], "tenant_id": "owner", "created_at": "1", "iteration": 1}
    call = {"id": call_id, "name": "email_send", "arguments": arguments}
    with call_authority(_graph_hitl_gate_ctx, "email_send", arguments, call_id):
        return await execute_effect(registry, state, call, arguments)


def refused_and_correctable(result: dict[str, Any]) -> None:
    """Said as an error, and as one that sent nothing: the agent may correct it."""
    assert result.get("is_error") and result.get("refused") and not result.get("effect_uncertain"), result
    assert result["content"].startswith("Error:") and "successfully" not in result["content"]


async def is_never_sent_again(arguments: dict[str, Any], attempts: Callable[[], int]) -> None:
    for _ in range(2):  # the call, and the same call when the turn resumes
        with pytest.raises(EffectUncertain, match="effects are unknown|recorded tool failure"):
            await send_from_chat(arguments)
    assert attempts() == 1, "a mail that may have arrived was sent again"
