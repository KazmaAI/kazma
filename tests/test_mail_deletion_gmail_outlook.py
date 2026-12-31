"""Deleting or changing a mail in Gmail or Outlook touches the mail the person approved, the way the card said, once.

"Move to Trash" can be undone, "delete permanently" cannot, and the two differ by one address. The real tool and the
real mailboxes run inside the tool registry; only Google's and Microsoft's answers are
stand-ins, and every request is read. (``test_email_mailbox.py`` holds the same for IMAP and POP.)"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from kazma_skills.native.email_manager import tools
from tests._sent_mail import refused_and_correctable
from tests.test_email_mailbox import _call
from tests.test_email_sending import web  # noqa: F401 - a fixture

MAILS = {"gmail": "/gmail/v1/users/me/messages/", "microsoft": "/v1.0/me/messages/"}
#: The request that brings a mail to Trash: what follows its id, and what is sent along.
TO_TRASH = {"gmail": ("/trash", None), "microsoft": ("/move", {"destinationId": "deleteditems"})}
BOTH = pytest.mark.parametrize("provider", MAILS)
#: What the person approved, and the one request that does it: its method, what follows the id, and its content.
CHANGES = [
    ("gmail", {"mark_read": True, "star": True}, "POST", "/modify",
     {"addLabelIds": ["STARRED"], "removeLabelIds": ["UNREAD"]}, "marked as read, starred"),
    ("gmail", {"mark_read": False, "star": False}, "POST", "/modify",
     {"addLabelIds": ["UNREAD"], "removeLabelIds": ["STARRED"]}, "marked as unread, star removed"),
    ("gmail", {"add_labels": "Label_1, Label_2"}, "POST", "/modify",
     {"addLabelIds": ["Label_1", "Label_2"]}, "labels added: Label_1, Label_2"),
    ("gmail", {"remove_labels": ["INBOX"]}, "POST", "/modify",
     {"removeLabelIds": ["INBOX"]}, "labels removed: INBOX"),
    ("gmail", {"move_to_folder": "Label_3"}, "POST", "/modify",
     {"addLabelIds": ["Label_3"], "removeLabelIds": ["INBOX"]}, "moved to Label_3"),
    ("microsoft", {"mark_read": True}, "PATCH", "", {"isRead": True}, "marked as read"),
    ("microsoft", {"mark_read": False}, "PATCH", "", {"isRead": False}, "marked as unread"),
    ("microsoft", {"star": True}, "PATCH", "", {"flag": {"flagStatus": "flagged"}}, "starred"),
    ("microsoft", {"star": False}, "PATCH", "", {"flag": {"flagStatus": "notFlagged"}}, "star removed"),
    ("microsoft", {"move_to_folder": "archive"}, "POST", "/move", {"destinationId": "archive"}, "moved to archive"),
]


def _asked(web, provider: str) -> list[tuple[str, str, Any]]:  # noqa: F811
    """Every request: its method, what follows the mailbox's messages, and its content."""
    asked = []
    for request in web.asked:
        path = request.url.raw_path.decode()
        assert path.startswith(MAILS[provider]), f"outside the mailbox's messages: {path}"
        asked.append((request.method, path.removeprefix(MAILS[provider]), json.loads(request.content or b"null")))
    return asked


@BOTH
async def test_a_mail_goes_to_trash_and_for_good_only_when_that_was_asked(web, provider) -> None:  # noqa: F811
    after, along = TO_TRASH[provider]
    said = await _call(tools.email_delete, message_id="m-1", provider=provider)
    assert "Moved to Trash: `m-1`" in said["content"] and not said["is_error"]
    assert _asked(web, provider) == [("POST", f"m-1{after}", along)]
    web.asked.clear()
    said = await _call(tools.email_delete, message_id="m-1", permanent=True, provider=provider)
    assert "Permanently deleted: `m-1`" in said["content"] and not said["is_error"]
    assert _asked(web, provider) == [("DELETE", "m-1", None)]


@BOTH
@pytest.mark.parametrize("mail_id", ["AAMk/AG+I=", "../../me", "m-2/../m-3", "m-1?x=y", "m-1#y", "m-1%2F..", "رسالة"])
async def test_an_id_names_one_mail_whatever_is_in_it(web, provider, mail_id) -> None:  # noqa: F811
    """The id comes from the model, and a mail it read may have put it there."""
    after, _along = TO_TRASH[provider]
    for permanent, end in ((True, ""), (False, after)):
        web.asked.clear()
        await _call(tools.email_delete, message_id=mail_id, permanent=permanent, provider=provider)
        [(_method, named, _content)] = _asked(web, provider)
        assert named.endswith(end) and unquote(named.removesuffix(end)) == mail_id
        assert not set("/?") & set(named.removesuffix(end)), named


@BOTH
@pytest.mark.parametrize("permanent", [True, False])
@pytest.mark.parametrize("status", [401, 403, 404, 429])
async def test_a_deletion_the_provider_refused_is_not_called_done(web, provider, permanent, status) -> None:  # noqa: F811
    web.answers["m-1"] = httpx.Response(status, json={"error": "no"})
    said = await _call(tools.email_delete, message_id="m-1", permanent=permanent, provider=provider)
    refused_and_correctable(said)
    assert "was not deleted" in said["content"] and len(web.asked) == 1


@BOTH
@pytest.mark.parametrize("permanent", [True, False])
@pytest.mark.parametrize("end", [httpx.Response(503), httpx.Response(302), httpx.ReadTimeout("half way")],
                         ids=["503", "sent elsewhere", "cut off"])
async def test_a_deletion_without_a_clear_answer_may_have_happened(web, provider, permanent, end) -> None:  # noqa: F811
    web.answers["m-1"] = end
    said = await _call(tools.email_delete, message_id="m-1", permanent=permanent, provider=provider)
    assert said["effect_uncertain"] and not said.get("refused") and "may have been deleted" in said["content"]
    assert len(web.asked) == 1, "asked again without knowing"


@pytest.mark.parametrize(("provider", "change", "method", "after", "content", "summary"), CHANGES,
                         ids=[f"{c[0]}-{'-'.join(c[1])}-{list(c[1].values())[0]}" for c in CHANGES])
async def test_a_change_is_the_one_approved_and_touches_nothing_else(
        web, provider, change, method, after, content, summary) -> None:  # noqa: F811
    said = await _call(tools.email_categorize, message_id="AAMk/AG+I=", provider=provider, **change)
    assert f"Updated `AAMk/AG+I=`: {summary}." in said["content"] and not said["is_error"]
    assert _asked(web, provider) == [(method, f"AAMk%2FAG%2BI%3D{after}", content)]


@BOTH
async def test_no_mail_named_asks_nobody(web, provider) -> None:  # noqa: F811
    for nothing in ("", "  "):
        for change in (tools.email_delete, tools.email_categorize):
            refused_and_correctable(await _call(change, message_id=nothing, provider=provider))
    assert not web.asked


@BOTH
@pytest.mark.parametrize("dots", [".", "..", " .. ", " . . "])
async def test_dots_only_names_no_mail_or_folder(web, provider, dots) -> None:  # noqa: F811
    for fn, args in (
        (tools.email_delete, {"message_id": dots}),
        (tools.email_categorize, {"message_id": dots, "star": True}),
        (tools.email_categorize, {"message_id": "m-1", "move_to_folder": dots}),
        (tools.email_send, {"message_id": dots, "to": "a@example.com", "body": "hi", "action": "reply"}),
        (tools.email_send, {"message_id": dots, "to": "a@example.com", "body": "hi", "action": "forward"}),
    ):
        refused_and_correctable(await _call(fn, provider=provider, **args))
    for fn, args in ((tools.email_get, {"message_id": dots}), (tools.email_analyze, {"message_id": dots}),
                     (tools.email_list, {"folder": dots})):
        said = await _call(fn, provider=provider, **args)
        assert said["is_error"] and "is required" in said["content"]
    assert not web.asked


def test_outlook_folder_path_refuses_dots() -> None:
    from kazma_skills.native.email_manager.backends.microsoft_graph import MicrosoftGraphBackend
    from kazma_skills.native.email_manager.models import ProviderRefused

    with pytest.raises(ProviderRefused, match="folder is required"):
        MicrosoftGraphBackend(access_token="demo")._folder_path("..")


async def test_outlook_merges_and_removes_categories_preserving_spelling(web) -> None:  # noqa: F811
    web.answers["GET "] = httpx.Response(200, json={"categories": ["Work", "Red"]})
    said = await _call(tools.email_categorize, message_id="m-1", provider="microsoft",
                       add_labels=["work", "Urgent"], remove_labels=["red"])
    assert "Updated `m-1`: labels added: Urgent, labels removed: Red." in said["content"] and not said["is_error"]
    assert len(web.asked) == 2 and web.asked[0].url.params["$select"] == "categories"
    assert [r.method for r in web.asked] == ["GET", "PATCH"]
    assert json.loads(web.asked[1].content) == {"categories": ["Work", "Urgent"]}


@pytest.mark.parametrize("end", [
    httpx.Response(404), httpx.Response(503), httpx.ReadTimeout("slow"),
    httpx.Response(200, json={}), httpx.Response(200, json={"categories": None}), httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"categories": ["Work", None]}), httpx.Response(302),
], ids=["404", "503", "timeout", "empty", "null", "html", "a label without a name", "sent elsewhere"])
async def test_outlook_refuses_when_categories_cannot_be_read(web, end) -> None:  # noqa: F811
    web.answers["GET "] = end
    said = await _call(tools.email_categorize, message_id="m-1", provider="microsoft",
                       mark_read=True, add_labels=["Urgent"], move_to_folder="archive")
    refused_and_correctable(said)
    assert "was not changed" in said["content"] and [r.method for r in web.asked] == ["GET"]


async def test_outlook_skips_patch_when_categories_do_not_change(web) -> None:  # noqa: F811
    web.answers["GET "] = httpx.Response(200, json={"categories": ["Work", "Red"]})
    said = await _call(tools.email_categorize, message_id="m-1", provider="microsoft",
                       add_labels=["work"], remove_labels=["blue"])
    assert not said["is_error"] and [r.method for r in web.asked] == ["GET"]
    assert "nothing was changed" in said["content"] and "Updated" not in said["content"]
    web.asked.clear()
    await _call(tools.email_categorize, message_id="m-1", provider="microsoft", mark_read=True, add_labels=["work"])
    assert [r.method for r in web.asked] == ["GET", "PATCH"] and json.loads(web.asked[1].content) == {"isRead": True}


async def test_outlook_move_refused_after_change_reports_known_partial_result(web) -> None:  # noqa: F811
    web.answers |= {"GET ": httpx.Response(200, json={"categories": ["Work"]}),
                    "PATCH ": httpx.Response(200, json={"id": "m-1"}),
                    "POST ": httpx.Response(404, json={"error": "no folder"})}
    said = await _call(tools.email_categorize, message_id="m-1", provider="microsoft",
                       mark_read=True, add_labels=["Urgent"], move_to_folder="archive")
    assert not said["is_error"] and not said.get("refused") and not said.get("effect_uncertain")
    assert "The mail was changed (marked as read, labels added: Urgent), but it was not moved:" in said["content"]
    assert "may have been changed" not in said["content"] and [r.method for r in web.asked] == ["GET", "PATCH", "POST"]
    web.asked.clear()
    web.answers["POST "] = httpx.Response(503)
    uncertain = await _call(tools.email_categorize, message_id="m-1", provider="microsoft",
                            mark_read=True, move_to_folder="archive")
    assert uncertain["effect_uncertain"] and "may have been changed only in part" in uncertain["content"]
    web.asked.clear()
    web.answers["POST "] = httpx.Response(404, json={"error": "no folder"})
    nothing = await _call(tools.email_categorize, message_id="m-1", provider="microsoft",
                          add_labels=["work"], move_to_folder="archive")
    refused_and_correctable(nothing)
    assert "was not changed" in nothing["content"]


async def test_gmail_changes_and_moves_in_one_request_and_formats_summary(web) -> None:  # noqa: F811
    said = await _call(tools.email_categorize, message_id="m-1", provider="gmail",
                       mark_read=True, star=False, add_labels="Work", move_to_folder="archive")
    assert "Updated `m-1`: marked as read, star removed, labels added: Work, moved to archive." in said["content"]
    assert _asked(web, "gmail") == [
        ("POST", "m-1/modify", {"addLabelIds": ["Work", "archive"], "removeLabelIds": ["UNREAD", "STARRED", "INBOX"]})]
    web.asked.clear()
    await _call(tools.email_categorize, message_id="m-1", provider="gmail", move_to_folder="Inbox")
    assert _asked(web, "gmail") == [("POST", "m-1/modify", {"addLabelIds": ["INBOX"]})]
    web.asked.clear()
    await _call(tools.email_categorize, message_id="m-1", provider="gmail",
                remove_labels=["INBOX"], move_to_folder="Label_3")
    assert _asked(web, "gmail") == [("POST", "m-1/modify", {"addLabelIds": ["Label_3"], "removeLabelIds": ["INBOX"]})]


@pytest.mark.parametrize(("provider", "args"), [
    ("gmail", {"add_labels": ["Work"], "remove_labels": ["Work"]}),
    ("microsoft", {"add_labels": ["Work"], "remove_labels": ["work"]}),
    ("gmail", {"add_labels": ["INBOX"], "move_to_folder": "Label_3"}),
    ("gmail", {"remove_labels": ["Label_3"], "move_to_folder": "Label_3"}),
])
async def test_same_label_in_both_lists_refuses_before_asking(web, provider, args) -> None:  # noqa: F811
    said = await _call(tools.email_categorize, message_id="m-1", provider=provider, **args)
    refused_and_correctable(said)
    assert "the same label is in both lists" in said["content"] and not web.asked


@BOTH
async def test_nothing_to_change_refuses_before_asking(web, provider) -> None:  # noqa: F811
    for args in ({}, {"add_labels": " , ", "move_to_folder": "  "}):
        said = await _call(tools.email_categorize, message_id="m-1", provider=provider, **args)
        refused_and_correctable(said)
        assert "say what to change" in said["content"]
    assert not web.asked


async def test_the_demo_mailbox_refuses_a_label_taken_away_and_given_back(tmp_path) -> None:
    from kazma_skills.native.email_manager.backends import sandbox
    from kazma_skills.native.email_manager.models import CategorizeRequest, ProviderRefused

    box = sandbox.SandboxBackend(tmp_path / "mail.db")
    with pytest.raises(ProviderRefused, match="both lists"):
        await box.categorize(CategorizeRequest(message_id="m-1", remove_labels=["Archive"], move_to_folder="Archive"))
