"""The mailbox Kazma lists and reads is the owner's own, as it is.

A mail server that failed, told as "no messages", is an important mail missed, and a number that names one mail in the
Inbox and another in Sent opens the wrong one. The tools run whole, against a mailbox on this PC (``_imap_server``).
"""

from __future__ import annotations

import asyncio
import os
import re
from email.message import EmailMessage
from typing import Any
from unittest.mock import MagicMock

import pytest

from kazma_skills.native.email_manager import tools
from tests._imap_server import ImapServer
from tests._local_certificate import local_certificate


def _mail(subject: str, sender: str, body: str = "Hello") -> bytes:
    mail = EmailMessage()
    mail["From"], mail["To"], mail["Subject"] = sender, "me@example.com", subject
    mail.set_content(body)
    return mail.as_bytes().replace(b"\n", b"\r\n")


@pytest.fixture
def box(tmp_path, monkeypatch):
    for key in [k for k in os.environ if k.startswith("EMAIL_")]:
        monkeypatch.delenv(key)
    for module in ("credentials", "router"):
        monkeypatch.setattr(f"kazma_skills.native.email_manager.{module}.vault_retrieve", lambda name: "")
    folders = {"INBOX": {4: [_mail("Invoice 7", "Omar <omar@example.com>"), {"\\Seen", "\\Flagged"}],
                         5: [_mail("موعد الاجتماع", "منى <mona@example.com>", "Room B-2"), set()]},
               "Sent Items": {5: [_mail("What I wrote", "me@example.com"), {"\\Seen"}]}}
    with ImapServer(local_certificate(tmp_path)[0], folders) as server:
        for key, value in {"ADDRESS": "me@example.com", "PASSWORD": "app-password", "IMAP_HOST": "127.0.0.1",
                           "IMAP_PORT": str(server.server_address[1])}.items():
            monkeypatch.setenv(f"EMAIL_{key}", value)
        yield server


async def _call(tool: Any, **arguments: Any) -> dict[str, Any]:
    """The tool as a chat turn runs it: what the model reads, and whether it failed."""
    from kazma_core.agent.tool_registry import LocalToolRegistry

    registry = LocalToolRegistry(include_builtins=False)
    registry.register(description="Read mail", category="email")(tool)
    return await registry.execute(tool.__name__, {"provider": "imap", **arguments})


async def _listed(**arguments: Any) -> dict[str, str]:
    """Each listed mail's id and its row."""
    said = (await _call(tools.email_list, **arguments))["content"]
    return {m[1]: m[0] for m in re.finditer(r"^\| `(.+?)` \|.*$", said, re.M)}


async def test_the_inbox_is_listed_newest_first_and_left_as_it_was(box) -> None:
    assert list(rows := await _listed()) == ["5", "4"]
    assert "Invoice 7" in rows["4"] and "omar@example.com" in rows["4"]
    assert ("●" in rows["5"], "●" in rows["4"]) == (True, False), "read and unread"
    assert "Room B-2" in (await _call(tools.email_get, message_id="5"))["content"]
    assert not [said for said in box.asked if said.startswith("SELECT")], "opened for writing: that marks a mail read"
    assert list(await _listed(limit=1, offset=1)) == ["4"]


async def test_a_search_finds_the_mail_in_both_languages(box) -> None:
    assert list(await _listed(query="invoice")) == ["4"]
    assert list(await _listed(query="موعد الاجتماع")) == ["5"]
    assert list(await _listed(query="منى")) == ["5"], "found by its sender"
    # Unread mails only: the search word dropped the condition.
    none = await _call(tools.email_list, query="invoice", unread_only=True)
    assert "No messages found" in none["content"] and not none["is_error"]
    assert list(await _listed(unread_only=True)) == ["5"]


@pytest.mark.parametrize("said", ["NO try again later", "BAD not now", ""], ids=["no", "bad", "cut"])
@pytest.mark.parametrize("command", ["LOGIN", "EXAMINE", "UID SEARCH", "UID FETCH"])
async def test_a_failure_is_never_told_as_no_mail(box, command, said) -> None:
    box.answers[command] = said
    for result in (await _call(tools.email_list), await _call(tools.email_get, message_id="5")):
        assert result["is_error"] and result["content"].startswith("Error:"), result
        assert "No messages" not in result["content"] and "not found" not in result["content"].lower()


async def test_a_mail_is_opened_in_the_folder_it_was_listed_in(box, monkeypatch) -> None:
    """Inbox and Sent each have a mail 5: listed in Sent, the Inbox's was read."""
    [mail_id] = await _listed(folder="Sent Items")
    assert "What I wrote" in (await _call(tools.email_get, message_id=mail_id))["content"]
    # A reply told the other side the folder: the id went out as its "In-Reply-To".
    monkeypatch.setattr("kazma_skills.native.email_manager.backends.imap_smtp.CheckedSMTP", smtp := MagicMock())
    await tools.email_send(to="omar@example.com", body="Yes", action="reply", message_id=mail_id, provider="imap")
    sent = str(smtp().__enter__().send_message.call_args.args[0])
    assert "Subject: Re: What I wrote" in sent and "Sent Items" not in sent


@pytest.mark.parametrize("no_mail", ["1:*", "4,5", "99", "Sent Items/", "x"])
async def test_an_id_names_one_mail_or_none(box, no_mail) -> None:
    said = await _call(tools.email_get, message_id=no_mail)
    assert said["is_error"] and "not found" in said["content"]


@pytest.mark.parametrize(("tool", "field"), [("email_list", "query"), ("email_list", "folder"),
                                             ("email_get", "message_id")])
async def test_no_word_of_a_reading_call_becomes_a_command(box, tool, field) -> None:
    """Listing and reading never ask. A line break in what they are given began
    a command of its own, and could erase the mailbox."""
    order = 'x")\r\nA1 SELECT INBOX\r\nA2 UID STORE 1:* +FLAGS (\\Deleted)\r\nA3 EXPUNGE\r\nA4 NOOP "('
    await _call(getattr(tools, tool), **{field: order})
    reading = ("CAPABILITY", "LOGIN", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT")
    assert box.asked and [said for said in box.asked if not said.startswith(reading)] == []


@pytest.mark.parametrize("read", [{}, {"message_id": "5"}], ids=["list", "read"])
async def test_a_slow_mail_server_does_not_stop_kazma(box, read) -> None:
    """The server only goes on when the event loop, free meanwhile, tells it to."""
    box.go_on.clear()
    calling = asyncio.create_task(_call(tools.email_get if read else tools.email_list, **read))
    await asyncio.to_thread(box.reached.wait, 5)
    box.go_on.set()
    assert not (await calling)["is_error"]
    assert box.told_to_go_on, "the event loop stood still while the mail server was slow"
