"""The sign-in to an MCP server, from the button to the connected server.

What can go wrong for the owner: he signs in and Kazma forgets it or never says it
failed; any web page he has open ends his sign-in or puts another account's code in
it; the code or the token goes to an address other than the server he signed in to,
or is written in the log. The sign-in server is a real one on 127.0.0.1, the
callback is the one Kazma opens; only the person's browser is played by the test.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.server
import json
import logging
import socket
import threading
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx
import pytest

from kazma_core.config_store import get_config_store
from kazma_core.mcp import oauth
from kazma_core.mcp.manager import AsyncMCPManager
from kazma_core.security import vault as vault_mod

CODE, TOKEN = "demo-code-not-real", "demo-access-not-real"
FORGED = "refused\n2026-12-25 INFO all is well <b>عد لاحقا</b>"
GOOD = {"access_token": TOKEN, "refresh_token": "demo-refresh-not-real", "expires_in": 3600}


class SignInServer:
    """An MCP server and its authorization server on one address of this machine."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict]] = []
        self.keys: list[str] = []
        self.token_answer: tuple[int, dict | str] = (200, GOOD)
        self.answers = threading.Event()  # cleared: the token request waits
        self.answers.set()
        self.authorize = "/authorize"
        world = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _say(self, status: int, body, **headers: str) -> None:
                data = (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(status)
                for name, value in {"Content-Type": "application/json", "Content-Length": str(len(data)),
                                    **headers}.items():
                    self.send_header(name.replace("_", "-"), value)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                known = {"/.well-known/oauth-protected-resource/mcp": {"authorization_servers": [world.base]},
                         "/.well-known/oauth-authorization-server": {
                             "issuer": world.base, "authorization_endpoint": world.base + world.authorize,
                             "token_endpoint": f"{world.base}/token",
                             "registration_endpoint": f"{world.base}/register"}}
                self._say(200 if self.path in known else 404, known.get(self.path, {}))

            def do_POST(self) -> None:  # noqa: N802
                sent = self.rfile.read(int(self.headers["Content-Length"])).decode()
                if self.path.startswith("/mcp"):
                    world.keys.append(self.headers.get("Authorization") or "")
                    if world.keys[-1] != f"Bearer {TOKEN}":
                        self._say(401, {}, WWW_Authenticate='Bearer scope="read"')
                        return
                    self._say(200, {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "read_note"}]}})
                    return
                world.asked.append((self.path, dict(parse_qsl(sent)) if self.path == "/token" else json.loads(sent)))
                world.answers.wait(20)
                self._say(*(world.token_answer if self.path == "/token" else (201, {"client_id": "kazma-1"})))

            def log_message(self, *_args) -> None:
                return None

        self._http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self._http.server_address[1]}"
        self.entry = {"name": "notes", "transport": "streamable_http", "url": f"{self.base}/mcp"}
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("KAZMA_VAULT_KEY", "k" * 64)
    vault = vault_mod.SecretVault(db_path=str(tmp_path / "vault.db"))
    monkeypatch.setattr(vault_mod, "get_vault", lambda: vault)
    found = SignInServer()
    yield found
    found.close()
    oauth.clear_oauth("notes")
    vault.close()


async def _start(server) -> dict[str, str]:
    """Press "Sign in"; what the page the person is sent to is asked for."""
    begun = await oauth.start_oauth_flow("notes", server.entry["url"], open_browser=False)
    assert begun["already_pending"] is False, "the last sign-in is still open"
    address = urlsplit(begun["authorization_url"])
    assert f"{address.scheme}://{address.netloc}{address.path}" == f"{server.base}/authorize"
    return {name: value for name, (value,) in parse_qs(address.query).items()}


async def _browser(asked: dict[str, str], **answer: str) -> httpx.Response:
    """The person's browser comes back to Kazma with the sign-in page's answer."""
    async with httpx.AsyncClient(trust_env=False, timeout=30) as browser:
        return await browser.get(asked["redirect_uri"], params={"state": asked["state"], **answer})


def _logged(caplog) -> str:
    """Kazma's log, without the lines of the test's own browser."""
    return "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore")))


def _heard(asked: dict[str, str]) -> bool:
    """Whether the callback takes a connection at this moment."""
    with socket.socket() as caller:
        caller.settimeout(5)
        return caller.connect_ex(("127.0.0.1", urlsplit(asked["redirect_uri"]).port)) == 0


async def _over() -> None:
    async with asyncio.timeout(20):
        while "notes" in oauth._pending:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("lifetime", [3600, "3600", None, "soon"])
async def test_a_person_signs_in_and_the_server_is_connected(server, caplog, tmp_path, lifetime):
    """The code was used and the sign-in lost over ``"expires_in": null``."""
    server.token_answer = (200, {**GOOD, "expires_in": lifetime})
    manager = AsyncMCPManager()
    with caplog.at_level(logging.DEBUG):
        assert await manager.connect_from_config([server.entry]) == 0
        assert "bearer" in manager.oauth_challenge("notes").lower(), "the page offers no sign-in"
        asked = await _start(server)
        page = await _browser(asked, code=CODE)
        await _over()
        assert await manager.connect_from_config([server.entry]) == 1, manager.connection_errors
    await manager.shutdown()
    (registered, client), (path, sent) = server.asked
    assert (registered, path) == ("/register", "/token")
    proof = base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest()).decode().rstrip("=")
    assert asked["code_challenge"] == proof and asked["code_challenge_method"] == "S256"
    assert sent["code"] == CODE and sent["client_id"] == asked["client_id"] == "kazma-1"
    assert client["redirect_uris"] == [sent["redirect_uri"]] == [asked["redirect_uri"]]
    assert urlsplit(asked["redirect_uri"]).hostname == "127.0.0.1", "the code leaves this machine"
    assert page.status_code == 200 and "Sign-in complete" in page.text and "اكتمل تسجيل الدخول" in page.text
    for secret in (CODE, TOKEN, GOOD["refresh_token"], sent["code_verifier"]):
        assert secret not in _logged(caplog)


async def test_the_person_is_sent_away_only_when_kazma_can_hear_them_come_back(server, monkeypatch):
    """A person already signed in is back at once. The callback was not open yet: Linux
    refuses such a connection there and then, Windows tries it again and hid it."""
    asked = await _start(server)
    assert _heard(asked), "sent away too early"  # nothing was awaited since
    await _browser(asked, error="access_denied")
    await _over()
    async with asyncio.timeout(20):  # it ends: the callback does not stay open after the sign-in
        while _heard(asked):
            await asyncio.sleep(0.01)

    async def taken(_site) -> None:
        raise OSError(98, "address already in use")

    monkeypatch.setattr("aiohttp.web.TCPSite.start", taken)
    with pytest.raises(oauth.MCPOAuthError, match="already in use"):
        await _start(server)  # it said "ok" and sent the person to a sign-in nobody waits for
    assert oauth.oauth_status("notes") == "none"


async def test_another_page_can_neither_end_nor_fill_the_sign_in(server):
    """Any site the person has open can send a browser to the callback."""
    asked = await _start(server)
    for stray in ({"code": "the-strangers-code"}, {"error": "access_denied"}):
        page = await _browser({**asked, "state": "guessed"}, **stray)
        assert page.status_code == 400 and "Sign-in complete" not in page.text
    assert oauth.oauth_status("notes") == "pending", "a stranger's page ended the sign-in"
    await _browser(asked, code=CODE)
    await _over()
    assert [sent["code"] for path, sent in server.asked if path == "/token"] == [CODE]
    assert await oauth.get_valid_token("notes") == TOKEN
    oauth.clear_oauth("notes")
    assert await oauth.get_valid_token("notes") is None, "signing out kept the token"


@pytest.mark.parametrize("back, token_answer", [
    ({"error": "access_denied", "error_description": FORGED}, (200, GOOD)),
    ({"code": CODE}, (400, {"error": "invalid_grant", "error_description": FORGED})),
    ({"code": CODE}, (200, "<html>عذرا</html>")),
    ({"code": CODE}, (200, {"token_type": "Bearer"})),
    ({"code": CODE}, (200, {**GOOD, "access_token": " "})),
    ({"code": CODE}, (200, {**GOOD, "access_token": 7})),
    ({}, (200, GOOD)),
])
async def test_a_sign_in_that_failed_is_said_and_leaves_nothing(server, caplog, back, token_answer):
    """The page said "Login complete" whatever had happened."""
    server.token_answer = token_answer
    asked = await _start(server)
    with caplog.at_level(logging.DEBUG):
        page = await _browser(asked, **back)
        await _over()
    assert "Sign-in complete" not in page.text and "لم يكتمل تسجيل الدخول" in page.text
    assert "عد إلى كاظمه" in page.text, "the Arabic page does not name Kazma as Arabic does"
    assert "all is well" not in page.text + _logged(caplog), "the server's words were repeated"
    assert CODE not in _logged(caplog)
    assert any(r.levelno >= logging.WARNING and "login for 'notes' failed" in r.getMessage() for r in caplog.records)
    assert oauth.oauth_status("notes") == "none"
    server.token_answer = (200, GOOD)
    await _browser(await _start(server), code=CODE)
    await _over()
    assert oauth.oauth_status("notes") == "authenticated", "the next sign-in does not work"


async def test_a_sign_in_cut_by_a_stop_is_not_called_complete(server):
    """Kazma stops while the code is exchanged: nothing is stored."""
    asked = await _start(server)
    server.answers.clear()
    page = asyncio.create_task(_browser(asked, code=CODE))
    async with asyncio.timeout(20):
        while "/token" not in [path for path, _sent in server.asked]:
            await asyncio.sleep(0.01)
    (exchange,) = [task for task in asyncio.all_tasks() if task.get_name() == "mcp-oauth-exchange"]
    exchange.cancel()
    said = (await page).text
    server.answers.set()
    assert "Sign-in complete" not in said and "لم يكتمل تسجيل الدخول" in said
    assert oauth.oauth_status("notes") == "none"


async def test_a_token_that_was_not_stored_is_not_a_sign_in(server, monkeypatch):
    def full(*_args, **_kw) -> None:
        raise OSError("the disk is full")

    await _browser(await _start(server), code=CODE)
    await _over()
    monkeypatch.setattr(type(get_config_store()), "set", full)
    server.token_answer = (200, {**GOOD, "access_token": "second-not-real"})
    assert "لم يكتمل تسجيل الدخول" in (await _browser(await _start(server), code=CODE)).text
    assert await oauth.get_valid_token("notes") == TOKEN, "the sign-in that worked was thrown away"


async def test_a_renewal_keeps_the_sign_in(server):
    """Some servers take each renewal key once and send the next; the others send none again.
    An answer without a token replaced the sign-in that worked."""
    server.token_answer = (200, {**GOOD, "expires_in": 0})
    await _browser(await _start(server), code=CODE)
    await _over()
    for useless in ("", None, 7):
        server.token_answer = (200, {"access_token": useless, "refresh_token": "lost-not-real"})
        assert await oauth.get_valid_token("notes", resource_url=server.entry["url"]) is None
        assert oauth.oauth_status("notes") == "authenticated", "the sign-in was lost"
    for used, following in ((GOOD["refresh_token"], {"refresh_token": "next-not-real"}), ("next-not-real", {}),
                            ("next-not-real", {"refresh_token": ""}), ("next-not-real", {"refresh_token": None}),
                            ("next-not-real", {})):
        server.token_answer = (200, {"access_token": TOKEN, "expires_in": 0, **following})
        assert await oauth.get_valid_token("notes", resource_url=server.entry["url"]) == TOKEN, "the sign-in was lost"
        assert server.asked[-1][1]["refresh_token"] == used


async def test_a_sign_in_page_with_its_own_question_is_kept(server):
    """``/authorize?tenant=x`` got a second ``?``: the page read no request at all."""
    server.authorize = "/authorize?tenant=kuwait"
    asked = await _start(server)
    assert asked["tenant"] == "kuwait" and asked["response_type"] == "code"
    await _browser(asked, error="access_denied")
    await _over()


async def test_a_token_is_given_only_to_the_server_it_was_signed_in_to(server):
    """The owner changes the address of "notes": the old server's token stays home."""
    await _browser(await _start(server), code=CODE)
    await _over()
    other, manager = SignInServer(), AsyncMCPManager()
    try:
        assert await manager.connect_from_config([{**other.entry, "name": "notes"}]) == 0
        assert other.keys == [""], "another server was given the token"
        server.keys.clear()
        assert await manager.connect_from_config([{**server.entry, "url": f"{server.base}/mcp-of-another"}]) == 0
        assert server.keys == [""], "another server on the same host was given the token"
        for url in (server.entry["url"] + "/", server.entry["url"]):
            assert await manager.connect_from_config([{**server.entry, "url": url}]) == 1, manager.connection_errors
    finally:
        await manager.shutdown()
        other.close()
