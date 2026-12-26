"""The "Sign in" button of the MCP page, forgetting a sign-in, and the mail accounts typed in Settings.

What can go wrong for the owner: the button fails and says only "internal error", so he cannot know what to
repair; a member of the house signs Kazma in to an account of their own; a sign-in he removed is still there;
a mail account that Kazma said it could not save replaces the one his mail works with.
"""

from __future__ import annotations

import errno
import http.server
import json
import threading

import httpx
import pytest
from kazma_core.config_store import get_config_store
from kazma_core.mcp import oauth
from kazma_core.mcp_servers_store import upsert_mcp_server
from kazma_core.security.vault import get_vault
from kazma_core.security.web_sessions import SESSION_COOKIE, create_session
from kazma_skills.native.email_manager.credentials import account_env, cred

from tests._secured_app import SECRET, secured_app

NAME = "ملاحظات"
START, CLEAR = f"/api/mcp/servers/{NAME}/oauth/start", f"/api/mcp/servers/{NAME}/oauth/clear"
GOOGLE, ID, KEY = "/api/email/oauth/gmail/client", "1234-demo" + ".apps.googleusercontent.com", "GOCSPX" + "-demo"
FROM_THE_PAGE = {"x-requested-with": "XMLHttpRequest"}
MAIL = [f"EMAIL_{name}" for name in (
    "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "GMAIL_AUTH", "IMAP_HOST", "SMTP_HOST", "GMAIL_CLIENT_ID",
    "GMAIL_CLIENT_SECRET", "MS_CLIENT_ID", "MS_CLIENT_SECRET", "MS_TENANT_ID")]


class _SignInServer(http.server.BaseHTTPRequestHandler):
    """An MCP server of this machine that signs people in; :attr:`known` is what it answers."""

    known: dict[str, dict] = {}

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps(self.known.get(self.path, {})).encode()
        self.send_response(200 if self.path in self.known else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        self.path = "/client"
        self.do_GET()

    def log_message(self, *_args) -> None:
        return None


@pytest.fixture
async def page(monkeypatch):
    """The MCP page of the real app, with one server on it; ``.opened`` is what the person's browser was sent to."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SignInServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setattr(_SignInServer, "known", {
        "/.well-known/oauth-protected-resource/mcp": {"authorization_servers": [base]}, "/client": {"client_id": "k"},
        "/.well-known/oauth-authorization-server": {
            "issuer": base, "authorization_endpoint": f"{base}/authorize", "token_endpoint": f"{base}/token",
            "registration_endpoint": f"{base}/register"}})
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    for name in MAIL:
        monkeypatch.setenv(name, "")
    app = secured_app(monkeypatch)
    for kept in get_vault().list_secrets():
        if kept["name"].startswith("email."):
            get_vault().delete(kept["name"])
    upsert_mcp_server({"name": NAME, "transport": "streamable_http", "url": f"{base}/mcp"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1",
                                 headers={"x-kazma-secret": SECRET, **FROM_THE_PAGE}) as client:
        client.app, client.opened, client.base = app, opened, base
        yield client
        if waiting := oauth._pending.get(NAME):
            waiting.error = "the test is over"
            waiting.done.set()
    server.shutdown()
    server.server_close()


async def _shown(page) -> str:
    """The sign-in badge of the server on the page."""
    return next(s for s in (await page.get("/api/mcp/servers")).json() if s["name"] == NAME)["oauth_status"]


async def test_the_button_sends_the_person_to_the_servers_own_sign_in(page) -> None:
    assert await _shown(page) == "none"
    begun = (await page.post(START)).json()
    assert begun["status"] == "ok" and begun["authorization_url"].startswith(f"{page.base}/authorize?")
    assert page.opened == [begun["authorization_url"]] and await _shown(page) == "pending"


@pytest.mark.parametrize("taken,words", [
    ("/.well-known/oauth-authorization-server", "OAuth authorization-server metadata not found"),
    ("/client", "Dynamic client registration failed"),
])
async def test_a_sign_in_that_cannot_start_says_why(page, taken, words) -> None:
    """Kazma knew the reason and wrote it, and the page was given "internal_error" and a number."""
    del _SignInServer.known[taken]
    answer = (await page.post(START)).json()
    assert answer["status"] == "error" and words in answer["error"], answer
    assert page.opened == [] and await _shown(page) == "none"


@pytest.mark.parametrize("number", [errno.EADDRINUSE, errno.EACCES])
async def test_callback_failure_does_not_become_the_sign_in_sentence(page, monkeypatch, number) -> None:
    """A listener failure is a diagnostic, even when its text looks harmless."""
    async def unavailable(pending, port):
        raise OSError(number, "internal listener diagnostic")

    monkeypatch.delenv("KAZMA_VERBOSE_ERRORS", raising=False)
    monkeypatch.setattr(oauth, "_run_callback_listener", unavailable)
    answer = (await page.post(START)).json()
    assert answer["status"] == "error"
    assert answer["error"].startswith("Callback listener failed")
    assert ("address already in use" in answer["error"]) == (number == errno.EADDRINUSE)
    assert "internal listener diagnostic" not in answer["error"]
    assert page.opened == [] and await _shown(page) == "none"


async def test_a_removed_sign_in_is_gone_or_is_said_to_be_there(page) -> None:
    oauth._save_tokens(NAME, f"{page.base}/mcp", "k", {"access_token": "demo", "expires_in": 3600})
    assert await _shown(page) == "authenticated"
    store = get_config_store()._get_conn()
    store.execute("CREATE TRIGGER full_disk BEFORE DELETE ON settings "
                  "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    kept = await page.post(CLEAR)
    store.execute("DROP TRIGGER full_disk")
    assert kept.json() == {"status": "error"} and await _shown(page) == "authenticated"
    assert (await page.post(CLEAR)).json() == {"status": "ok"} and await _shown(page) == "none"


def _google_client() -> tuple[str, str]:
    """The client the next Google sign-in uses."""
    return tuple(cred(f"EMAIL_GMAIL_CLIENT_{part.upper()}", f"email.gmail.client_{part}") for part in ("id", "secret"))


async def test_a_google_client_is_kept_or_refused_in_words(page, monkeypatch) -> None:
    for wrong, words in (((KEY, ID), "looks like the Client SECRET"), ((ID, ID), "identical"),
                         (("سالم@example.com", KEY), "must end with"), ((ID, ID + ID), "contains a Client ID")):
        refused = await page.post(GOOGLE, json=dict(zip(("client_id", "client_secret"), wrong)))
        assert refused.status_code == 400 and words in refused.json()["error"], refused.text
    assert _google_client() == ("", "")
    assert (await page.post(GOOGLE, json={"client_id": f" {ID} ", "client_secret": KEY})).json()["ok"] is True
    for name in ("EMAIL_GMAIL_CLIENT_ID", "EMAIL_GMAIL_CLIENT_SECRET"):
        monkeypatch.setenv(name, "")  # as after a restart
    assert _google_client() == (ID, KEY)


@pytest.mark.parametrize("path,form", [
    (GOOGLE, {"client_id": ID, "client_secret": KEY}),
    ("/api/email/gmail/connect", {"address": "سالم@example.com", "app_password": "demo-for-mail"}),
    ("/api/email/oauth/microsoft/client", {"client_id": "demo-client", "client_secret": "demo", "tenant_id": "house"}),
])
async def test_a_mail_account_that_was_not_saved_is_not_used(page, path, form) -> None:
    vault = get_vault()._conn
    vault.execute("CREATE TRIGGER full_disk BEFORE INSERT ON secrets "
                  "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    lost = await page.post(path, json=form)
    vault.execute("DROP TRIGGER full_disk")
    assert lost.status_code >= 500 and lost.json()["ok"] is False, lost.text
    assert [account_env(name) for name in MAIL] == [""] * len(MAIL), "what was not saved is used"
    assert (await page.post(path, json=form)).json()["ok"] is True
    assert {*form.values()} <= {account_env(name) for name in MAIL}


async def test_only_the_admin_signs_kazma_in_or_out(page) -> None:
    oauth._save_tokens(NAME, f"{page.base}/mcp", "k", {"access_token": "demo", "expires_in": 3600})
    member = {SESSION_COOKIE: create_session(role="operator", actor="login", username="layla@example.com")}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(page.app), base_url="http://127.0.0.1",
                                 cookies=member, headers=FROM_THE_PAGE) as theirs:
        assert [(await theirs.post(path)).status_code for path in (START, CLEAR)] == [403, 403]
        assert (await theirs.post(GOOGLE, json={"client_id": ID, "client_secret": KEY})).status_code == 403
    assert page.opened == [] and await _shown(page) == "authenticated" and _google_client() == ("", "")
