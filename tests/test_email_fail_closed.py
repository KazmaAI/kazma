"""Email fails closed the way Calendar does (AGENTS.md §34).

An email provider or account named explicitly -- in the call, by
EMAIL_DEFAULT_PROVIDER, or as an account alias -- that is not connected was
answered by the sandbox mailbox: "Sandbox sent to …" after asking for Gmail,
a send that did not happen reported as one that did, and a typo'd account
alias did the same. With nothing connected, ``auto`` now refuses as well;
the sandbox answers only when asked for by name (``provider=sandbox``,
``EMAIL_DEFAULT_PROVIDER=sandbox``, or an account whose ``TYPE`` is ``sandbox``).
"""

from __future__ import annotations

import inspect
import os

import pytest

from tests._tool_answer import answer


@pytest.fixture
def no_mail(tmp_path, monkeypatch):
    """Nothing connected: no EMAIL_* variables, an empty vault."""
    monkeypatch.setenv("KAZMA_DATA_DIR", str(tmp_path))
    for key in list(os.environ):
        if key.startswith("EMAIL_") or key == "MICROSOFT_GRAPH_TOKEN":
            monkeypatch.delenv(key, raising=False)
    import kazma_skills.native.email_manager.credentials as creds
    import kazma_skills.native.email_manager.router as router

    monkeypatch.setattr(creds, "vault_retrieve", lambda name: "")
    monkeypatch.setattr(router, "vault_retrieve", lambda name: "")
    return router


@pytest.mark.parametrize("args", [{"provider": "sandbox"}, {}, {"account": "demo"}, {"provider": "demo"}])
async def test_practice_mail_opens_only_at_execution(no_mail, monkeypatch, tmp_path, args):
    from kazma_core.safety.call_preflight import call_refusal
    from kazma_skills.native.email_manager.backends import sandbox

    db = tmp_path / "practice.db"
    monkeypatch.setattr(sandbox, "_default_db_path", lambda: db)
    monkeypatch.setenv("EMAIL_ACCOUNTS", "demo")
    monkeypatch.setenv("EMAIL_ACCOUNT_DEMO_TYPE", "sandbox")
    if not args:
        monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "sandbox")
    assert await call_refusal("email_send", {**_ARGS["email_send"], **args}) is None
    assert not db.exists()
    assert no_mail.get_backend(**args).name == "sandbox" and db.is_file()


async def test_pasted_text_needs_no_mailbox(no_mail, monkeypatch):
    from unittest.mock import AsyncMock
    from kazma_skills.native.email_manager import tools

    analyze = AsyncMock(return_value={"summary": "Done"})
    monkeypatch.setattr(tools, "analyze_email_text", analyze)
    assert (await tools.email_analyze(raw_text="مرحبا")).startswith("[pasted text mode]")
    assert analyze.await_args.kwargs["body"] == "مرحبا"
    assert "Unknown email provider" in await answer(tools.email_analyze(raw_text="Hi", provider="gmial"))
    assert no_mail.EMAIL_NOT_CONNECTED in await answer(tools.email_analyze(message_id="m1"))
    analyze.assert_awaited_once()


def test_graph_token_alone_selects_microsoft(no_mail, monkeypatch):
    from kazma_skills.native.email_manager.credentials import status_summary

    monkeypatch.setenv("MICROSOFT_GRAPH_TOKEN", "demo")
    assert no_mail.detect_available_provider() == "microsoft"
    assert no_mail.get_backend().access_token == "demo" and status_summary()["microsoft_oauth"]


def test_auto_skips_incomplete_alias_or_explains_it(no_mail, monkeypatch):
    monkeypatch.setenv("EMAIL_ACCOUNTS", "bad,good")
    for key, value in (("BAD_TYPE", "gmail"), ("BAD_PASSWORD", "pw"), ("GOOD_TYPE", "imap"),
                       ("GOOD_ADDRESS", "g@example.org"), ("GOOD_PASSWORD", "pw")):
        monkeypatch.setenv("EMAIL_ACCOUNT_" + key, value)
    monkeypatch.setenv("EMAIL_ACCOUNT_GOOD_IMAP_HOST", "imap.example.org")
    assert no_mail.get_backend().name == "imap:good"
    monkeypatch.delenv("EMAIL_ACCOUNT_GOOD_IMAP_HOST")
    with pytest.raises(no_mail.EmailNotConnectedError, match="'bad'.*missing address\\."):
        no_mail.get_backend()


@pytest.mark.parametrize("provider", ["gmail", "microsoft", "outlook", "imap", "pop"])
def test_a_named_provider_that_is_not_connected_is_refused(no_mail, provider) -> None:
    with pytest.raises(no_mail.EmailNotConnectedError) as err:
        no_mail.get_backend(provider)
    assert "Settings" in err.value.hint


@pytest.mark.parametrize("provider", [None, "", "auto"])
def test_the_environment_names_a_provider_as_explicitly_as_the_call(no_mail, monkeypatch, provider) -> None:
    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "gmail")
    with pytest.raises(no_mail.EmailNotConnectedError):
        no_mail.get_backend(provider)


@pytest.mark.parametrize("alias_env", [
    {},  # a typo: no such account
    {"EMAIL_ACCOUNT_WORK_ADDRESS": "w@example.com"},  # set up without a TYPE
    {"EMAIL_ACCOUNT_WORK_TYPE": "gmail"},  # no token, no password
    {"EMAIL_ACCOUNT_WORK_TYPE": "imap", "EMAIL_ACCOUNT_WORK_ADDRESS": "w@example.com"},
    {"EMAIL_ACCOUNT_WORK_TYPE": "carrier-pigeon"},
])
def test_a_named_account_that_is_not_connected_is_refused(no_mail, monkeypatch, alias_env) -> None:
    monkeypatch.setenv("EMAIL_ACCOUNTS", "work")
    for key, value in alias_env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(no_mail.EmailNotConnectedError) as err:
        no_mail.get_backend(account="work")
    assert "'work'" in err.value.hint


def test_an_unknown_provider_is_refused_not_answered_by_the_sandbox(no_mail, monkeypatch) -> None:
    with pytest.raises(no_mail.EmailNotConnectedError) as err:
        no_mail.get_backend("gmial")
    assert "gmial" in err.value.hint
    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "gmial")
    with pytest.raises(no_mail.EmailNotConnectedError) as err:
        no_mail.get_backend("auto")
    assert "gmial" in err.value.hint


def test_the_sandbox_answers_only_when_asked_for_by_name(no_mail, monkeypatch) -> None:
    assert no_mail.detect_available_provider() == ""
    for arg in ("auto", None):
        with pytest.raises(no_mail.EmailNotConnectedError) as err:
            no_mail.get_backend(arg)
        assert err.value.hint == no_mail.EMAIL_NOT_CONNECTED
    assert no_mail.get_backend("sandbox").name == "sandbox"
    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "sandbox")
    assert no_mail.get_backend("auto").name == "sandbox"
    monkeypatch.delenv("EMAIL_DEFAULT_PROVIDER")
    monkeypatch.setenv("EMAIL_ACCOUNTS", "demo")
    monkeypatch.setenv("EMAIL_ACCOUNT_DEMO_TYPE", "sandbox")
    assert no_mail.get_backend(account="demo").name == "sandbox"


def test_negative_control_a_connected_provider_is_not_refused(no_mail, monkeypatch) -> None:
    monkeypatch.setenv("EMAIL_GMAIL_ADDRESS", "me@example.com")
    monkeypatch.setenv("EMAIL_GMAIL_APP_PASSWORD", "app-password")
    backend = no_mail.get_backend("gmail")
    assert backend.name != "sandbox"


async def test_all_six_tools_honor_default_provider_and_named_provider_wins(no_mail, monkeypatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from kazma_skills.native.email_manager import models, tools
    from kazma_ui import email_api

    class _Fake:
        def __init__(self, name: str) -> None:
            self.name = name

        async def list_messages(self, query): return []
        async def get_message(self, mid: str): return models.EmailMessage(id=mid, subject="s", from_addr="a@b.com")
        async def send(self, req): return models.SendResult(ok=True, message_id="m1", detail="sent")
        async def delete(self, mid: str, permanent: bool = False) -> None: return None
        async def categorize(self, req) -> None: return None

    async def _fake_analyze(**_kw):
        return {"summary": "s", "sentiment": "neutral", "security": {"risk_level": "low"}, "action_items": []}

    monkeypatch.setattr(no_mail, "_gmail_backend", lambda: lambda: _Fake("gmail-fake"))
    monkeypatch.setattr(no_mail, "_microsoft_backend", lambda: lambda: _Fake("ms-fake"))
    monkeypatch.setattr(tools, "analyze_email_text", _fake_analyze)
    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "microsoft")
    for name in ("email_list", "email_get", "email_send", "email_delete", "email_categorize", "email_analyze"):
        assert (await answer(getattr(tools, name)(**_ARGS.get(name, {})))).startswith("[ms-fake mode]"), name
    assert (await answer(tools.email_list(provider="gmail"))).startswith("[gmail-fake mode]")
    app = FastAPI()
    app.include_router(email_api.router)
    client = TestClient(app)
    assert client.get("/api/email/status").json()["active_provider"] == "microsoft"
    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "gmial")
    assert client.get("/api/email/status").json()["active_provider"] == "none"
    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "auto")
    for k, v in (("EMAIL_GMAIL_ADDRESS", "g@e.co"), ("EMAIL_GMAIL_APP_PASSWORD", "pw"),
                 ("EMAIL_MS_ADDRESS", "m@e.co"), ("EMAIL_MS_PASSWORD", "pw")):
        monkeypatch.setenv(k, v)
    assert (await answer(tools.email_list())).startswith("[gmail-fake mode]")


# ── every email tool turns the refusal into its answer ───────────────────


def _email_tools():
    from kazma_skills.native.email_manager import tools

    found = []
    for name, fn in vars(tools).items():
        if name.startswith("email_") and inspect.iscoroutinefunction(fn):
            if "provider" in inspect.signature(fn).parameters:
                found.append((name, fn))
    return found


_ARGS = {
    "email_get": {"message_id": "m1"},
    "email_send": {"to": "a@example.com", "subject": "s", "body": "b"},
    "email_delete": {"message_id": "m1"},
    "email_categorize": {"message_id": "m1", "star": True},
    "email_analyze": {"message_id": "m1"},
}


def test_the_tool_list_is_enumerated() -> None:
    names = {n for n, _ in _email_tools()}
    assert {"email_list", "email_get", "email_send", "email_delete",
            "email_categorize", "email_analyze"} <= names, names


@pytest.mark.parametrize("name", [n for n, _ in _email_tools()])
async def test_every_email_tool_refuses_a_named_unconnected_provider(no_mail, name, caplog) -> None:
    from kazma_skills.native.email_manager import tools

    fn = getattr(tools, name)
    out = await answer(fn(provider="gmail", **_ARGS.get(name, {})))
    assert out.startswith("Error: Gmail is not connected"), out
    assert "sandbox" not in out.lower(), out
    # An expected refusal is the answer, not a logged crash.
    assert not [r for r in caplog.records if r.exc_info and r.name.startswith("kazma_skills")]


@pytest.mark.parametrize("name", ("email_send", "email_delete", "email_categorize"))
async def test_email_mutators_refuse_before_card_when_unconnected(no_mail, monkeypatch, name) -> None:
    from kazma_core.safety.call_preflight import call_refusal, needs_preflight

    assert needs_preflight(name)
    base_args = dict(_ARGS[name])
    assert await call_refusal(name, base_args) == no_mail.EMAIL_NOT_CONNECTED
    assert await call_refusal(name, {**base_args, "provider": "gmail"}) == no_mail.GMAIL_NOT_CONNECTED
    assert await call_refusal(name, {**base_args, "provider": "sandbox"}) is None
    monkeypatch.setenv("EMAIL_DEFAULT_PROVIDER", "sandbox")
    assert await call_refusal(name, base_args) is None


async def test_a_setting_that_cannot_be_read_is_the_tools_to_say(no_mail, monkeypatch) -> None:
    """The check before the card never ends a turn: the tool names the broken setting."""
    from kazma_core.safety.call_preflight import call_refusal

    for key, value in (("EMAIL_ADDRESS", "a@example.org"), ("EMAIL_PASSWORD", "pw"),
                       ("EMAIL_IMAP_HOST", "imap.example.org"), ("EMAIL_IMAP_PORT", "a port")):
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="a port"):
        no_mail.get_backend("imap")
    assert await call_refusal("email_send", {**_ARGS["email_send"], "provider": "imap"}) is None


async def test_email_list_says_hint_and_creates_no_sandbox_db(no_mail, tmp_path) -> None:
    from kazma_core.safety.call_preflight import call_refusal
    from kazma_skills.native.email_manager import tools

    assert await call_refusal("email_send", _ARGS["email_send"]) == no_mail.EMAIL_NOT_CONNECTED
    assert await answer(tools.email_list()) == f"Error: {no_mail.EMAIL_NOT_CONNECTED}"
    assert not (tmp_path / "sandbox_emails.db").exists()
