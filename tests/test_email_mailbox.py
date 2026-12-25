"""The mailbox Kazma lists, reads and deletes from is the owner's, as it is.

A mail server that failed, told as "no messages", is an important mail missed, and a number that names one mail in the
Inbox and another in Sent opens the wrong one, or erases it. "Moved to Trash" must be true: a mail erased for good
cannot be brought back. The tools run whole, against a mailbox on this PC (``_imap_server``).
"""

from __future__ import annotations

import asyncio
import os
import poplib
import re
import smtplib
from email.message import EmailMessage
from typing import Any
from unittest.mock import MagicMock

import pytest

from kazma_skills.native.email_manager import tools
from tests._imap_server import ImapServer
from tests._local_certificate import local_certificate


DRAFT = {"to": "omar@example.com", "subject": "Later", "body": "Not yet", "action": "draft"}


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
    from kazma_core.agent.tool_registry import LocalToolRegistry, _graph_hitl_gate_ctx, call_authority

    registry, arguments = LocalToolRegistry(include_builtins=False), {"provider": "imap", **arguments}
    registry.register(description="Use the mailbox", category="email")(tool)
    with call_authority(_graph_hitl_gate_ctx, tool.__name__, arguments, "call-1"):  # a person approved it
        return await registry.execute(tool.__name__, arguments)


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


@pytest.mark.parametrize(("key", "value"), [("ADDRESS", "me@example.com app-password"), ("PASSWORD", "app-password")])
async def test_no_word_of_the_sign_in_becomes_a_command(box, monkeypatch, key, value) -> None:
    monkeypatch.setenv(f"EMAIL_{key}", f"{value}\r\nA1 NOOP")
    assert (await _call(tools.email_list))["is_error"] and "NOOP" not in " ".join(box.asked)


@pytest.mark.parametrize(("tool", "given"), [
    ("email_list", {}), ("email_get", {"message_id": "5"}), ("email_delete", {"message_id": "5", "permanent": True}),
    ("email_categorize", {"message_id": "5", "star": True}), ("email_send", DRAFT)])
async def test_a_slow_mail_server_does_not_stop_kazma(box, tool, given) -> None:
    """The server only goes on when the event loop, free meanwhile, tells it to."""
    box.go_on.clear()
    calling = asyncio.create_task(_call(getattr(tools, tool), **given))
    await asyncio.to_thread(box.reached.wait, 5)
    box.go_on.set()
    assert not (await calling)["is_error"]
    assert box.told_to_go_on, "the event loop stood still while the mail server was slow"


# -- Deleting -----------------------------------------------------------------


def _subjects(box: ImapServer, folder: str) -> list[str]:
    return [raw.split(b"Subject: ")[1].split(b"\r\n")[0].decode() for raw, _ in box.folders[folder].values()]


def _nothing_happened(result: dict[str, Any]) -> None:
    """Said as an error, and as one that changed nothing: the agent may correct it."""
    assert result["is_error"] and result.get("refused") and result["content"].startswith("Error:"), result


@pytest.mark.parametrize("able", ["UIDPLUS MOVE", "UIDPLUS", ""])
@pytest.mark.parametrize("trash", ["Deleted Items", "INBOX.Trash", "&BicGRAZFBjEGLAZIBkEGJw-"],
                         ids=["by name", "under the inbox", "by its use"])
async def test_a_deleted_mail_can_be_found_in_trash(box, able, trash) -> None:
    """Elsewhere than Gmail the mail was erased for good, and called "Moved to Trash"."""
    box.able, box.folders[trash] = able, {}
    if trash.startswith("&"):  # the server's word goes before a name
        box.folders["Old/Trash"], box.uses = {}, {trash: "\\Trash"}
    said = await _call(tools.email_delete, message_id="4")
    assert not said["is_error"] and "Moved to Trash" in said["content"]
    assert _subjects(box, trash) == ["Invoice 7"] and list(box.folders["INBOX"]) == [5]


async def test_without_a_trash_the_mail_is_not_erased(box) -> None:
    _nothing_happened(await _call(tools.email_delete, message_id="4"))
    assert list(box.folders["INBOX"]) == [4, 5] and "\\Deleted" not in box.folders["INBOX"][4][1]
    box.folders["Trash"] = {7: [_mail("Old", "a@example.com"), set()]}
    _nothing_happened(await _call(tools.email_delete, message_id="Trash/7"))  # it is there already


async def test_only_the_mail_named_is_erased(box) -> None:
    """Another program had marked a mail as deleted: erasing one erased both."""
    box.folders["INBOX"][5][1].add("\\Deleted")
    box.able = ""  # an older server, which can only erase them all together
    box.folders["Trash"] = {}
    for permanent in (True, False):  # bringing it to Trash erases it here too
        _nothing_happened(await _call(tools.email_delete, message_id="4", permanent=permanent))
        assert list(box.folders["INBOX"]) == [4, 5] and "\\Deleted" not in box.folders["INBOX"][4][1]
    box.able = "UIDPLUS"
    assert "Permanently deleted" in (await _call(tools.email_delete, message_id="4", permanent=True))["content"]
    assert list(box.folders["INBOX"]) == [5]


async def test_a_mail_listed_in_sent_is_the_one_changed(box) -> None:
    """Inbox and Sent each have a mail 5: the Inbox's was starred, and erased."""
    [mail_id] = await _listed(folder="Sent Items")
    assert not (await _call(tools.email_categorize, message_id=mail_id, star=True, mark_read=False))["is_error"]
    assert box.folders["Sent Items"][5][1] == {"\\Flagged"} and box.folders["INBOX"][5][1] == set()
    await _call(tools.email_delete, message_id=mail_id, permanent=True)
    assert not box.folders["Sent Items"] and list(box.folders["INBOX"]) == [4, 5]


@pytest.mark.parametrize("permanent", [True, False])
@pytest.mark.parametrize("no_mail", ["1:*", "4,5", "99", "Sent Items/1:*"])
async def test_a_deletion_names_one_mail_or_none(box, no_mail, permanent) -> None:
    box.folders["Trash"] = {}
    _nothing_happened(await _call(tools.email_delete, message_id=no_mail, permanent=permanent))
    assert [len(mails) for mails in box.folders.values()] == [2, 1, 0]


@pytest.mark.parametrize("said", ["NO not allowed", "BAD not allowed"])
@pytest.mark.parametrize(("command", "permanent"), [("LOGIN", False), ("SELECT", True), ("UID MOVE", False),
                                                    ("UID COPY", False), ("UID STORE", True)])
async def test_a_deletion_the_server_refused_is_not_called_done(box, command, permanent, said) -> None:
    box.folders["Trash"], box.answers[command] = {}, said
    box.able = "UIDPLUS" if command == "UID COPY" else box.able
    _nothing_happened(await _call(tools.email_delete, message_id="4", permanent=permanent))
    assert list(box.folders["INBOX"]) == [4, 5]


@pytest.mark.parametrize(("command", "permanent"), [("UID MOVE", False), ("UID EXPUNGE", True)])
async def test_a_deletion_cut_off_may_have_happened(box, command, permanent) -> None:
    box.folders["Trash"], box.answers[command] = {}, ""
    said = await _call(tools.email_delete, message_id="4", permanent=permanent)
    assert said["effect_uncertain"] and "may have been deleted" in said["content"]


async def test_a_mail_copied_to_trash_and_not_deleted_is_not_called_untouched(box) -> None:
    box.able, box.folders["Trash"], box.answers["UID STORE"] = "UIDPLUS", {}, "NO not allowed"
    said = await _call(tools.email_delete, message_id="4")
    assert _subjects(box, "Trash") == ["Invoice 7"] and said.get("effect_uncertain") and not said.get("refused")


async def test_pop_erases_only_when_asked_to(box, monkeypatch) -> None:
    """POP has no Trash: "Moved to Trash" was told of a mail erased for good, and a star of a mail that has none."""
    pop, mail = MagicMock(), {"provider": "pop", "message_id": "3"}
    monkeypatch.setenv("EMAIL_POP_HOST", "127.0.0.1")
    monkeypatch.setattr("kazma_skills.native.email_manager.backends.pop_smtp.PopSmtpBackend._pop", lambda self: pop)
    _nothing_happened(await _call(tools.email_delete, **mail))
    _nothing_happened(await _call(tools.email_categorize, **mail, star=True))
    assert not pop.dele.called
    assert "Permanently deleted" in (await _call(tools.email_delete, **mail, permanent=True))["content"]
    pop.quit.side_effect = poplib.error_proto("-ERR not all were erased")  # the server erases at the QUIT
    assert (await _call(tools.email_delete, **mail, permanent=True))["effect_uncertain"]
    pop.dele.side_effect = poplib.error_proto("-ERR no such mail")
    _nothing_happened(await _call(tools.email_delete, **mail, permanent=True))


async def test_a_change_the_server_did_not_make_is_not_called_made(box) -> None:
    part = await _call(tools.email_categorize, message_id="5", star=True, add_labels="Work")
    assert part["effect_uncertain"] and box.folders["INBOX"][5][1] == {"\\Flagged"}, "labels are Gmail's own"
    box.answers["UID STORE"] = "NO not allowed"
    for change in ({"star": True}, {"add_labels": "Work"}, {"move_to_folder": "Archive"}):
        _nothing_happened(await _call(tools.email_categorize, message_id="4", **change))
    box.answers["UID STORE"] = ""
    assert (await _call(tools.email_categorize, message_id="4", star=True))["effect_uncertain"]
    for command, said in (("LOGIN", "NO"), ("LOGIN", ""), ("SELECT", "BAD")):
        box.answers = {command: said and f"{said} not now"}
        _nothing_happened(await _call(tools.email_categorize, message_id="4", star=True))


async def test_each_change_is_the_one_asked_for(box) -> None:
    await _call(tools.email_categorize, message_id="4", mark_read=False, star=False)
    assert box.folders["INBOX"][4][1] == set()
    await _call(tools.email_categorize, message_id="4", mark_read=True)
    assert box.folders["INBOX"][4][1] == {"\\Seen"}
    box.answers["UID STORE"] = "OK done"  # Gmail, which has labels
    await _call(tools.email_categorize, message_id="4", add_labels=['My "own"'], remove_labels=["To do"])
    stored = [said for said in box.asked if "LABELS" in said]
    assert stored == ['UID STORE 4 +X-GM-LABELS ("My \\"own\\"")', 'UID STORE 4 -X-GM-LABELS ("To do")']
    await _call(tools.email_categorize, message_id="4", add_labels=["a\r\nA1 EXPUNGE"])
    assert "EXPUNGE" not in [said.split()[0] for said in box.asked]


async def test_a_mail_that_was_not_sent_is_not_a_step_done(box, monkeypatch) -> None:
    monkeypatch.setattr("kazma_skills.native.email_manager.backends.imap_smtp.CheckedSMTP", smtp := MagicMock())
    smtp().__enter__().login.side_effect = smtplib.SMTPAuthenticationError(535, b"no")
    _nothing_happened(await _call(tools.email_send, **{**DRAFT, "action": "send"}))
    smtp().__enter__().login.side_effect = TimeoutError("timed out")  # it never had the mail
    _nothing_happened(await _call(tools.email_send, **{**DRAFT, "action": "send"}))


async def test_a_draft_is_saved_or_said_not_to_be(box) -> None:
    box.folders["Drafts"], box.answers["APPEND"] = {}, "NO over quota"
    _nothing_happened(await _call(tools.email_send, **DRAFT))
    box.answers["APPEND"] = ""  # cut off: the server may have it
    cut = await _call(tools.email_send, **DRAFT)
    assert cut.get("effect_uncertain") and "may have been saved" in cut["content"]
    box.answers.clear()
    assert "Draft saved" in (await _call(tools.email_send, **DRAFT))["content"]
    assert _subjects(box, "Drafts") == ["Later"] and box.folders["Drafts"][1][1] == {"\\Draft"}
